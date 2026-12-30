"""The basics: talking to the window, running code and attached files.

talks.py has the Window, built on Screen here and on what helpers/talk.py adds.
"""
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from threading import Event, RLock

from helpers import permissions
from helpers.Constants import MAX_OUTPUT
from helpers.files import fingerprint, keep, unreadable
from helpers.history import step_name
from helpers.lucy_tab import TABS_FILE
from helpers.screen import SHOTS_FILE

STOP_REQUESTED = Event()    # Lucy is closing
FOLDER = tempfile.mkdtemp(prefix="lucy-")  # for screenshots and so on, deleted at the end
ENGINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine.py")
APP_ID = os.environ.get("LUCY_APP")        # the app's bundle id
BUILD = permissions.signature(ENGINE.rpartition("/Contents/")[0])  # macOS gives permissions to this

# ============================================================
# TALKING TO THE APP
# ============================================================

LOCK = RLock()              # held while anything on screen changes
IDS = itertools.count(1)    # every task, step and chat on screen has a number
APP = None                  # where lines for the window go, see Line in terminal/window/lucy.py

# How a message looks: ordinary, waiting for the user or a warning, a failure, or a side note.
NORMAL, ASK, BAD, QUIET = "", "ask", "bad", "quiet"

# Characters that could hide or reorder text on screen, so code under review reads as it runs.
UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b\u202a-\u202e\u2060\u2066-\u2069\ufeff]")


def visible(text):
    return UNSEEN.sub(lambda m: ascii(m[0])[1:-1], text)


def tell(what, **about):
    """Send something to the app."""
    with LOCK:
        try:
            APP.write(json.dumps({"on": what, **about}) + "\n")
            APP.flush()
        except (OSError, ValueError):
            pass  # it is closing


def notify(text, title="", tone=NORMAL):
    """Show a message in the corner that goes away by itself."""
    tell("toast", text=text, title=title, tone=tone)


def about_file(path):
    return {"path": path, "name": os.path.basename(path) or path, "folder": os.path.isdir(path)}


def duration(seconds):
    seconds = max(1, round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02}m"


class Work:
    """One task's status line. It says what Lucy is doing now, and opens to show every step."""

    def __init__(self, talk):
        self.id = next(IDS)
        self.started, self.waited, self.asking = time.monotonic(), 0, None
        self.said = "Thinking", ""
        self.told = {}  # what the app was told about this task, to repeat it if the page has to load again
        self.tell("work", self.id, talk=talk.key, label="Thinking")

    def tell(self, what, id, **about):
        self.told[what, id] = about
        tell(what, id=id, **about)

    def repeat(self):
        for (what, id), about in list(self.told.items()):
            tell(what, id=id, **about, **({"age": time.monotonic() - self.started - self.waited} if what == "work" else {}))

    def show(self, label, detail=""):
        if (label, detail) != self.said:
            self.said = label, detail
            self.tell("status", self.id, label=label, detail=detail[:300])

    def took(self):
        """How long the work took, without the time spent waiting for the user."""
        now = self.asking or time.monotonic()
        return duration(now - self.started - self.waited)

    def start_review(self, step):
        self.asking = time.monotonic()
        self.tell("review", step.id, work=self.id)

    def end_review(self, step):
        self.waited += time.monotonic() - self.asking
        self.asking = None
        self.told.pop(("review", step.id), None)
        tell("reviewed", id=step.id, work=self.id)

    def finish(self, label):
        self.tell("worked", self.id, label=label)


class Thought:
    """What DeepSeek thought, in the opened status line. It grows, so mostly only the new part is sent."""

    def __init__(self, work):
        self.id, self.text, self.work = next(IDS), "", work
        work.tell("thought", self.id, work=work.id)

    def update(self, text):
        same = len(self.text) if text.startswith(self.text) else 0
        self.text = text
        self.work.told["thinking", self.id] = {"keep": 0, "text": text}
        tell("thinking", id=self.id, keep=same, text=text[same:])


class Step:
    """A command, with its code and output."""

    def __init__(self, work, label, code):
        self.id, self.work = next(IDS), work
        work.tell("step", self.id, work=work.id, label=label, code=code)

    def output(self, text, live=False):
        self.work.tell("output", self.id, text=text, live=live)

    def add_files(self, paths):
        self.work.tell("shots", self.id, files=[about_file(p) for p in paths])

    def finish(self, label):
        self.work.tell("stepped", self.id, label=label)


# ============================================================
# PYTHON EXECUTION
# ============================================================

def worker_command():
    """Lucy's own Python, running engine.py as a worker."""
    return [sys.executable, "-I", "-X", "utf8", "-u", ENGINE, "--python-worker"]


