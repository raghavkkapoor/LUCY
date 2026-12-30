"""Lucy's window, drawn with text. It shows what the engine says, and passes on what the user does.

The engine is talks.py, in the folder above this one. The two talk to each other in messages:
the engine says something with tell("name", ...), which ends up in hear_name() here. What the user does goes to the
engine's do_ methods with act("name", ...).
"""
import asyncio
import inspect
import json
import re
import subprocess
import time
import traceback
from queue import SimpleQueue
from threading import Thread, get_ident

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Key, MouseDown, MouseEvent
from textual.widgets import OptionList, Static, TextArea

import helpers.app
from helpers.app import BAD, FOLDER, LOCK, STOP_REQUESTED, notify
from helpers.files import clipboard_files
from talks import WINDOW
from window.account import AccountBar, AccountPanel, InstructionsBox, KeyBox, initials, own_name, own_picture
from window.chats import ChatList, ChatMenu, NameBox, Sidebar, SidebarButton
from window.files import dropped_files, pick_files
from window.front import bring_lucy_to_front
from window.keyboard import InOrder, shift_held
from window.pointer import Pointer
from window.widgets import HOVER, Action, ChatTitle, Confirm, FileCard, FileRow, LeftOpen, Message, Queued, Step, Thought, Toggle, Work

YELLOW, RED, GRAY = "#ffff00", "#ff6b6b", "#8c8c8c"
TONES = {"": "white", "ask": YELLOW, "bad": RED, "quiet": GRAY}


class Line:
    """Where the engine writes what it says, a line of JSON at a time."""

    def __init__(self, window):
        self.window, self.loop = window, asyncio.get_running_loop()

    def write(self, text):
        try:
            self.loop.call_soon_threadsafe(self.window.said.put_nowait, text)
        except RuntimeError:
            pass  # the window is closed already

    def flush(self):
        pass


class TaskBox(InOrder, TextArea):
    """Enter sends the message, Shift+Enter begins a new line."""

    BINDINGS = [
        Binding(
            "shift+enter",
            "insert_newline",
            "Insert newline",
            priority=True,
        ),
    ]

    def action_submit_task(self):
        self.app.submit_task(self.app.menu_pick() or self.text)

    def action_insert_newline(self):
        self.insert("\n")

    # While the command menu is open, the arrow keys and Tab belong to it.
    def action_cursor_up(self, select=False):
        if not self.app.move_menu(-1):
            super().action_cursor_up(select)

    def action_cursor_down(self, select=False):
        if not self.app.move_menu(1):
            super().action_cursor_down(select)

    # Files dropped on the window arrive as pasted paths.
    def _on_paste(self, event):
        files = dropped_files(event.text)
        if files:
            event.stop()
            event.prevent_default()
            self.app.act("attach", paths=files)

    def action_paste(self):
        """Ctrl+V attaches a picture or files from the Mac's clipboard."""
        def look():
            files = clipboard_files(FOLDER)
            if files:
                self.app.act("attach", paths=files)
            elif not STOP_REQUESTED.is_set():
                self.app.call_from_thread(super(TaskBox, self).action_paste)

        Thread(target=look, daemon=True).start()

    def _on_key(self, event):
        # Enter is handled here, not as a binding, so it can't overtake letters typed just before it.
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.action_submit_task()
            return

        pick = self.app.menu_pick()
        if event.key == "tab" and pick:
            event.stop()
            event.prevent_default()
            self.text = pick
            self.move_cursor(self.document.end)


