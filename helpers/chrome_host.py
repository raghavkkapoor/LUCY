"""Between Lucy and her Chrome extension. Chrome starts this and talks to it over stdin and stdout; Lucy's scripts reach it
through a socket in the user's temporary folder. A line of JSON comes in there, and one goes back."""
import itertools
import json
import os
import socket
import struct
import sys
import threading
from queue import Empty, Queue

# Only this user can open the folder.
FOLDER = os.environ.get("LUCY_CHROME_SOCKETS") or os.confstr(65537) or "/tmp"  # _CS_DARWIN_USER_TEMP_DIR


def answer(connection, waiting, ids, send):
    """Pass one question on to the extension, and its answer back."""
    with connection:
        connection.settimeout(10)
        try:
            question = json.loads(connection.makefile("rb").readline())
            number, reply = next(ids), Queue()
            waiting[number] = reply
            send({**question, "id": number})
            try:
                got = reply.get(timeout=8)
            except Empty:
                got = {"error": "Chrome didn't answer."}
            finally:
                del waiting[number]
            connection.sendall(json.dumps(got).encode() + b"\n")
        except (OSError, ValueError, TypeError):
            pass


def main():
    waiting, ids, turn = {}, itertools.count(1), threading.Lock()
    path = os.path.join(FOLDER, f"lucy-chrome-{os.getppid()}-{os.getpid()}.sock")
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    os.chmod(path, 0o600)
    server.listen()

    def send(message):
        data = json.dumps(message).encode()
        with turn:
            sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
            sys.stdout.buffer.flush()

    def serve():
        while True:
            threading.Thread(target=answer, args=(server.accept()[0], waiting, ids, send), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        while len(size := sys.stdin.buffer.read(4)) == 4:  # until Chrome closes it
            message = json.loads(sys.stdin.buffer.read(struct.unpack("=I", size)[0]))
            if reply := waiting.get(message.pop("id", None)):
                reply.put(message)
    finally:
        os.unlink(path)


if __name__ == "__main__":
    main()
