"""What comes before Lucy's window: choosing a mode, and what macOS has to allow. Both are drawn with plain escape codes."""
import codecs
import os
import re
import select
import shutil
import sys
import termios
import tty

from helpers.app import APP_ID, BUILD
from helpers.permissions import APPS, SWITCHES, ask_about, forget, granted, granted_now, remember, remembered, request

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"
PINK = "\033[1;38;5;181m"  # the closest to Lucy's pink that every terminal has

MODES = [("Browser", "Limited time only", "Chat through a DeepSeek tab in your Chrome"),
         ("API", "Standard", "Not available yet, coming soon!")]

KEY = re.compile(r"\x1b\[200~.*?\x1b\[201~|\x1b\[[0-9;]*[A-Za-z~]|\x1bO[A-Za-z]|\x1b[^\[O]|.", re.S)
NAMES = {"\x1b[A": "up", "\x1bOA": "up", "\x1b[B": "down", "\x1bOB": "down",
         "\x1b[C": "right", "\x1bOC": "right", "\x1b[D": "left", "\x1bOD": "left",
         "\x1b[H": "home", "\x1bOH": "home", "\x01": "home", "\x1b[F": "end", "\x1bOF": "end", "\x05": "end",
         "\x1b[3~": "delete", "\x7f": "back", "\x08": "back", "\t": "tab", "\r": "enter", "\n": "enter",
         "\x1b": "esc", "\x15": "clear", "\x17": "word", "\x04": "eof", "\x10": "up", "\x0e": "down"}
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class Keys:
    """Reads one key at a time while open; yields (name, text)."""
    pending = ""

    def __enter__(self):
        self.fd = sys.stdin.fileno()
        self.old = termios.tcgetattr(self.fd)
        self.decode = codecs.getincrementaldecoder("utf-8")("ignore").decode
        tty.setcbreak(self.fd, termios.TCSADRAIN)
        sys.stdout.write("\033[?2004h")  # have the terminal mark pastes, so their newlines don't send
        return self

    def __exit__(self, *_):
        sys.stdout.write("\033[?2004l")
        sys.stdout.flush()
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)

    def get(self, wait=None):
        """The next key. With wait, ("", "") if none comes within that many seconds."""
        while not Keys.pending or (Keys.pending.startswith("\x1b[200~") and "\x1b[201~" not in Keys.pending):
            if wait is not None and not select.select([self.fd], [], [], wait)[0]:
                return "", ""
            data = os.read(self.fd, 4096)
            if not data:
                raise EOFError
            Keys.pending += self.decode(data)
        raw = KEY.match(Keys.pending).group()
        Keys.pending = Keys.pending[len(raw):]
        if raw.startswith("\x1b[200~"):
            text = raw[6:-6].replace("\r\n", "\n").replace("\r", "\n")
            return "text", CONTROL.sub("", text)
        if raw in NAMES:
            return NAMES[raw], ""
        return ("text", raw) if raw.isprintable() else ("", "")


class Region:
    """A few lines at the bottom of the screen that are redrawn in place."""
    row = 0

    def draw(self, lines, row=0, col=0):
        up = f"\033[{self.row}A" if self.row else ""
        back = f"\033[{len(lines) - 1 - row}A" if len(lines) - 1 > row else ""
        right = f"\033[{col}C" if col else ""
        sys.stdout.write(f"\r{up}\033[J" + "\n".join(lines) + f"\r{back}{right}")
        sys.stdout.flush()
        self.row = row


