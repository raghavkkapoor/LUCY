"""The pieces of Lucy's window."""
import subprocess
import time
from threading import Semaphore, Thread

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.containers import Horizontal, HorizontalScroll, Vertical
from textual.highlight import highlight
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, Switch

from helpers.app import duration
from window.files import badge, preview, short_name
from window.keyboard import InOrder

HOVER = "#454545"  # behind anything clickable while the mouse is on it


# ============================================================
# ATTACHED FILES
# ============================================================

class RemoveFile(Static):
    def on_click(self, event):
        event.stop()
        self.app.act("detach", path=self.query_ancestor(FileCard).path)


class FileCard(Vertical):
    """A small preview with the file's name. Clicking it opens the file."""

    WIDTH, HEIGHT = 16, 5
    loading_previews = Semaphore(4)

    DEFAULT_CSS = f"""
    FileCard {{ width: 16; height: 6; margin-right: 1; background: #2b2b2b; pointer: pointer; }}
    FileCard:hover {{ background: {HOVER}; }}
    FileCard .picture {{ height: 5; width: 16; content-align: center middle; }}
    FileCard .caption {{ height: 1; width: 16; }}
    FileCard .name {{ width: 1fr; color: #b0b0b0; }}
    RemoveFile {{ width: 3; text-align: center; color: #d6a7b3; }}
    RemoveFile:hover {{ background: #b33a4a; color: #ffffff; }}
    """

    def __init__(self, path, removable=False):
        super().__init__()
        self.path, self.removable = path, removable
        self.picture = Static(badge(path, self.WIDTH, self.HEIGHT), classes="picture")

    def compose(self) -> ComposeResult:
        yield self.picture
        with Horizontal(classes="caption"):
            yield Static(Text(short_name(self.path, self.WIDTH - (3 if self.removable else 0))), classes="name")
            if self.removable:
                yield RemoveFile("\u2715")

    def on_mount(self):
        Thread(target=self.load, daemon=True).start()

    def load(self):
        with self.loading_previews:
            picture = preview(self.path, self.WIDTH, self.HEIGHT)
        if picture is not None:
            try:
                self.app.call_from_thread(self.picture.update, picture)
            except Exception:
                pass  # removed, or Lucy is closing

    def on_click(self):
        subprocess.Popen(["/usr/bin/open", self.path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class FileRow(HorizontalScroll):
    DEFAULT_CSS = """
    FileRow {
        height: auto;
        overflow-y: hidden;
        scrollbar-size-horizontal: 1;
        scrollbar-color: #5a5a5a;
        scrollbar-color-hover: #8a8a8a;
        scrollbar-color-active: #d6a7b3;
        scrollbar-background: #2b2b2b;
        scrollbar-background-hover: #2b2b2b;
        scrollbar-background-active: #2b2b2b;
    }
    """
    can_focus = False


# ============================================================
# SESSION HISTORY
# ============================================================

class Message(Vertical):
    """What the user asked, with any files, on the right."""

    DEFAULT_CSS = """
    Message { height: auto; align-horizontal: right; margin: 1 0; }
    Message .bubble { width: auto; max-width: 80%; border: round #6a6a6a; padding: 0 1; }
    Message FileRow { width: auto; max-width: 80%; margin-top: 1; }
    """

    def __init__(self, text, files):
        super().__init__()
        self.text, self.files = text, files

    def compose(self) -> ComposeResult:
        yield Static(Text(self.text), classes="bubble")
        if self.files:
            with FileRow():
                for path in self.files:
                    yield FileCard(path)


class FoldTitle(Static):
    def on_click(self, event):
        event.stop()
        self.parent.toggle()


class Fold(Vertical):
    """A line in the history. Clicking it shows or hides what's behind it."""

    DEFAULT_CSS = f"""
    Fold {{ height: auto; }}
    FoldTitle {{ width: auto; height: 1; }}
    Fold.opens > FoldTitle {{ pointer: pointer; }}
    Fold.opens > FoldTitle:hover {{ background: {HOVER}; }}
    Fold > .inside {{ height: auto; border-left: solid #4a4a4a; padding: 0 1; color: #b0b0b0; }}
    """

    def __init__(self, label, inside):
        super().__init__()
        self.label, self.expanded = label, False
        self.heading = FoldTitle()
        self.inside = inside
        self.inside.add_class("inside")
        self.inside.display = False

    def compose(self) -> ComposeResult:
        yield self.heading
        yield self.inside

    def on_mount(self):
        self.draw()

    def on_resize(self):
        self.draw()

    def can_open(self):
        return True

    def title(self, room):
        """The words of the title, in at most this many columns."""
        text = Text(self.label, "#b0b0b0")
        text.truncate(room, overflow="ellipsis")
        return text

    def arrow_color(self):
        return "#b0b0b0"

    def draw(self):
        text = self.title(max(10, (self.size.width or 80) - 2))
        self.set_class(self.can_open(), "opens")
        if self.can_open():
            text.append(" \u2304" if self.expanded else " \u203a", self.arrow_color())
        self.heading.update(text)

    def expand(self, on):
        self.expanded = on and self.can_open()
        self.inside.display = self.expanded
        self.draw()

    def toggle(self):
        self.expand(not self.expanded)


class Step(Fold):
    """One piece of work: some thinking, or a command with its code and output."""

    DEFAULT_CSS = f"""
    Step .review {{ height: 1; margin: 1 0; }}
    Step .review Button {{ margin-right: 2; }}
    Step .review #run:hover {{ background: #8fe0a8; color: #000000; text-style: bold; }}
    Step .review #deny:hover {{ background: #ff7b8e; color: #000000; text-style: bold; }}
    Step FileRow {{ margin: 0 0 1 0; }}
    """

    def __init__(self, id, label, code, output=""):
        super().__init__(label, Static())
        self.step, self.code, self.text, self.live = id, code, output, False
        self.colored = self.buttons = None

    def expand(self, on):
        super().expand(on)
        self.fill()

    def set_output(self, text, live):
        self.text, self.live = text, live
        self.fill()

    def fill(self):
        """Show the code and the output, once somebody looks."""
        if self.expanded:
            self.colored = self.colored or highlight(self.code, language="python")
            output = ("\n\nOutput so far\n" if self.live else "\n\nOutput\n", "bold"), self.text
            self.inside.update(Content.assemble(self.colored, *output if self.text else ()))

    def add_files(self, paths):
        self.mount(FileRow(*[FileCard(p) for p in paths]))

    def finish(self, label):
        self.label = label
        self.draw()

    def start_review(self):
        run = Button("Run", variant="success", compact=True, id="run")
        deny = Button("Deny", variant="error", compact=True, id="deny")
        run.can_focus = deny.can_focus = False  # typing stays in the task box
        self.buttons = Horizontal(run, deny, classes="review")
        self.mount(self.buttons)
        self.expand(True)

    def end_review(self):
        if self.buttons:
            self.buttons.remove()
        self.expand(False)


class Thought(Static):
    """What DeepSeek thought, in the opened status line."""

    def __init__(self, text="", **options):
        super().__init__(Content(text), **options)
        self.text = text

    def grow(self, keep, text):
        self.text = self.text[:keep] + text
        self.update(Content(self.text))

    DEFAULT_CSS = "Thought { color: #9a9a9a; } Thought.more { margin-bottom: 1; }"


class Work(Fold):
    """One task's status line. It says what Lucy is doing now, and opens to show every step."""

    PINK, LIGHT = "#d6a7b3", "#fdf3f6"

    def __init__(self, label="Thinking", *steps, age=0, working=True):
        super().__init__(label, Vertical(*steps))
        self.started, self.waited = time.monotonic() - age, 0
        self.detail, self.steps, self.tick = "", len(steps), 0
        self.working, self.asking = working, None  # asking: (when it began to wait for the user, whether it was open)

    def on_mount(self):
        self.draw()
        if self.working:
            self.clock = self.set_interval(0.08, self.animate_title)

    def animate_title(self):
        if not self.working:
            self.clock.stop()
        elif self.is_on_screen:  # not in a chat that isn't open
            self.tick += 1
            self.draw()

    def can_open(self):
        return self.steps > 0

    def arrow_color(self):
        return self.PINK

    def took(self):
        """How long the work took, without the time spent waiting for the user."""
        now = self.asking[0] if self.asking else time.monotonic()
        return duration(now - self.started - self.waited)

    def title(self, room):
        clock = f" \u00b7 {self.took()}" if self.working and not self.asking else ""
        label = Text(self.label)
        label.truncate(room - len(clock), overflow="ellipsis")
        text = Text()
        # A light runs along the words while there is work going on.
        light = self.tick % (len(label.plain) + 12) - 2 if self.working and not self.asking else -9
        for i, letter in enumerate(label.plain):
            near = abs(i - light)
            text.append(letter, f"bold {self.LIGHT}" if near < 2 else "#e9cdd5" if near < 4 else self.PINK)
        text.append(clock, self.PINK)
        spare = room - text.cell_len - 3
        if self.detail and self.working and spare > 8:
            detail = Text(f"   {self.detail}", "#8c8c8c")
            detail.truncate(spare + 3, overflow="ellipsis")
            text.append_text(detail)
        return text

    def show(self, label, detail=""):
        self.label, self.detail = label, detail
        self.draw()

    async def add(self, step):
        self.steps += 1
        for thought in self.inside.query(Thought):
            thought.add_class("more")  # something follows it
        await self.inside.mount(step)
        self.draw()

    def start_review(self):
        self.asking = time.monotonic(), self.expanded
        self.show("Run this command?")
        self.expand(True)

    def end_review(self):
        if not self.asking:
            return
        began, was_open = self.asking
        self.waited += time.monotonic() - began
        self.asking = None
        self.expand(was_open)

    def finish(self, label):
        self.working = False
        self.show(label)


class Queued(Vertical):
    """A message that waits for the current task. Its button sends it straight away."""

    DEFAULT_CSS = f"""
    Queued {{ height: auto; border: round #d6a7b3; padding: 0 1; }}
    Queued .text {{ max-height: 3; }}
    Queued .below {{ height: 1; }}
    Queued .below .send {{ background: #d6a7b3; color: #222222; text-style: bold; margin-right: 1; min-width: 12; }}
    Queued .below .send:hover {{ background: #f0c9d4; color: #000000; text-style: bold; }}
    Queued .note {{ width: 1fr; color: #8c8c8c; text-align: right; text-wrap: nowrap; text-overflow: ellipsis; }}
    """

    def __init__(self, id, text, files):
        super().__init__()
        self.number, self.text, self.files = id, text, files  # files: how many
        self.button = Button("Send now", compact=True, classes="send")
        self.button.can_focus = False
        self.note = Static("", classes="note", markup=False)

    def compose(self) -> ComposeResult:
        yield Static(Text(self.text), classes="text")
        with Horizontal(classes="below"):
            yield self.button
            yield RemoveQueued("Remove")
            yield self.note

    def explain(self, can_interrupt):
        self.button.display = can_interrupt
        files = f"{self.files} attached \u00b7 " if self.files else ""
        self.note.update(files + ("Waits for the current task" if can_interrupt else "Starts when DeepSeek is ready"))

    def on_button_pressed(self, event):
        event.stop()
        self.app.act("now", id=self.number)


# ============================================================
# QUESTIONS AND THE TITLE
# ============================================================

class Confirm(ModalScreen):
    """A question in the middle of the window. Gives back whether the user agreed."""

    DEFAULT_CSS = """
    Confirm { align: center middle; }
    Confirm > Vertical { width: 54; max-width: 90%; height: auto; padding: 1 2; background: #2b2b2b; border: round #6a6a6a; }
    Confirm .question { text-style: bold; color: #ffffff; }
    Confirm .more { margin: 1 0; color: #b0b0b0; }
    Confirm Horizontal { height: 1; align-horizontal: right; }
    Confirm Button { margin-left: 2; min-width: 12; }
    Confirm #cancel { background: #4a4a4a; color: #ffffff; }
    Confirm #agree { background: #c23b4e; color: #ffffff; }
    Confirm #cancel:hover, Confirm #cancel:focus { background: #6a6a6a; text-style: bold; }
    Confirm #agree:hover, Confirm #agree:focus { background: #ff5c72; color: #000000; text-style: bold; }
    """

    def __init__(self, question, more, agree):
        super().__init__()
        self.question, self.more, self.agree = question, more, agree

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(self.question), classes="question")
            yield Static(self.more, classes="more", markup=False)
            with Horizontal():
                yield Button("Cancel", compact=True, id="cancel")
                yield Button(self.agree, compact=True, id="agree")

    def on_mount(self):
        self.query_one("#cancel").focus()  # so that Enter doesn't agree by accident

    def on_key(self, event):
        if event.key in ("left", "right"):
            self.focus_next()

    def on_button_pressed(self, event):
        event.stop()
        self.dismiss(event.button.id == "agree")


class NameInput(InOrder, Input):
    """A box for a chat's name."""
    BINDINGS = [
        Binding("ctrl+a,super+a,f7", "select_all", "Select all"),  # F7 is what Lucy Terminal.app sends, see View.swift
        Binding("super+x", "cut", "Cut"),
    ]


class ChatTitle(Horizontal):
    """The open chat's name. Clicking it lets the user change it."""

    DEFAULT_CSS = f"""
    ChatTitle {{ width: 1fr; height: 1; }}
    ChatTitle .name {{ width: auto; max-width: 100%; height: 1; color: #d0d0d0; text-style: bold; text-wrap: nowrap; text-overflow: ellipsis; }}
    ChatTitle.named .name {{ pointer: pointer; }}
    ChatTitle.named .name:hover {{ background: {HOVER}; color: #ffffff; }}
    ChatTitle Input, ChatTitle Input:focus {{ display: none; height: 1; width: 1fr; border: none; padding: 0; background: {HOVER}; color: #ffffff; }}
    ChatTitle.editing .name {{ display: none; }}
    ChatTitle.editing Input {{ display: block; }}
    """

    def __init__(self):
        super().__init__()
        self.title = "New chat"
        self.name_line = Static("New chat", classes="name", markup=False)
        self.name_line.tooltip = "Click to rename"
        self.box = NameInput(max_length=100, compact=True, select_on_focus=False)

    def compose(self) -> ComposeResult:
        yield self.name_line
        yield self.box

    def show(self, title, can_rename):
        self.title = title
        self.set_class(can_rename, "named")
        self.name_line.update(title)

    def edit(self):
        if self.has_class("named"):
            self.add_class("editing")
            self.box.value = self.title
            self.box.cursor_position = len(self.title)
            self.box.focus()

    def stop_editing(self):
        self.remove_class("editing")
        self.app.editor.focus()

    def on_click(self, event):
        if event.widget is self.name_line:
            self.edit()

    def on_input_submitted(self, event):
        event.stop()
        title = " ".join(event.value.split())
        self.stop_editing()
        if title and title != self.title:
            self.app.rename_chat("", title)


# ============================================================
# CONTROLS
# ============================================================

class Action(Static):
    """A word or icon that runs a command, or calls a function, when clicked."""

    DEFAULT_CSS = f"""
    Action {{ width: auto; padding: 0 1; color: #d6a7b3; pointer: pointer; }}
    Action:hover {{ background: {HOVER}; color: #ffffff; }}
    """

    def __init__(self, label, command, hint=None, **options):
        super().__init__(label, **options)
        self.command = command
        self.tooltip = hint

    def on_click(self):
        if callable(self.command):
            self.command()
        else:
            self.app.run_command(self.command)


class RemoveQueued(Action):
    def __init__(self, label):
        super().__init__(label, "")

    def on_click(self, event):
        event.prevent_default()  # it isn't a command
        self.app.act("unqueue", id=self.query_ancestor(Queued).number)


class Toggle(Horizontal):
    """A switch with a word on its left, and maybe one on its right. Clicking the words works too."""

    DEFAULT_CSS = f"""
    Toggle {{ width: auto; height: 1; pointer: pointer; margin-left: 3; }}
    Toggle:hover {{ background: {HOVER}; }}
    Toggle Static {{ width: auto; color: #808080; }}
    Toggle .chosen {{ color: #ffffff; text-style: bold; }}
    Toggle Switch, Toggle Switch:focus {{ width: 6; height: 1; border: none; padding: 0; margin: 0 1; }}
    Toggle Switch > .switch--slider, Toggle Switch:hover > .switch--slider {{ color: #d6a7b3; background: #555555; }}
    Toggle Switch.-on > .switch--slider, Toggle Switch.-on:hover > .switch--slider {{ color: #4ec94e; background: #555555; }}
    """

    def __init__(self, name, on, left, right=""):
        super().__init__()
        self.switch = Switch(on, id=name)
        self.switch.can_focus = False
        self.left, self.right = Static(left), Static(right)
        self.one_word = not right

    def compose(self) -> ComposeResult:
        yield self.left
        yield self.switch
        if not self.one_word:
            yield self.right

    def on_mount(self):
        self.light()

    def show(self, on):
        """Take over how it is set, without telling anyone."""
        with self.prevent(Switch.Changed):
            self.switch.value = on
        self.light()

    def light(self):
        """Light up the word that applies."""
        self.left.set_class(self.switch.value == self.one_word, "chosen")
        self.right.set_class(self.switch.value, "chosen")

    def on_click(self):
        self.switch.toggle()

    def on_switch_changed(self):
        self.light()
