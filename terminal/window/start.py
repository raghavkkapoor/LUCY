"""What comes before Lucy's window the first time: the API key, and what macOS has to allow. Both are drawn with plain escape codes."""
import codecs
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import tty

import deepseek
from helpers.app import APP_ID, BUILD
from helpers import kept, tab_group
from helpers.permissions import (APPS, SWITCHES, app_call, ask_about, forget, granted, granted_now, may_control, other_copies,
                                 put_in_trash, remember, remembered, request)

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"
PINK = "\033[1;38;5;181m"  # the closest to Lucy's pink that every terminal has
BUTTON = "\033[1;38;5;235;48;5;181m"
AGREE, SKIP = "     Agree and set up     ", "Skip"

KEY = re.compile(r"\x1b\[<[0-9;]*[Mm]|\x1b\[200~.*?\x1b\[201~|\x1b\[[0-9;]*[A-Za-z~]|\x1bO[A-Za-z]|\x1b[^\[O]|.", re.S)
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
        if mouse := re.fullmatch(r"\x1b\[<(\d+);(\d+;\d+)M", raw):
            return {"0": "click", "35": "move"}.get(mouse[1], ""), mouse[2]
        if cursor := re.fullmatch(r"\x1b\[(\d+;\d+)R", raw):
            return "at", cursor[1]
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


def ask_key(keys, region):
    """Ask for the DeepSeek API key, unless there is one from last time. Returns False to quit."""
    if kept.read(kept.KEY):
        return True
    key, note = "", ""

    def draw(note):
        room = shutil.get_terminal_size((80, 24)).columns - 4
        shown = key if len(key) < 8 else key[:3] + "\u2022" * min(28, len(key) - 7) + key[-4:]  # enough to recognize it
        above = [f"{BOLD}Your DeepSeek API key{RESET}", "",
                 "Lucy talks to DeepSeek through its API, which your DeepSeek credit pays for.",
                 "Paste your key here. You only have to do this once: it's saved on this Mac.", "",
                 f"{PINK}\u276f{RESET} {shown[:room]}", ""]
        region.draw([*above, note[:room] if note else "", f"{DIM}Enter to save it, Tab to get a key on DeepSeek's site, Esc to quit{RESET}"],
                    5, 2 + len(shown[:room]))

    while True:
        draw(note)
        name, text = keys.get()
        if name in ("esc", "eof"):
            region.draw([""])
            return False
        if name == "tab":
            subprocess.run(["/usr/bin/open", deepseek.KEYS], capture_output=True)
        elif name == "text":
            key, note = key + "".join(text.split()), ""
        elif name in ("back", "word", "clear"):
            key, note = key[:-1] if name == "back" else "", ""
        elif name == "enter" and key:
            draw("Checking...")
            try:
                key = deepseek.clean(key)
                deepseek.balance(key)  # it is the one that counts: a key without credit is fine, and Lucy says so
            except deepseek.ApiError as exc:
                note = f"{exc} Make sure you copied all of it." if exc.kind == "key" else str(exc)
                continue
            try:
                kept.write(kept.KEY, key)
            except OSError as exc:
                note = f"The key works, but it couldn't be saved: {exc.strerror}"
                continue
            region.draw([""])
            return True


def agreed(keys, draw):
    """Show what Lucy may do, and wait until the user agrees with a click or Enter. "skip" if they don't want to."""
    places, shape = [], ""
    draw(f"{DIM}You only turn Lucy on in each list that opens. She does the rest, then starts.{RESET}", "",
         f"{BUTTON}{' ' * len(AGREE)}{RESET}", f"{BUTTON}{AGREE}{RESET}   {SKIP}", f"{BUTTON}{' ' * len(AGREE)}{RESET}")
    sys.stdout.write("\033[?1003h\033[?1006h")  # report the mouse
    try:
        while True:
            sys.stdout.flush()
            name, text = keys.get()
            if name == "eof" or text.lower() == "q":
                raise EOFError
            if name == "enter" or text.lower() == "s":
                return "agree" if name == "enter" else "skip"
            if name in ("click", "move"):
                places.append((name, *map(int, text.split(";"))))
                sys.stdout.write("\033[6n")  # where is the cursor, and so the button's last line?
            elif name == "at" and places:
                name, x, y = places.pop(0)
                up = int(text.split(";")[0]) - y
                over = "agree" if 0 <= up <= 2 and x <= len(AGREE) else "skip" if up == 1 and 0 <= x - len(AGREE) - 3 <= len(SKIP) + 1 else ""
                if name == "click" and over:
                    return over
                if shape != ("pointer" if over else "default"):
                    shape = "pointer" if over else "default"
                    sys.stdout.write(f"\033]22;{shape}\033\\")
    finally:
        sys.stdout.write("\033[?1003l\033[?1006l\033]22;default\033\\")


