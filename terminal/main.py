"""Lucy's terminal version. Lucy Terminal.app runs this in a window of its own. In a terminal: python3.11 terminal/main.py

This part is what is on screen: window/. The work is done by browser_version.py and helpers/ in the folder above.
"""
import os
import signal
import sys

IN_APP = os.environ.get("TERM_PROGRAM") == "Lucy"  # started by Lucy Terminal.app
os.environ.setdefault("LUCY_HOME", os.path.expanduser("~/Library/Application Support/Lucy Terminal"))
os.makedirs(os.environ["LUCY_HOME"], mode=0o700, exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from window.front import bring_lucy_to_front, lucy_app

# The app that macOS gives the permissions to.
NAME = os.environ.setdefault("LUCY_NAME", os.path.basename(lucy_app() or "your terminal").removesuffix(".app"))

import engine  # this also finds the packages the Mac has  # noqa: F401
from browser_version import shut_down
from helpers.app import STOP_REQUESTED
from window.lucy import LucyWindow
from window.start import BOLD, RESET, Keys, Region, pick_mode, set_up

WINDOW = None


def close(*_):
    """The app is quitting."""
    STOP_REQUESTED.set()
    if WINDOW is None:
        raise KeyboardInterrupt
    if WINDOW.is_running:
        WINDOW._loop.call_soon_threadsafe(WINDOW.exit)


def begin():
    """Whether the user went through everything that comes first."""
    print(f"{BOLD}LUCY{RESET}\n")
    try:
        if pick_mode() is None:
            return False
        if sys.stdin.isatty():
            with Keys() as typed:
                return set_up(NAME, typed, Region(), bring_lucy_to_front, "--setup" in sys.argv)
        return True
    except KeyboardInterrupt:
        return False


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, close)
    ended = 0
    if begin():
        WINDOW = LucyWindow(IN_APP)
        try:
            WINDOW.run()
            ended = WINDOW.return_code or 0
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)  # it is closing already
            shut_down()
        print("[LUCY] Goodbye :)")
    sys.stdout.flush()
    os._exit(ended)  # don't wait for threads that are still busy
