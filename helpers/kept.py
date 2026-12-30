"""What Lucy keeps for the user as plain files in her folder: their API key and instructions, and how tasks ended."""
import contextlib
import hashlib
import json
import os

from helpers.history import same_text

HOME = os.environ.get("LUCY_HOME") or ""
KEY = os.path.join(HOME, "api-key.txt")         # for DeepSeek's API
ABOUT = os.path.join(HOME, "instructions.txt")  # who the user is, and how they want things done
LONGEST = 10_000                                # characters of that
USAGE = os.path.join(HOME, "usage.json")        # see usage.py
PICTURE = os.path.join(HOME, "picture")         # the profile picture the user chose, if they did


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, ValueError):
        return ""


def write(path, text):
    """Keep text in this file, which only this user of the Mac can open. Without text, the file goes."""
    if not text:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
        return
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.remove(path + ".new")
    with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(text + "\n")
        f.flush()
        os.fsync(f.fileno())  # or a power cut could leave an empty file
    os.replace(path + ".new", path)


# A script that calls done() ends its task without another reply, so the chat with DeepSeek doesn't say how that went.

def name_of(code):
    return hashlib.sha256(same_text(code).encode("utf-8", "replace")).hexdigest()[:24]


def results(path):
    """How the tasks of a chat ended, for read_back(): a function from a script to (output, result), or None."""
    try:
        known = json.loads(read(path) or "{}")
    except ValueError:
        known = {}
    return lambda code: known.get(name_of(code)) if known else None


def keep_result(path, code, output, result):
    try:
        known = json.loads(read(path) or "{}")
    except ValueError:
        known = {}
    known[name_of(code)] = output, result
    write(path, json.dumps(dict(list(known.items())[-100:])))