class LucyWindow(App):
    BINDINGS = [
        Binding("escape", "close_open", "Close what is open", priority=True),
        Binding("pageup", "scroll_history(-1)", "Scroll up", priority=True),
        Binding("pagedown", "scroll_history(1)", "Scroll down", priority=True),
    ]

    CSS = f"""
    Screen {{
        layers: default menus;
        background: #222222;
        color: #FFFFFF;
        align: center middle;
    }}

    /* Outer container or main application wrapper if needed, 
       or individual components centered via margin */

    #title {{
        width: 100%;
        background: #222222;
        color: #b0b0b0;
        content-align: center middle;
        text-style: bold;
        border-bottom: solid #d6a7b3;
        margin-bottom: 1;
    }}

    #main-area {{
        height: 1fr;
        width: 95%;
        padding: 1 0 0 0;
    }}

    #box {{
        height: auto;
        width: 100%;
        border: round #d6a7b3;
    }}

    #cmd-input, #cmd-input:focus {{
        height: auto;
        min-height: 3;
        max-height: 10;
        width: 100%;
        background: #222222;
        color: #FFFFFF;
        border: none;
        padding: 0 1;
        scrollbar-size-vertical: 1;
        scrollbar-color: #5a5a5a;
        scrollbar-color-hover: #8a8a8a;
        scrollbar-color-active: #d6a7b3;
        scrollbar-background: #222222;
        scrollbar-background-hover: #222222;
        scrollbar-background-active: #222222;
    }}

    Confirm, KeyBox, InstructionsBox {{
        background: #000000 60%;
    }}

    #tools {{
        height: 1;
        align-horizontal: right;
    }}

    #send {{
        margin: 0 1;
        background: #d6a7b3;
        color: #222222;
        text-style: bold;
    }}

    #send:hover {{
        background: #f0c9d4;
        color: #000000;
    }}

    #send.empty {{
        background: #3a3a3a;
        color: #8c8c8c;
    }}

    Tooltip {{
        background: #3a3a3a;
        color: #ffffff;
        padding: 0 1;
    }}

    #log-view {{
        height: 1fr;
        width: 100%;
        background: #222222;
        border: round #d6a7b3;
        padding: 0 1;
        margin-bottom: 1;
        scrollbar-size-vertical: 1;
        scrollbar-color: #5a5a5a;
        scrollbar-color-hover: #8a8a8a;
        scrollbar-color-active: #d6a7b3;
        scrollbar-background: #222222;
        scrollbar-background-hover: #222222;
        scrollbar-background-active: #222222;
    }}

    #session {{
        height: auto;
    }}

    #columns {{
        height: 1fr;
    }}

    #sidebar {{
        width: 30;
        margin-right: 2;
    }}

    #sidebar.hidden {{
        display: none;
    }}

    #show-chats {{
        display: none;
        margin-right: 1;
    }}

    #show-chats.shown {{
        display: block;
    }}

    #talk {{
        width: 1fr;
    }}

    .view {{
        height: auto;
    }}

    .said {{
        margin-top: 1;
    }}

    #queue {{
        display: none;
        height: auto;
        max-height: 12;
        overflow-y: auto;
        margin-bottom: 1;
        scrollbar-size-vertical: 1;
    }}

    #attachments {{
        display: none;
        margin-top: 1;
    }}

    #menu {{
        display: none;
        height: auto;
        max-height: 8;
        border: none;
        padding: 0;
        background: #2c2c2c;
        color: #8c8c8c;
        text-wrap: nowrap;
        text-overflow: ellipsis;
        pointer: pointer;
    }}

    Toast {{
        pointer: pointer;
    }}

    #menu > .option-list--option-highlighted {{
        background: #2c2c2c;
        color: #d6a7b3;
        text-style: bold;
    }}

    #menu > .option-list--option-hover {{
        background: {HOVER};
        color: #ffffff;
    }}

    #bottom {{
        height: 1;
    }}

    ToastRack {{
        dock: top;
        align: right top;
        margin: 7 3 0 0;
    }}

    #mode-note {{
        width: 1fr;
        text-align: right;
        color: #8c8c8c;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }}

"""

    PLACEHOLDER = "Enter a computer task here, or / for commands\nDrop files or folders here to attach them. Shift+Enter: new line"
    REVIEW_PLACEHOLDER = "y to run, n to deny, or say what to do instead"

    def __init__(self, in_app=False):
        super().__init__()
        self.in_app = in_app        # in the window of Lucy Terminal.app, not in a terminal
        self.said = asyncio.Queue() # what the engine said, and the window hasn't shown yet
        self.todo = SimpleQueue()   # what the user did, and the engine hasn't done yet
        self.chats = []             # the list of chats, as the engine told it
        self.opened, self.title_now = "", "New chat"
        self.key = None             # the number of the chat on screen
        self.views, self.places = {}, {}    # by that number: a chat's history, and where it was left (None: at its end)
        self.works, self.steps, self.thoughts = {}, {}, {}  # what may still change, by number
        self.busy = self.asking = False     # what the chat on screen is doing
        self.waiting = []                   # numbers of the messages that wait in it
        self.auto = self.think = False
        self.user = ""              # their name
        self.sidebar_choice = None  # whether the user asked for the sidebar. If not, it shows when there is room
        self.menu_commands = []     # commands listed in the open menu
        self.typed_since = 0        # when the task box last stopped being empty
        self.follow = True          # stay at the newest message until the user scrolls up
        self.pointer, self.over_clickable = None, False

    def compose(self) -> ComposeResult:
        with Vertical(id="main-area"):
            yield Static("LUCY", id="title")

            with Horizontal(id="columns"):
                yield Sidebar(id="sidebar")

                with Vertical(id="talk"):
                    with Horizontal(id="session"):
                        yield SidebarButton("Show your chats", id="show-chats")  # while the sidebar with its own one is hidden
                        yield ChatTitle()
                        yield AccountBar()

                    history = VerticalScroll(id="log-view")
                    history.can_focus = False  # typing stays in the task box
                    yield history

                    yield Vertical(id="queue")

                    menu = OptionList(id="menu")
                    menu.can_focus = False
                    yield menu

                    yield FileRow(id="attachments")

                    with Vertical(id="box"):
                        yield TaskBox("", id="cmd-input", soft_wrap=True, tab_behavior="indent", placeholder=self.PLACEHOLDER)
                        with Horizontal(id="tools"):
                            yield Action("\U0001f4ce", "/attach", id="attach", hint="Attach files, folders, pictures, etc.")
                            yield Action("\u2191", self.press_send, id="send", classes="empty")

                    with Horizontal(id="bottom"):
                        yield Static("", id="mode-note", markup=False)
                        yield Toggle("think", False, "DeepThink")
                        yield Toggle("auto", False, "Manual", "Auto")

        yield ChatMenu()
        yield AccountPanel()

    def on_mount(self):
        self.ui_thread = get_ident()
        self.pointer = Pointer()
        self.tell_shift_enter()
        self.watch(self.history, "virtual_size", self.on_history_size, init=False)
        self.watch(self.history, "scroll_y", self.on_history_scroll, init=False)
        self.editor.focus()
        helpers.app.APP = Line(self)
        self.run_worker(self.listen())
        Thread(target=self.engine, daemon=True, name="LucyEngine").start()
        Thread(target=self.find_user, daemon=True).start()

    # ---------------- the engine ----------------

    def engine(self):
        """Start it, and then have it do what the user wants, one thing after the other. Runs on a thread of its own."""
        with LOCK:
            WINDOW.do_show()
            WINDOW.start_work()
        while not STOP_REQUESTED.is_set():
            name, about = self.todo.get()
            try:
                with LOCK:
                    getattr(WINDOW, "do_" + name)(**about)
            except Exception as exc:
                traceback.print_exc()
                notify(f"{type(exc).__name__}: {exc}", tone=BAD)

    def act(self, name, **about):
        self.todo.put((name, about))

    async def listen(self):
        while True:
            message = json.loads(await self.said.get())
            hear = getattr(self, "hear_" + message.pop("on"), None)
            if hear is None:
                continue  # nothing here shows it
            try:
                done = hear(**message)
                if inspect.isawaitable(done):
                    await done
            except Exception:  # one bad message doesn't cost the rest
                traceback.print_exc()

    # ---------------- the user and their account ----------------

    def find_user(self):
        name, picture = own_name(), own_picture()
        if not STOP_REQUESTED.is_set():
            self.call_from_thread(self.show_user, name, picture)

    def show_user(self, name, picture):
        self.user = name
        for place in (self.query_one(AccountBar).picture, self.query_one(AccountPanel).picture):
            place.update(initials(name, *place.room))
        self.show_picture(picture)
        self.show_account()

    def show_picture(self, path):
        for place in (self.query_one(AccountBar).picture, self.query_one(AccountPanel).picture):
            place.show(path)

    def show_account(self):
        account = self.query_one(AccountBar)
        account.name_now = self.user
        account.draw()
        self.query_one(AccountPanel).show(account.about, self.user)

    def hear_account(self, **about):
        self.query_one(AccountBar).about = about
        self.show_account()

    def hear_ask_key(self, text):
        if not isinstance(self.screen, KeyBox):
            self.push_screen(KeyBox(text), lambda _: self.editor.focus())

    def ask_for_key(self):
        self.query_one(AccountPanel).close()
        self.hear_ask_key("")

    def ask_for_instructions(self):
        def done(saved):
            if saved:
                self.hear_toast("Saved. Lucy follows your instructions from the next task on.")
            self.editor.focus()

        self.query_one(AccountPanel).close()
        self.push_screen(InstructionsBox(), done)

    def hear_key(self, ok, text=""):
        if isinstance(self.screen, KeyBox):
            self.screen.answer(ok, text)
        if ok:
            self.hear_toast("Lucy uses the new key from now on.")

    # ---------------- what the engine says ----------------

    def hear_modes(self, think, auto):
        self.think, self.auto = think, auto
        for name, on in (("think", think), ("auto", auto)):
            self.query_one("#" + name).parent.show(on)
        self.query_one("#mode-note", Static).update("Runs without asking" if auto else "Asks before running")
        self.refresh_menu()

    def tell_app(self, words):
        """Tell Lucy Terminal.app something that isn't for the screen."""
        if self.in_app and self._driver:
            self._driver.write(f"\x1b]{words}\x07")

    def hear_working(self, now):
        """In any chat. The app asks before it quits then."""
        self.tell_app(f"9001;{int(now)}")

    def hear_toast(self, text, title="", tone=""):
        self.notify(text, title=title, severity={"ask": "warning", "bad": "error"}.get(tone, "information"),
                    timeout=4 + len(text) * 0.045, markup=False)

    def hear_front(self):
        Thread(target=bring_lucy_to_front, daemon=True).start()

    def hear_show(self, path=None, app=None, link=None):
        """Open something that a finished task was about."""
        subprocess.Popen(["/usr/bin/open", link or app or path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---------------- histories ----------------

    async def view(self, key):
        """The history of a chat."""
        if key not in self.views:
            self.views[key] = view = Vertical(classes="view")
            view.display = False
            await self.history.mount(view)
        return self.views[key]

    async def add(self, key, *rows):
        self.follow = self.follow or self.at_newest()
        await (await self.view(key)).mount(*rows)

    async def hear_talk(self, key):
        """Another chat comes on screen."""
        await self.view(key)
        if key == self.key:
            return
        self.places[self.key] = None if self.follow else self.history.scroll_y
        self.key = key
        for number, view in self.views.items():
            view.display = number == key
        place = self.places.get(key)
        if place is None:
            self.go_to_newest()
        else:
            self.follow = False
            self.call_after_refresh(lambda: self.key == key and self.history.scroll_to(y=place, animate=False))

    async def hear_forget(self, key):
        view = self.views.pop(key, None)
        self.places.pop(key, None)
        if view:
            await view.remove()

    def mark_last(self, view):
        """Only the last message always shows what can be done with it."""
        messages = [row for row in view.children if isinstance(row, Message)]
        for message in messages:
            message.set_class(message is messages[-1], "last")

    async def hear_cut(self, talk, id):
        """A message is being replaced: it goes, with everything after it."""
        view = await self.view(talk)
        rows = [*view.children]
        at = next((i for i, row in enumerate(rows) if isinstance(row, Message) and row.number == id), None)
        if at is not None:
            await view.remove_children(rows[at:])
            self.mark_last(view)
            self.call_after_refresh(self.screen.refresh)  # after scrolling, Textual can leave parts of what is gone

    async def hear_left(self, talk, text):
        """Lucy was closed with something left to do in this chat. Without text, that is settled."""
        view = await self.view(talk)
        await view.remove_children(LeftOpen)
        if text:
            await self.add(talk, LeftOpen(text))
            if talk == self.key:
                self.go_to_newest()

    async def hear_past(self, talk, tasks):
        """What was said in a chat before Lucy was opened."""
        rows = []
        for task in tasks:
            if task["task"]:
                rows.append(Message(task["task"], [f["path"] for f in task["files"]], task["id"]))
            if task["parts"]:
                rows.append(Work(task["label"], *[
                    Thought(part["thought"], classes="more") if "thought" in part else Step(0, part["label"], part["code"], part["output"])
                    for part in task["parts"]], working=False))
            if task["result"]:
                rows.append(self.line(task["result"], task["tone"]))
        await (await self.view(talk)).remove_children()
        await self.add(talk, *rows)
        self.mark_last(self.views[talk])
        if talk == self.key:
            self.go_to_newest()

    def line(self, text, tone):
        return Static(Text(text, TONES[tone]), classes="said")

    async def hear_say(self, talk, text, tone):
        await self.add(talk, self.line(text, tone))

    async def hear_message(self, talk, id, text, files):
        await self.add(talk, Message(text, [f["path"] for f in files], id))
        self.mark_last(self.views[talk])
        if talk == self.key:
            self.go_to_newest()

    async def hear_work(self, talk, id, label, age=0):
        self.works[id] = Work(label, age=age)
        await self.add(talk, self.works[id])

    def hear_status(self, id, label, detail):
        if id in self.works:
            self.works[id].show(label, detail)

    def hear_worked(self, id, label):
        if id in self.works:
            self.works.pop(id).finish(label)

    async def hear_thought(self, work, id):
        if work in self.works:
            self.thoughts = {id: Thought()}  # only the last one still grows
            await self.works[work].add(self.thoughts[id])

    def hear_thinking(self, id, keep, text):
        if id in self.thoughts:
            self.thoughts[id].grow(keep, text)

    async def hear_step(self, work, id, label, code):
        if work in self.works:
            self.steps[id] = Step(id, label, code)
            await self.works[work].add(self.steps[id])

    def hear_output(self, id, text, live):
        if id in self.steps:
            self.steps[id].set_output(text, live)

    def hear_shots(self, id, files):
        if id in self.steps:
            self.steps[id].add_files([f["path"] for f in files])

    def hear_stepped(self, id, label):
        if id in self.steps:
            self.steps.pop(id).finish(label)

    def hear_review(self, work, id):
        """A command waits for the user."""
        if work in self.works and id in self.steps:
            self.works[work].start_review()
            self.steps[id].start_review()
            if self.works[work] in self.views[self.key].children:
                self.go_to_newest()

    def hear_reviewed(self, work, id):
        if id in self.steps:
            self.steps[id].end_review()
        if work in self.works:
            self.works[work].end_review()

    def on_button_pressed(self, event):
        self.act("decide", run=event.button.id == "run", step=event.button.query_ancestor(Step).step)

    @property
    def history(self):
        return self.query_one("#log-view", VerticalScroll)

    def at_newest(self):
        return self.history.scroll_y >= self.history.max_scroll_y - 1

    def on_history_scroll(self):
        self.follow = self.at_newest()

    def on_history_size(self):
        if self.follow:
            self.go_to_newest()

    def go_to_newest(self):
        self.follow = True
        self.history.scroll_end(animate=False)

    def action_scroll_history(self, direction):
        if direction < 0:
            self.history.scroll_page_up()
        else:
            self.history.scroll_page_down()

    # ---------------- messages that wait ----------------

    async def hear_queue(self, busy, ready, asking, list):
        """What the chat on screen is doing, and the messages that wait in it."""
        self.busy, self.asking, self.waiting = busy, asking, [task["id"] for task in list]
        self.editor.placeholder = self.REVIEW_PLACEHOLDER if asking else self.PLACEHOLDER
        box = self.query_one("#queue")
        box.display = bool(list)
        shown = {task.number: task for task in box.query(Queued)}
        for number in shown.keys() - set(self.waiting):
            await shown[number].remove()
        for at, task in enumerate(list):
            if task["id"] not in shown:
                shown[task["id"]] = Queued(task["id"], task["text"], task["files"])
                await box.mount(shown[task["id"]], before=at if at < len(box.children) else None)
            shown[task["id"]].explain(busy, ready)
        self.refresh_menu()
        self.show_send()

    # ---------------- chats ----------------

    def hear_chats(self, open, title, list):
        self.chats, self.opened, self.title_now = list, open, title
        self.query_one(ChatTitle).show(title, bool(open))
        self.query_one(ChatList).show(list, open)

    def open_chat(self, chat):
        self.act("open", chat=chat)
        self.editor.focus()

    def rename_chat(self, chat, title):
        """Give a chat another title. Without a chat, the open one."""
        self.act("rename", chat=chat, title=title)

    def pin_chats(self, chats, pin):
        self.act("pin", chats=chats, pin=pin)

    def delete_chats(self, chats):
        """Delete chats, if the user agrees."""
        many, about = len(chats) > 1, [chat for chat in self.chats if chat["id"] in chats]
        if any(chat["state"] in ("busy", "ask") for chat in about):
            self.hear_toast(f"Lucy is working in {'one of these chats' if many else 'this chat'}. Stop her there first.", tone="ask")
            return

        def decided(agreed):
            if agreed:
                self.query_one(ChatList).select(None)
                self.act("delete", chats=chats)
            self.editor.focus()

        question = f"Delete {len(chats)} chats?" if many else f"Delete \u201c{about[0]['title'] if about else 'this chat'}\u201d?"
        self.push_screen(Confirm(question, f"{'They' if many else 'It'}'{'re' if many else 's'} only on this Mac and can't be recovered.", "Delete"), decided)

    def show_sidebar(self, width=0):
        width = width or self.size.width
        shown = width >= 100 if self.sidebar_choice is None else self.sidebar_choice
        self.query_one("#sidebar").set_class(not shown, "hidden")
        self.query_one("#show-chats").set_class(not shown, "shown")
        room = width * 95 // 100 - (32 if shown else 5)
        self.query_one("#mode-note").visible = room >= 76  # it would be cut off
        self.query_one(AccountBar).fit(room)

    def toggle_sidebar(self):
        self.sidebar_choice = self.query_one("#sidebar").has_class("hidden")
        self.show_sidebar()

    def on_resize(self, event):
        self.query_one(ChatMenu).close()
        self.query_one(AccountPanel).close()
        self.show_sidebar(event.size.width)  # self.size is still the old one

    # ---------------- attached files ----------------

    async def hear_files(self, list):
        row, paths = self.query_one("#attachments", FileRow), [f["path"] for f in list]
        shown = {card.path: card for card in row.query(FileCard)}
        for path in shown.keys() - set(paths):
            await shown[path].remove()
        await row.mount(*[FileCard(path, removable=True) for path in paths if path not in shown])
        row.display = bool(paths)
        self.call_after_refresh(self.screen.refresh)  # after scrolling, Textual can leave parts of what is gone
        self.editor.focus()

    def pick_files(self):
        def ask():
            files = pick_files()
            bring_lucy_to_front()
            if files:
                self.act("attach", paths=files)

        Thread(target=ask, daemon=True).start()

    # ---------------- keyboard and mouse ----------------

    def tell_shift_enter(self):
        """Make Shift+Enter known as such in terminals that report it as Enter."""
        pass_on = self._driver.process_message

        def process(message):  # on the thread that reads the keyboard, where Shift can't have been let go yet
            if isinstance(message, Key) and message.key == "enter" and shift_held():
                message = Key("shift+enter", None)
            pass_on(message)

        self._driver.process_message = process

    async def on_event(self, event):
        if isinstance(event, MouseDown) and not event.is_forwarded:  # it comes by again after the widget had it
            for menu in [*self.query(ChatMenu), *self.query(AccountPanel)]:
                menu.pressed(event)
            for box in self.query(NameBox):
                if not box.region.contains(int(event.screen_x), int(event.screen_y)):
                    box.close(save=True)
        await super().on_event(event)
        if self.pointer and isinstance(event, MouseEvent):
            self.pointer.moved(self.over_clickable)

    def _set_pointer_shape(self, shape):
        """Textual calls this when the mouse comes to something with another "pointer" in its CSS."""
        super()._set_pointer_shape(shape)
        self.over_clickable = shape == "pointer"
        if self.pointer:
            self.pointer.changed(self.over_clickable)

    def on_unmount(self):
        self.pointer.leave()

    def action_close_open(self):
        """Esc closes what is open, one thing at a time."""
        editing = [message for message in self.query(Message) if message.box]
        if isinstance(self.screen, (Confirm, KeyBox, InstructionsBox)):
            self.screen.dismiss(False)
        elif self.query_one(ChatMenu).display:
            self.query_one(ChatMenu).close()
        elif self.query_one(AccountPanel).display:
            self.query_one(AccountPanel).close()
        elif self.query(NameBox):
            self.query_one(NameBox).close()
        elif editing:
            next((message for message in editing if message.box.has_focus), editing[-1]).stop_editing()
        elif self.query_one(ChatTitle).has_class("editing"):
            self.query_one(ChatTitle).stop_editing()
        elif self.menu_commands:
            self.show_menu([])
        elif self.query_one(ChatList).picked is not None:
            self.query_one(ChatList).select(None)

    def on_switch_changed(self, event):
        self.act(event.switch.id, on=event.value)

    # ---------------- command menu ----------------

    def commands(self):
        def switch(name, on):
            return f"Turn {name} {'off' if on else 'on'} (now {'on' if on else 'off'})"

        waiting = [("/now", "Send the waiting message now")] if self.waiting and self.busy else []
        return waiting + [
            ("/new", "Start a new chat"),
            ("/attach", "Attach files or folders, or drop them here"),
            ("/think", switch("DeepThink", self.think)),
            ("/auto", switch("auto mode", self.auto)),
            ("/quit", "Close Lucy"),
        ]

    def refresh_menu(self):
        typed = self.editor.text.lower()
        now = [c for c in self.commands() if c[0].startswith(typed)] if typed.startswith("/") else []
        if now or self.menu_commands:
            self.show_menu(now)

    def show_menu(self, commands):
        menu = self.query_one("#menu", OptionList)
        names = [name for name, _ in commands]
        at = menu.highlighted if names == self.menu_commands else 0  # only what it says about them has changed
        self.menu_commands = names
        menu.set_options([Text(f" {name:<10}{about}") for name, about in commands])
        menu.highlighted = at if commands else None
        menu.display = bool(commands)

    def menu_pick(self):
        """The highlighted command, or None if the menu is closed."""
        if not self.menu_commands:
            return None
        return self.menu_commands[self.query_one("#menu", OptionList).highlighted or 0]

    def move_menu(self, step):
        if not self.menu_commands:
            return False
        menu = self.query_one("#menu", OptionList)
        menu.highlighted = ((menu.highlighted or 0) + step) % len(self.menu_commands)
        return True

    def on_option_list_option_selected(self, event):
        if self.menu_commands:
            self.submit_task(self.menu_commands[event.option_index])

    # ---------------- task box ----------------

    @property
    def editor(self):
        return self.query_one("#cmd-input", TaskBox)

    def on_text_area_changed(self, event):
        text, now = self.editor.text, time.monotonic()
        self.show_send()
        if self.follow:
            self.call_after_refresh(self.go_to_newest)  # the box grows with the text
        if not text:
            self.typed_since = 0
        elif not self.typed_since:
            self.typed_since = now
        # Some terminals type out a dropped file's path instead of pasting it.
        if text.startswith(("/", "'")) and len(text) > 8 and now - self.typed_since < 0.5:
            files = dropped_files(text)
            if files:
                self.editor.text = ""
                self.act("attach", paths=files)
                return
        self.refresh_menu()

    def can_stop(self):
        """Whether the button in the task box stops Lucy. With something typed, it sends that."""
        return self.busy and not self.editor.text.strip()

    def show_send(self):
        button, stop = self.query_one("#send"), self.can_stop()
        button.update("\u25a0" if stop else "\u2191")
        button.tooltip = "Stop" if stop else "Send (Enter)"
        button.set_class(not stop and not self.editor.text.strip(), "empty")

    def press_send(self):
        if self.can_stop():
            self.act("stop")
            self.editor.focus()
        else:
            self.editor.action_submit_task()

    def run_command(self, word):
        if word == "/think":
            self.act("think", on=not self.think)
        elif word == "/auto":
            self.act("auto", on=not self.auto)
        elif word in ("/now", "/new"):
            self.act(word[1:])
        elif word == "/attach":
            self.pick_files()
        elif word in ("/quit", "/exit", "quit", "exit"):
            STOP_REQUESTED.set()
            self.exit()
        else:
            self.hear_toast("Unknown command. Type / to see the list.", tone="ask")

    def submit_task(self, text):
        text = text.strip()
        self.editor.text = ""
        self.editor.focus()
        if re.fullmatch(r"/\w*|quit|exit", text, re.I):
            self.run_command(text.lower())
        else:
            self.act("send", text=text)
            self.go_to_newest()
