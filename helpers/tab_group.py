"""Lucy's tab group in Chrome. AppleScript can't make one, and shows every tab it opens, so a small Chrome extension does it:
extension/. Without it, Lucy's tabs get a window of their own."""
import glob
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys

from helpers.chrome_host import FOLDER as SOCKETS

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("LUCY_HOME", "")
FOLDER = os.path.join(HOME, "Chrome", "Lucy for Chrome")  # Chrome keeps loading the extension from here
NAME, EXTENSION = "app.lucy.terminal", "nohjghcdgoklnhefoonjjlhnojfdlpci"  # the id follows from the key in manifest.json
HOSTS = os.environ.get("LUCY_CHROME_HOSTS") or os.path.expanduser("~/Library/Application Support/Google/Chrome/NativeMessagingHosts")

# Chrome's page for extensions, in the window the user has in front.
EXTENSIONS_PAGE = """
const chrome = Application('com.google.Chrome');
chrome.activate();
if (!chrome.windows.length) chrome.Window().make();
chrome.windows[0].tabs.push(chrome.Tab({url: 'chrome://extensions/'}));
"""


def put_in_place():
    """Copy the extension to where Chrome loads it from, and tell Chrome how to start chrome_host.py."""
    shutil.copytree(os.path.join(HERE, "extension"), FOLDER, dirs_exist_ok=True)
    start = os.path.join(HOME, "chrome-host")
    with open(start, "w", encoding="utf-8") as f:
        f.write(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -B {shlex.quote(os.path.join(HERE, 'chrome_host.py'))}\n")
    os.chmod(start, 0o700)
    os.makedirs(HOSTS, exist_ok=True)
    with open(os.path.join(HOSTS, NAME + ".json"), "w", encoding="utf-8") as f:
        json.dump({"name": NAME, "description": "Lucy", "path": start, "type": "stdio",
                   "allowed_origins": [f"chrome-extension://{EXTENSION}/"]}, f)


def show_where():
    """Open Chrome's page for extensions, and the folder that belongs on it. Chrome lets only the user put it there."""
    subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", EXTENSIONS_PAGE], capture_output=True)
    subprocess.run(["/usr/bin/open", "-R", FOLDER], capture_output=True)


def take_away():
    """The user doesn't want it."""
    shutil.rmtree(FOLDER, ignore_errors=True)
    try:
        os.unlink(os.path.join(HOSTS, NAME + ".json"))
    except OSError:
        pass


def refresh():
    """After an update, or when the app was moved. Only if the user has the extension."""
    if added():
        try:
            put_in_place()
        except OSError:
            pass  # her tabs get a window of their own


def added():
    """Whether the user went through adding it to Chrome."""
    return os.path.isdir(FOLDER)


def ask(path, **question):
    """The extension's answer, or {} without one."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(path)
            s.sendall(json.dumps(question).encode() + b"\n")
            return json.loads(s.makefile("rb").readline())
    except (OSError, ValueError) as exc:
        if isinstance(exc, (ConnectionRefusedError, FileNotFoundError)):  # its process was killed
            try:
                os.unlink(path)
            except OSError:
                pass
        return {}


def paths(pid="*"):
    """A way to the extension for each Chrome profile that has it."""
    return glob.glob(os.path.join(glob.escape(SOCKETS), f"lucy-chrome-{pid}-*.sock"))


def connected():
    return any("windows" in ask(path, op="windows") for path in paths())


def open_tab(pid, windows, beside=()):
    """The id of a new tab in the Lucy group: in the window of one of the tabs in beside, or else in the first of these windows.
    None without the extension."""
    owners = {window: path for path in paths(pid) for window in ask(path, op="windows").get("windows", [])}
    for window in windows:
        if window in owners:
            made = ask(owners[window], op="open", window=window, beside=[int(tab) for tab in beside]).get("tab")
            return made and str(made)
    return None


def unfold(pid, tab):
    """Unfold the group this tab is in. Returns whether it is in one."""
    return any(ask(path, op="unfold", tab=int(tab)).get("done") for path in paths(pid))
