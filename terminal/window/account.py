"""The user at the top right, with what is left on their DeepSeek account, and the box that asks for their API key."""
import os
import re
import shutil
import subprocess
import time
from threading import Thread

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.geometry import Offset
from textual.screen import ModalScreen
from textual.widgets import Button, Static, TextArea

from deepseek import KEYS, TOP_UP
from helpers import kept
from helpers.app import BAD, FOLDER, notify
from helpers.usage import tokens_of
from window.files import pick_files
from window.front import bring_lucy_to_front
from window.keyboard import InOrder
from window.pictures import Picture
from window.widgets import HOVER, Action, NameInput

PINK, GREEN, YELLOW, RED, GRAY = "#d6a7b3", "#7ddb5a", "#ffff00", "#ff6b6b", "#8c8c8c"
COLORS = {"ok": GREEN, "none": YELLOW, "empty": RED, "offline": YELLOW, "wait": GRAY}
LOW = 0.1       # the bar turns yellow below this part


def open_page(address):
    subprocess.Popen(["/usr/bin/open", address], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def own_name():
    """The user's name on this Mac. DeepSeek's API doesn't know one."""
    name = subprocess.run(["/usr/bin/id", "-F"], capture_output=True, text=True).stdout
    return " ".join(name.split()) or os.path.basename(os.path.expanduser("~"))


def own_picture():
    """The picture the user chose for Lucy, or else the one of their account on this Mac, or ""."""
    if os.path.exists(kept.PICTURE):
        return kept.PICTURE
    account = "/Users/" + os.path.basename(os.path.expanduser("~"))
    said = subprocess.run(["/usr/bin/dscl", ".", "-read", account, "JPEGPhoto"], capture_output=True, text=True).stdout
    digits = re.sub(r"\s", "", said.partition("JPEGPhoto:")[2])
    if re.fullmatch(r"([0-9a-f]{2})+", digits):
        path = os.path.join(FOLDER, "account.jpg")
        with open(path, "wb") as f:
            f.write(bytes.fromhex(digits))
        return path
    said = subprocess.run(["/usr/bin/dscl", ".", "-read", account, "Picture"], capture_output=True, text=True).stdout
    path = said.partition("Picture:")[2].strip()
    return path if os.path.isfile(path) else ""


def initials(name, width, height):
    """What stands in for the picture."""
    letters = "".join(word[0] for word in name.split()[:2]).upper() or "?"
    lines = [" " * width] * height
    lines[(height - 1) // 2] = letters.center(width)
    return Text("\n".join(lines), f"bold #222222 on {PINK}")


def short(count):
    """A number of tokens in a few characters: 950, 12.3K or 1.2M."""
    for size, letter in ((1_000_000, "M"), (1_000, "K")):
        if count >= size * 0.9995:
            return f"{count / size:.{1 if count < 99.95 * size else 0}f}".removesuffix(".0") + letter
    return str(count)


def bar(part, width):
    """How much credit is left, as a line that gets shorter."""
    halves = min(2 * width, max(1 if part > 0 else 0, round(part * 2 * width)))
    text = Text("\u2501" * (halves // 2) + "\u2578" * (halves % 2), YELLOW if part < LOW else PINK)
    return text.append("\u2501" * (width - text.cell_len), "#4a4a4a")


class AccountBar(Horizontal):
    """The user's picture and name, what is left on their account and what they used today. A click shows more."""

    DEFAULT_CSS = f"""
    AccountBar {{ width: auto; height: 2; pointer: pointer; padding: 0 1; }}
    AccountBar:hover {{ background: {HOVER}; }}
    AccountBar .words {{ width: auto; height: 2; margin-left: 1; }}
    AccountBar Static {{ width: auto; }}
    """
    about, name_now, wide = {"state": "wait", "label": "Connecting"}, "", True

    def __init__(self):
        super().__init__()
        self.picture = Picture("", 4, 2, Text(""), round=True)
        self.name_line, self.meter = Static(), Static()

    def compose(self) -> ComposeResult:
        yield self.picture
        with Vertical(classes="words"):
            yield self.name_line
            yield self.meter

    def fit(self, room):
        """There are so many columns for this and the chat's title."""
        self.wide = room >= 84
        self.draw()

    def draw(self):
        about = self.about
        color = COLORS[about["state"]]
        name = Text(self.name_now, "#ffffff", no_wrap=True)
        name.truncate(28 if self.wide else 20, overflow="ellipsis")
        if about["state"] == "ok":
            meter = bar(about["part"], 10).append(f" {about['left']} left", "#d0d0d0")
            if self.wide:
                meter.append(f" \u00b7 {short(tokens_of(about['today']))} tokens today", GRAY)
            self.name_line.update(name.append(" \u2713", GREEN))
        else:
            meter = Text(f"\u25cf {about['label']}", color)
            self.name_line.update(name)
        meter.no_wrap = True
        self.meter.update(meter)

    def on_click(self):
        panel = self.app.query_one(AccountPanel)
        if panel.just_closed:
            panel.just_closed = False
        else:
            panel.open()


class AccountPanel(Vertical):
    """All about the account, below the user at the top right."""

    WIDTH = 54
    DEFAULT_CSS = f"""
    AccountPanel {{ layer: menus; display: none; width: {WIDTH}; height: auto; background: #333333; border: round #6a6a6a; padding: 0 1; constrain: inside inside; }}
    AccountPanel .who {{ height: 4; margin-bottom: 1; }}
    AccountPanel .who Vertical {{ width: 1fr; height: 4; margin-left: 2; padding-top: 1; }}
    AccountPanel .numbers {{ width: 100%; }}
    AccountPanel .row {{ height: 1; margin-top: 1; }}
    AccountPanel .row Action {{ margin-right: 1; }}
    """
    just_closed = False     # by the press of the mouse that is becoming a click

    def __init__(self):
        super().__init__()
        self.picture = Picture("", 8, 4, Text(""), round=True)
        self.name_line, self.numbers = Static(), Static(classes="numbers")

    def compose(self) -> ComposeResult:
        with Horizontal(classes="who"):
            yield self.picture
            with Vertical():
                yield self.name_line
        yield self.numbers
        with Horizontal(classes="row"):
            yield Action("Add credit", lambda: open_page(TOP_UP), hint="Opens DeepSeek's page for it")
            yield Action("Change key", lambda: self.app.ask_for_key())
            yield Action("Change picture", self.change_picture, hint="Only Lucy shows it. It stays on this Mac")
        with Horizontal(classes="row"):
            yield Action("Your instructions", lambda: self.app.ask_for_instructions(), hint="What Lucy should always know or do")

    def show(self, about, name):
        key = f"API key ending in {about['ends']}" if about.get("ends") else "No API key"
        self.name_line.update(Text.assemble((name, "bold #ffffff"), f"\n{key}", style=GRAY))
        room = self.WIDTH - 4
        if about["state"] in ("ok", "empty"):
            part = about["part"]
            lines = [bar(part, room), Text.assemble((f"{about['left']} left", "bold #ffffff" if about["state"] == "ok" else RED),
                                                    (f" of {about['whole']}", GRAY)), Text()]
        else:
            lines = [Text(f"\u25cf {about['label']}", COLORS[about["state"]]), Text()]
        if "today" in about:
            today, total, since = about["today"], about["total"], about["since"]
            full = f", {about['full']:.0%} full" if about["full"] >= 0.01 else ""
            since = time.strftime("%b %-d", time.strptime(since, "%Y-%m-%d")) if since else ""
            for name, tokens in (("This chat", f"{short(about['chat'])} tokens{full}"),
                                 ("Today", f"{short(tokens_of(today))} tokens ({short(today['read'])} in, {short(today['written'])} out)"),
                                 (f"Since {since}" if since else "In all", f"{short(tokens_of(total))} tokens")):
                lines.append(Text.assemble((f"{name:<16}", GRAY), (tokens, "#e0e0e0")))
        self.numbers.update(Text("\n").join(lines))

    def open(self):
        self.app.act("look")
        above = self.app.query_one(AccountBar).region
        self.absolute_offset = Offset(max(0, above.right - self.WIDTH), above.bottom)
        self.display = True

    def close(self):
        self.display = False

    def pressed(self, event):
        """The mouse was pressed somewhere in the window. That closes this, unless it was in here."""
        self.just_closed = False
        place = int(event.screen_x), int(event.screen_y)
        if self.display and not self.region.contains(*place):
            self.just_closed = self.app.query_one(AccountBar).region.contains(*place)
            self.close()

    def change_picture(self):
        def ask():
            files = pick_files("Choose a picture of you for Lucy", pictures=True)
            bring_lucy_to_front()
            if not files:
                return
            try:
                shutil.copyfile(files[0], kept.PICTURE)
            except OSError as exc:
                notify(f"That picture couldn't be used: {exc.strerror or exc}", tone=BAD)
                return
            self.app.call_from_thread(self.app.show_picture, kept.PICTURE)

        self.close()
        Thread(target=ask, daemon=True).start()


class InstructionsText(InOrder, TextArea):
    BINDINGS = [Binding("shift+enter", "new_line", "New line")]

    def action_new_line(self):
        self.insert("\n")


class InstructionsBox(ModalScreen):
    """What the user wants Lucy to know and do in every task, on top of her own rules.

    It closes once they are in their file, from where every task reads them. Gives back whether they were saved."""

    DEFAULT_CSS = f"""
    InstructionsBox {{ align: center middle; }}
    InstructionsBox > Vertical {{ width: 90; max-width: 94%; height: auto; max-height: 94%; padding: 1 2; background: #2b2b2b; border: round #6a6a6a; }}
    InstructionsBox .question {{ text-style: bold; color: #ffffff; }}
    InstructionsBox .more {{ margin: 1 0; color: #b0b0b0; }}
    InstructionsBox TextArea, InstructionsBox TextArea:focus {{ height: 12; border: round {PINK}; background: #222222; color: #ffffff; padding: 0 1; scrollbar-size-vertical: 1;
        scrollbar-color: #5a5a5a; scrollbar-color-hover: #8a8a8a; scrollbar-color-active: {PINK};
        scrollbar-background: #222222; scrollbar-background-hover: #222222; scrollbar-background-active: #222222; }}
    InstructionsBox .row {{ height: 1; margin-top: 1; }}
    InstructionsBox .note {{ width: 1fr; height: 1; color: {RED}; }}
    InstructionsBox Button {{ margin-left: 2; min-width: 10; }}
    InstructionsBox #cancel {{ background: #4a4a4a; color: #ffffff; }}
    InstructionsBox #save {{ background: {PINK}; color: #222222; }}
    InstructionsBox #cancel:hover, InstructionsBox #cancel:focus {{ background: #6a6a6a; text-style: bold; }}
    InstructionsBox #save:hover, InstructionsBox #save:focus {{ background: #f0c9d4; color: #000000; text-style: bold; }}
    """

    def __init__(self):
        super().__init__()
        self.box = InstructionsText(kept.read(kept.ABOUT), soft_wrap=True, placeholder="For example: Call me Sam. Keep answers short. Save new files in Documents.")
        self.note = Static("", classes="note", markup=False)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Your instructions", classes="question")
            yield Static("Lucy follows these in every chat, from the next task on. Leave it empty to have none.", classes="more", markup=False)
            yield self.box
            with Horizontal(classes="row"):
                yield self.note
                yield Button("Cancel", compact=True, id="cancel")
                yield Button("Save", compact=True, id="save")

    def on_mount(self):
        self.box.focus()
        self.box.move_cursor(self.box.document.end)

    def on_text_area_changed(self, event):
        event.stop()
        over = len(self.box.text.strip()) - kept.LONGEST
        self.note.update(f"{over:,} characters too long" if over > 0 else "")

    def on_button_pressed(self, event):
        event.stop()
        text = self.box.text.strip()
        if event.button.id != "save":
            self.dismiss(False)
            return
        if len(text) <= kept.LONGEST:
            try:
                kept.write(kept.ABOUT, text)
                self.dismiss(True)
                return
            except OSError as exc:
                self.note.update(f"Couldn't be saved: {exc.strerror or exc}")
        self.box.focus()


class KeyBox(ModalScreen):
    """Asks for the API key. It closes once DeepSeek has accepted one."""

    DEFAULT_CSS = f"""
    KeyBox {{ align: center middle; }}
    KeyBox > Vertical {{ width: 80; max-width: 94%; height: auto; padding: 1 2; background: #2b2b2b; border: round #6a6a6a; }}
    KeyBox .question {{ text-style: bold; color: #ffffff; }}
    KeyBox .more {{ margin: 1 0; color: #b0b0b0; }}
    KeyBox NameInput, KeyBox NameInput:focus {{ height: 3; border: round {PINK}; background: #222222; color: #ffffff; padding: 0 1; }}
    KeyBox .said {{ height: auto; min-height: 1; margin: 0 1 1 1; color: {GRAY}; }}
    KeyBox .row {{ height: 1; }}
    KeyBox .fill {{ width: 1fr; }}
    KeyBox Button {{ margin-left: 2; min-width: 10; }}
    KeyBox #cancel {{ background: #4a4a4a; color: #ffffff; }}
    KeyBox #save {{ background: {PINK}; color: #222222; }}
    KeyBox #cancel:hover, KeyBox #cancel:focus {{ background: #6a6a6a; text-style: bold; }}
    KeyBox #save:hover, KeyBox #save:focus {{ background: #f0c9d4; color: #000000; text-style: bold; }}
    """

    def __init__(self, why=""):
        super().__init__()
        self.why = why
        self.box = NameInput(placeholder="sk-...", password=True)
        self.said = Static("", classes="said", markup=False)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Your DeepSeek API key", classes="question")
            yield Static(self.why or "Paste the key that Lucy should use from now on. It's saved in a file on this Mac.", classes="more", markup=False)
            yield self.box
            yield self.said
            with Horizontal(classes="row"):
                yield Action("Get a key", lambda: open_page(KEYS), hint=KEYS)
                yield Static("", classes="fill")
                yield Button("Cancel", compact=True, id="cancel")
                yield Button("Save", compact=True, id="save")

    def on_mount(self):
        self.box.focus()

    def submit(self):
        if self.box.value.strip():
            self.said.update(Text("Checking...", GRAY))
            self.app.act("key", key=self.box.value)

    def answer(self, ok, text):
        """What DeepSeek says about it."""
        if ok:
            self.dismiss()
        else:
            self.said.update(Text(text, RED))

    def on_input_submitted(self, event):
        event.stop()
        self.submit()

    def on_button_pressed(self, event):
        event.stop()
        if event.button.id == "save":
            self.submit()
        else:
            self.dismiss()