def set_up(app, keys, region, bring_back, again=False):
    """Get the user's OK for everything macOS hasn't allowed yet for app, the one Lucy runs in. They agree once, and Lucy
    goes through it. Returns False to quit, or "restart" if what is on now only counts for a new process.

    With again, also after the user has finished or skipped this before. An updated app needs all of it once more, and so does
    one that lost something it had."""
    before = remembered().get(app, {})
    updated = bool(before.get("finished")) and before.get("build", "") != BUILD  # macOS takes this for another app then
    on, had = granted(), before.get("on", []) if before.get("finished") and not updated else []
    if set(had) - set(on):
        on = granted_now()  # this process may still have an old answer
    lost = bool(set(had) - set(on))
    if before.get("finished") and not again and not updated and not lost:
        return True
    asked = before.get("apps") and not again and not updated and not lost
    grouped = tab_group.connected() or not again and tab_group.added()
    refused = not again and before.get("group") == "no"  # they went on without the extension before
    chrome = app_call("installed", "com.google.Chrome")

    current, tried = None, []
    title = ("Lucy was updated, so macOS needs your OK again" if updated else
             "macOS took back something Lucy needs" if lost else "Before Lucy starts")

    def draw(*below):
        rows = [(key, name, about) for key, name, about, _ in SWITCHES]
        rows.append(("apps", "Other apps", "lets Lucy use " + " and ".join(", ".join(APPS.values()).rsplit(", ", 1))))
        if chrome:
            rows.append(("group", "Chrome extension", "keeps Lucy's tabs in one group, out of your way"))
        lines = [f"{BOLD}{title}{RESET}", "",
                 "Lucy does tasks on this Mac for you. By agreeing, you let her and the scripts she runs use:", ""]
        for key, name, about in rows:
            done = {"apps": asked, "group": grouped}.get(key, key in on)
            mark = "✓" if done else f"{PINK}❯" if key == current else " "
            about = about[:max(0, shutil.get_terminal_size((80, 24)).columns - 21)]  # a line that wraps can't be redrawn
            lines.append(f"{mark} {name:<18}{RESET}{DIM}{about}{RESET}")
        lines += ["", *below]
        region.draw(lines, len(lines) - 1)

    def pressed(wait=None):
        key, text = keys.get(wait)
        if key == "eof" or text.lower() == "q":
            raise EOFError
        return key == "enter"

    try:
        if agreed(keys, draw) == "skip":
            region.draw([""])
            remember(app, finished=True, build=BUILD, on=on)
            return True

        for path in other_copies(APP_ID, BUILD) if APP_ID else []:
            draw(f"There is another version of Lucy in {BOLD}{os.path.dirname(path)}{RESET}. macOS lets only one of them in.",
                 f"{DIM}Enter to move that one to the Trash, s to keep it{RESET}")
            while (key := keys.get())[0] != "enter" and key[1].lower() != "s":
                if key[0] == "eof" or key[1].lower() == "q":
                    raise EOFError
            if key[0] == "enter":
                put_in_trash(path)

        for key, name, _, _ in SWITCHES:
            if key in on:
                continue
            current = key
            tried.append(key)
            draw(f"Turn on {BOLD}{app}{RESET} in the list that just opened: {name}.",
                 f"{DIM}Not in the list? Add it with +. If macOS offers Quit & Reopen, choose Later.{RESET}",
                 f"{DIM}Lucy goes on by herself. Enter to go on without it{RESET}")
            if APP_ID:
                forget(key, APP_ID)
            request(key)
            while key not in on and not pressed(0.7):
                on = granted_now()

        current = "apps"
        if not asked:
            for bundle in APPS:
                draw(f"Click {BOLD}Allow{RESET} when macOS asks about {APPS[bundle]}.")
                ask_about(bundle)
            asked = True
            remember(app, apps=True)

        current = "group"
        if chrome and not grouped and not refused:
            tab_group.put_in_place()
            tab_group.show_where()
            draw(f"In Chrome, turn on {BOLD}Developer mode{RESET} at the top right of the page that just opened.",
                 f"Then drag the folder {BOLD}Lucy for Chrome{RESET} from Finder onto that page.",
                 f"{DIM}Lucy goes on by herself. Enter to go on without it{RESET}")
            while not grouped and not pressed(0.7):
                grouped = tab_group.connected()
            if not grouped:
                tab_group.take_away()
            remember(app, group="yes" if grouped else "no")
    except EOFError:
        region.draw([""])
        return False

    remember(app, finished=True, build=BUILD, on=on)
    current = None
    bring_back()
    missing = [name for key, name, _, _ in SWITCHES if key not in on] + [name for bundle, name in APPS.items() if may_control(bundle) is False]
    if missing:
        draw(f"Not on yet: {', '.join(missing)}. Lucy works without, but can't do everything.",
             f"To see this again: Set Up Permissions in the {app} menu", f"{DIM}Enter to start Lucy, q to quit{RESET}")
        try:
            while not pressed():
                pass
        except EOFError:
            region.draw([""])
            return False
    region.draw([""])
    return "restart" if tried else True