def pick_mode():
    """Returns the index of the chosen mode, or None to quit."""
    if not sys.stdin.isatty():
        return 0
    pick, note, region = 0, "", Region()
    with Keys() as keys:
        while True:
            lines = [f"{BOLD}Choose a mode{RESET}", ""]
            for i, (name, tag, about) in enumerate(MODES):
                mark = f"{PINK}❯" if i == pick else " "
                lines += [f"{mark} {i + 1}. {name}{RESET}{DIM} · {tag}{RESET}", f"     {DIM}{about}{RESET}", ""]
            lines += [note or f"{DIM}↑/↓ to move, Enter to select, q to quit{RESET}"]
            region.draw(lines, len(lines) - 1)
            key, new = keys.get()
            note = ""
            if key in ("up", "down"):
                pick = (pick + (1 if key == "down" else -1)) % len(MODES)
            elif key == "text" and new in ("1", "2"):
                pick = int(new) - 1
            elif key == "eof" or (key == "text" and new.lower() == "q"):
                region.draw([""])
                return None
            elif key == "enter":
                if pick == 0:
                    region.draw([""])
                    return pick
                note = "API mode is coming soon. Pick Browser for now."


def set_up(app, keys, region, bring_back, again=False):
    """Go through everything macOS hasn't allowed yet for app, the one Lucy runs in. Returns False to quit.

    With again, also after the user has finished or skipped this before. An updated app needs all of it once more."""
    before = remembered().get(app, {})
    updated = bool(before.get("finished")) and before.get("build", "") != BUILD  # macOS takes this for another app then
    if before.get("finished") and not again and not updated:
        return True
    on = granted()
    asked = before.get("apps") and not again and not updated
    if len(on) == len(SWITCHES) and asked:
        return True

    current, tried = None, []

    def draw(*below):
        rows = [(key, name, about) for key, name, about, _ in SWITCHES]
        rows.append(("apps", "Other apps", f"one question each for {len(APPS)} apps, such as Finder and Notes"))
        lines = [f"{BOLD}{'Setup after the update' if updated else 'One-time setup'}{RESET}", "",
                 f"macOS needs your OK before {app} can do this for Lucy:", ""]
        for key, name, about in rows:
            done = asked if key == "apps" else key in on
            mark = "✓" if done else f"{PINK}❯" if key == current else " "
            about = about[:max(0, shutil.get_terminal_size((80, 24)).columns - 21)]  # a line that wraps can't be redrawn
            lines.append(f"{mark} {name:<18}{RESET}{DIM}{about}{RESET}")
        lines += ["", *below]
        region.draw(lines, len(lines) - 1)

    def pressed(wait=None):
        key, text = keys.get(wait)
        if key == "eof" or text.lower() == "q":
            raise EOFError
        return key == "enter" or text.lower() == "s" and "s"

    try:
        draw(f"{DIM}Enter to start, s to skip it for good, q to quit{RESET}")
        answer = None
        while not answer:
            answer = pressed()
        if answer == "s":
            region.draw([""])
            remember(app, finished=True, build=BUILD)
            return True

        for key, name, _, _ in SWITCHES:
            if key in on:
                continue
            current = key
            tried.append(key)
            draw(f"Switch on {BOLD}{app}{RESET} under {name}.",
                 f"{DIM}Not in the list? Add it with +. If macOS offers Quit & Reopen, choose Later.{RESET}",
                 f"{DIM}Lucy goes on by itself. Enter to go on without it{RESET}")
            if APP_ID:
                forget(key, APP_ID)
            request(key)
            while key not in on and not pressed(0.7):
                on = granted_now()

        current = "apps"
        if not asked:
            for number, bundle in enumerate(APPS, 1):
                draw(f"Click {BOLD}Allow{RESET} when macOS asks about {APPS[bundle]}.  {DIM}{number} of {len(APPS)}{RESET}")
                ask_about(bundle)
            asked = True
            remember(app, apps=True)
    except EOFError:
        region.draw([""])
        return False

    remember(app, finished=True, build=BUILD)
    current = None
    bring_back()
    missing = [name for key, name, _, _ in SWITCHES if key not in on]
    if tried:
        draw(f"Quit {app} with Cmd+Q and start Lucy again, so everything counts." if set(tried) & {"screen", "disk"} else "All set.",
             *([f"Not on yet: {', '.join(missing)}", f"To see this again: Set Up Permissions in the {app} menu"] if missing else []),
             f"{DIM}Enter to carry on now, q to quit{RESET}")
        try:
            while not pressed():
                pass
        except EOFError:
            region.draw([""])
            return False
    region.draw([""])
    return True
