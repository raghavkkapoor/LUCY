"""Lucy's terminal version. Lucy Terminal.app runs this in a window of its own. In a terminal: python3.11 terminal/main.py

This part is what is on screen: window/. The work is done by talks.py, deepseek.py and helpers/ in the folder above.
"""
import os
import signal
import sys
from threading import Timer

IN_APP = os.environ.get("TERM_PROGRAM") == "Lucy"  # started by Lucy Terminal.app
os.environ.setdefault("LUCY_HOME", os.path.expanduser("~/Library/Application Support/Lucy Terminal"))
os.makedirs(os.environ["LUCY_HOME"], mode=0o700, exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from window.front import bring_lucy_to_front, lucy_app

# The app that macOS gives the permissions to.
NAME = os.environ.setdefault("LUCY_NAME", os.path.basename(lucy_app() or "your terminal").removesuffix(".app"))

import engine  # this also finds the packages the Mac has  # noqa: F401
from helpers import tab_group
from helpers.app import STOP_REQUESTED
from talks import shut_down
from window.lucy import LucyWindow
from window.start import BOLD, RESET, Keys, Region, ask_key, set_up

WINDOW = None
tab_group.refresh()


def close(*_):
    """The app is quitting, or it is gone. What is going on is kept, see keep_state() in talks.py."""
    STOP_REQUESTED.set()
    last = Timer(9, os._exit, [1])  # if something hangs
    last.daemon = True
    last.start()
    if WINDOW is None:
        raise KeyboardInterrupt
    if WINDOW.is_running:
        WINDOW._loop.call_soon_threadsafe(WINDOW.exit)


def begin():
    """Whether the user went through everything that comes first."""
    print(f"{BOLD}LUCY{RESET}\n")
    try:
        if sys.stdin.isatty():
            with Keys() as typed:
                ready = ask_key(typed, Region()) and set_up(NAME, typed, Region(), bring_lucy_to_front, "--setup" in sys.argv)
            if ready == "restart":  # as a new process, for which everything the user just allowed counts
                sys.stdout.flush()
                os.execv(sys.executable, [sys.executable, *(word for word in sys.orig_argv[1:] if word != "--setup")])
            return ready
        return True
    except KeyboardInterrupt:
        return False


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, close)
    signal.signal(signal.SIGHUP, close)  # the window is gone
    ended = 0
    if begin():
        WINDOW = LucyWindow(IN_APP)
        try:
            WINDOW.run()
            ended = WINDOW.return_code or 0
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)  # it is closing already
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            shut_down()
        print("[LUCY] Goodbye :)")
    sys.stdout.flush()
    os._exit(ended)  # don't wait for threads that are still busy
