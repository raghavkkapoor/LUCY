"""How the code Lucy writes shows things to DeepSeek: screenshots, and files on disk.

screenshot() and attach() note the files to send in a list. Lucy uploads them to DeepSeek
together with the code's output, the same way as files the user attaches. done() ends the task,
and show() opens something in front of the user when it has ended.
"""
import ctypes
import json
import os
import re
import subprocess
import threading

# Each script is its own process, so the files to send are listed in this file, one per line.
SHOTS_FILE = "LUCY_SHOTS_FILE"

# The app that macOS gives the permissions to: Lucy Terminal, or the terminal that main.py was started in.
HOST = os.environ.get("LUCY_NAME", "Lucy")

SCREEN_HELP = (
    f"macOS isn't letting Lucy see the screen. Allow {HOST} under System Settings > "
    f"Privacy & Security > Screen & System Audio Recording, then quit {HOST} and open her again."
)

# Windows from front to back. Layer 0 holds the ordinary ones.
WINDOWS = """
ObjC.import('CoreGraphics');
function run(argv) {
  const list = $.CGWindowListCopyWindowInfo(16 | (argv[0] === 'shown' ? 1 : 0), 0);
  return JSON.stringify(ObjC.deepUnwrap(ObjC.castRefToObject(list))
    .filter(w => w.kCGWindowLayer === 0 && w.kCGWindowBounds.Height > 80 && w.kCGWindowBounds.Width > 80)
    .map(w => ({id: w.kCGWindowNumber, pid: w.kCGWindowOwnerPID, app: w.kCGWindowOwnerName || '', title: w.kCGWindowName || '',
      bounds: ['X', 'Y', 'Width', 'Height'].map(k => w.kCGWindowBounds[k])})));
}
"""


def windows(which="shown"):
    out = subprocess.run(["osascript", "-l", "JavaScript", "-e", WINDOWS, which], capture_output=True, text=True)
    return json.loads(out.stdout or "[]")


def find_window(name):
    """The frontmost window whose app or title matches name."""
    want = name.lower().removesuffix(".app")
    shown = windows()
    for group in (shown, [w for w in windows("all") if w["title"]]):
        for fits in (lambda w: w["app"].lower() == want, lambda w: want in w["app"].lower(), lambda w: want in w["title"].lower()):
            for w in group:
                if fits(w):
                    return w
    names = dict.fromkeys(f"{w['app']} ({w['title'][:40]})" if w["title"] else w["app"] for w in shown)
    raise RuntimeError(f"No window matches {name!r}. Open windows: {', '.join(names) or 'none'}")


def new_picture(name):
    """A path for a new picture, in the folder that is deleted when Lucy closes."""
    stem = re.sub(r"[^\w-]+", "-", name).strip("-") or "window"
    folder = os.path.dirname(os.environ[SHOTS_FILE])
    path, n = os.path.join(folder, f"{stem}.png"), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, f"{stem}-{n}.png")
    return path


def capture(name, *args):
    """Run screencapture and return the picture's path."""
    graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    if not graphics.CGPreflightScreenCaptureAccess():
        graphics.CGRequestScreenCaptureAccess()  # macOS shows its own prompt, the first time only
        raise PermissionError(SCREEN_HELP)
    path = new_picture(name)
    subprocess.run(["/usr/sbin/screencapture", "-x", "-o", *args, path], capture_output=True)
    if not os.path.exists(path):
        raise RuntimeError(f"Couldn't take a picture of {name}. If it's minimised, open it first.")
    return path


def attach(*paths):
    """Show files to DeepSeek with this block's output."""
    for path in paths:
        path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(path):
            raise FileNotFoundError(f"There is no file at {path}")
        with open(os.environ[SHOTS_FILE], "a", encoding="utf-8") as f:
            f.write(path + "\n")


SHOWN = []          # what this script passed to show()
MOST_SHOWN = 5      # so that a mistake can't cover the screen with windows

FIND_APP = """
ObjC.import('AppKit');
function run([name]) { return $.NSWorkspace.sharedWorkspace.fullPathForApplication(name).js || ''; }
"""


def show(*things):
    """Open these in front of the user once the task is done: files, folders, links, apps by name, or tabs from lucy_tab().
    What can't be found is only reported: the work is done by now, and an error would make DeepSeek do it again."""
    for thing in things:
        if hasattr(thing, "tab"):
            SHOWN.append({"tab": [thing.pid, thing.tab]})
            continue
        name = str(thing).removeprefix("file://")
        path = os.path.abspath(os.path.expanduser(name))
        if re.match(r"https?://", name):
            SHOWN.append({"link": name})
        elif os.path.exists(path) and not path.endswith(".app"):
            SHOWN.append({"path": path})
        else:
            app = path if "/" in name else subprocess.run(["osascript", "-l", "JavaScript", "-e", FIND_APP, name],
                                                          capture_output=True, text=True).stdout.strip()
            if app.endswith(".app") and os.path.isdir(app):
                SHOWN.append({"app": app})
            else:
                print(f"show(): there is no file, link or app {name!r}")
    if len(SHOWN) > MOST_SHOWN:
        print(f"show(): only the first {MOST_SHOWN} are opened")
    with open(_beside("show.json"), "w", encoding="utf-8") as f:
        json.dump(SHOWN[:MOST_SHOWN], f)


def take_shown(listed=None):
    """What the last script passed to show()."""
    try:
        with open(_beside("show.json", listed), encoding="utf-8") as f:
            things = json.load(f)
        os.remove(_beside("show.json", listed))
        return things
    except (FileNotFoundError, ValueError):
        return []


def done(result="Done."):
    """End the script and the task with this result, without asking DeepSeek again."""
    with open(_beside("done.txt"), "w", encoding="utf-8") as f:
        f.write(str(result))
    leave = threading.Timer(2, os._exit, (0,))  # don't wait for threads that are still busy
    leave.daemon = True
    leave.start()
    raise SystemExit


def _beside(name, listed=None):
    return os.path.join(os.path.dirname(listed or os.environ[SHOTS_FILE]), name)


def take_done(listed=None):
    """What the last script passed to done(), or "" if it didn't call it. listed is its SHOTS_FILE, if not this process's."""
    try:
        with open(_beside("done.txt", listed), encoding="utf-8") as f:
            result = f.read().strip()
        os.remove(_beside("done.txt", listed))
        return result
    except FileNotFoundError:
        return ""


def screenshot(window=None):
    """Show DeepSeek the whole screen, or one window by app name or title. Returns the picture's path."""
    if window is None:
        count = ctypes.c_uint32(1)
        ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics").CGGetActiveDisplayList(0, None, ctypes.byref(count))
        shots = [capture("screen", "-D", str(n + 1)) for n in range(max(1, count.value))]
    else:
        found = find_window(window)
        shots = [capture(found["app"], "-l", str(found["id"]))]
    attach(*shots)
    return shots[0]


def take_shots(listed=None):
    """The files the last script asked to show, and start a new list."""
    listed = listed or os.environ[SHOTS_FILE]
    try:
        with open(listed, encoding="utf-8") as f:
            paths = f.read().splitlines()
        os.remove(listed)
    except FileNotFoundError:
        return []
    from helpers.files import without_copies  # here, because scripts load this file and don't need that one
    return without_copies([p for p in dict.fromkeys(paths) if os.path.isfile(p)])