def stop_process(process):
    """End a running script and anything it started."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def read_output(path):
    """What a script has printed: all of it, or the first and last 100,000 bytes."""
    with open(path, "rb") as f:
        data = f.read(100_000)
        rest = os.path.getsize(path) - len(data)
        if rest > 0:
            f.seek(-min(rest, 100_000), os.SEEK_END)
            data += f.read()
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


def trim(output):
    """Keep the start and the end of long output, where the answer or the error usually is."""
    if len(output) <= MAX_OUTPUT:
        return output
    head = MAX_OUTPUT // 3
    tail = MAX_OUTPUT - head
    return f"{output[:head]}\n[{len(output) - MAX_OUTPUT} characters cut]\n{output[-tail:]}"


def run_python_code(talk, scripts, show=lambda output: None):
    """Run the code blocks in order, stopping at the first failure. Returns their output and whether they all worked.

    There is no time limit, except that of the whole task. show(output) is called when there is
    more output, at most about once a second."""
    outputs, failed = [], False

    for script in scripts:
        # The output goes to a file. With a pipe, Lucy would wait for everything the script started,
        # such as a web server that is meant to keep running.
        with tempfile.NamedTemporaryFile(dir=talk.folder, prefix="output-", delete=False) as out:
            process = subprocess.Popen(
                worker_command(),
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=subprocess.STDOUT,
                cwd=os.path.expanduser("~"),
                env={**os.environ, TABS_FILE: talk.tabs_file, SHOTS_FILE: talk.shots_file},
                start_new_session=True,
            )
        talk.process = process
        if talk.interrupted():  # the user stopped it just before
            stop_process(process)
        looked, size, why = time.monotonic(), 0, ""

        try:
            try:
                with process.stdin:
                    process.stdin.write(script.encode("utf-8", "replace"))
            except BrokenPipeError:
                pass  # it ended before reading everything

            while True:
                try:
                    process.wait(0.1)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if talk.out_of_time():
                    why = "\nStopped."
                elif os.path.getsize(out.name) > 50_000_000:
                    why = "\nStopped: it printed too much."
                if why:
                    stop_process(process)
                    break
                if time.monotonic() - looked >= 1 and os.path.getsize(out.name) > size:
                    looked, size = time.monotonic(), os.path.getsize(out.name)
                    show(read_output(out.name))
            failed = bool(why) or process.returncode != 0
        finally:
            talk.process = None

        output = (read_output(out.name).strip() + why).strip()

        if failed:
            stopped = talk.cancel.is_set() or talk.out_of_time()
            outputs.append(output or "(nothing)" if stopped else f"Failed.\n{output}".strip())
            break

        outputs.append(output or "Finished, nothing printed.")

    return trim("\n".join(outputs)), not failed


# ============================================================
# WHAT IS ON SCREEN
# ============================================================

def user_is_here():
    """Whether Lucy's window is the one the user works in now."""
    try:
        front = subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True, text=True, timeout=3).stdout.strip()
        app = subprocess.run(["/usr/bin/lsappinfo", "info", "-only", "bundleid", front], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return True
    return not APP_ID or f'"{APP_ID}"' in app


def listed(names):
    """A few names in a sentence."""
    if len(names) > 3:
        names = [*names[:2], f"{len(names) - 2} other files"]
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def shorten(text, limit=300):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


def finished(result):
    """The message a task ends with, and how it looks: like everything Lucy says herself."""
    return result, NORMAL


def past_tasks(past):
    """Tasks from before, as read_back() gives them, for the app."""
    tasks = []
    for task in past:
        parts = []
        for kind, text, *rest in task.parts:
            if kind == "thought":
                parts.append({"thought": visible(text)})
            else:
                output, ending = rest
                parts.append({"code": visible(text), "output": visible(output or ""),
                              "label": visible(step_name(text)) + (f" \u00b7 {ending}" if ending else "")})
        count = sum("code" in part for part in parts)
        tasks.append({"id": task.id, "task": visible(task.task), "files": [about_file(f) for f in task.files if os.path.exists(f)],
                      "parts": parts, "label": f"{count} command{'s' * (count > 1)}" if count else "Thought",
                      "result": visible(task.result), "tone": finished(task.result)[1]})
    return tasks


class Waiting:
    """A message that waits for its turn. instead is the number of an earlier one that it replaces. With left, it is the task
    that was going on when Lucy was closed, see BaseTalk."""

    def __init__(self, text, files=(), instead=None, left=None):
        self.id, self.text, self.files, self.instead, self.left = next(IDS), text, list(files), instead, left


def locked(method):
    def run(self, *args, **options):
        with LOCK:
            return method(self, *args, **options)
    return run


class Screen:
    """What the window shows, and what the user does there, apart from the chats."""

    most = 0                # how many files go with one message
    too_many = ""           # what to say when there are more

    def __init__(self):
        self.auto = False       # run commands without asking first
        self.files = []         # paths attached to the next message

    def start_work(self):
        """Called once the window is there and the setup is done."""

    def explain_folder(self, path):
        """Say what DeepSeek gets of a folder, if that isn't everything."""

    # ---------------- attached files ----------------

    def show_files(self):
        tell("files", list=[about_file(path) for path in self.files])

    def take_files(self):
        """The attached files, leaving none."""
        files, self.files = self.files, []
        if files:
            self.show_files()
        return files

    def is_attached(self, path):
        """Whether this file, or another with the same contents, is attached already."""
        if path in self.files:
            return True
        if not os.path.isfile(path):
            return False
        same = [f for f in self.files if os.path.isfile(f) and os.path.getsize(f) == os.path.getsize(path)]
        return bool(same) and fingerprint(path) in map(fingerprint, same)

    def do_attach(self, paths):
        for path in paths:
            if len(self.files) == self.most:
                notify(self.too_many, tone=ASK)
                break
            problem = unreadable(path)
            if problem:
                notify(f"{os.path.basename(path)} wasn't attached: {problem}", tone=ASK)
                continue
            path = keep(path, FOLDER)
            if self.is_attached(path):
                notify(f"{os.path.basename(path)} is already attached.")
                continue
            if os.path.isdir(path):
                self.explain_folder(path)
            self.files.append(path)
        self.show_files()

    def do_detach(self, path):
        self.files = [f for f in self.files if f != path]
        self.show_files()
