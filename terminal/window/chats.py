"""The chats on the left: DeepSeek's list, what can be done with one of them, and with several at once."""
import math
import time

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.geometry import Offset
from textual.widgets import Static

from window.widgets import HOVER, Action, NameInput

DOTS = 6        # columns at the end of a chat that open its menu
FADE = 1.8      # seconds in which the dot of a chat that is working fades out and in again
MARKS = {"ask": "#ffff00", "news": "#7ddb5a"}  # a chat that waits for the user, and one with something new


def fading():
    """The colour of the dot of a chat that is working, at this moment."""
    on = 0.5 + 0.5 * math.cos(time.monotonic() / FADE * 2 * math.pi)
    return "#%02x%02x%02x" % tuple(round(low + (high - low) * on) for low, high in zip((0x3a, 0x30, 0x34), (0xff, 0xb3, 0xc6)))


class ChatRow(Static):
    """A line in the list: a chat, or the heading of a group. When the list changes, the lines stay and get other contents,
    so nothing is taken away from under the mouse. For the same reason a press counts, not the click that it may become."""

    DEFAULT_CSS = f"""
    ChatRow {{ height: 1; width: 100%; padding: 0 1; color: #b0b0b0; text-wrap: nowrap; text-overflow: ellipsis; pointer: pointer; }}
    ChatRow.group {{ margin-top: 1; color: #707070; pointer: default; }}
    ChatRow.open {{ background: #3a3034; color: #d6a7b3; text-style: bold; }}
    ChatRow.picked {{ color: #d6a7b3; }}
    ChatRow.under, ChatRow.menu {{ background: {HOVER}; color: #ffffff; }}
    """
    ALLOW_SELECT = False
    heading, chat = "", None    # one of them is set
    picked = None               # whether it is ticked, or None while the user isn't selecting
    under = near = False        # whether the mouse is on it, and on its dots

    def show(self, heading="", chat=None, opened=False, picked=None, menu=False):
        now = heading, chat, opened, picked, menu
        if now != (self.heading, self.chat, self.has_class("open"), self.picked, self.has_class("menu")):
            self.heading, self.chat, self.picked = heading, chat, picked
            self.set_class(chat is None, "group")
            self.set_class(opened, "open")
            self.set_class(bool(picked), "picked")
            self.set_class(menu, "menu")
            self.draw()

    def draw(self):
        self.set_class(self.under and self.chat is not None, "under")
        if self.chat is None:
            self.update(Text(self.heading), layout=False)
            return
        state, room = self.chat["state"], self.content_size.width
        text = Text({None: "", False: "\u25cb ", True: "\u25cf "}[self.picked] + self.chat["title"])
        dots = self.picked is None and (self.under or self.has_class("menu"))
        if room and (dots or state):
            text.truncate(room - (DOTS - 1 if dots else 2), overflow="ellipsis", pad=True)
        if room and dots:
            text.append("  \u22ef  ", "bold #ffffff on #6a6a6a" if self.near or self.has_class("menu") else "bold #ffffff")
        elif room and state:
            text.append(" \u25cf", MARKS.get(state) or fading())
        self.update(text, layout=False)

    def on_mount(self):
        self.draw()

    def on_resize(self):
        self.draw()

    def on_enter(self):
        self.under = True
        self.draw()

    def on_leave(self):
        self.under = self.near = False
        self.draw()

    def on_dots(self, event):
        return event.x >= self.outer_size.width - DOTS

    def on_mouse_move(self, event):
        if self.on_dots(event) != self.near:
            self.near = not self.near
            self.draw()

    def on_mouse_down(self, event):
        chats, menu = self.query_ancestor(ChatList), self.app.query_one(ChatMenu)
        if self.chat is None or event.button not in (1, 3):
            return
        if chats.picked is not None:
            chats.pick(self.chat["id"])
        elif event.button == 3:
            menu.open(self.chat, event)
        elif not self.on_dots(event):
            self.app.open_chat(self.chat["id"])
        elif menu.closed != self.chat["id"]:  # pressing the dots again closes the menu
            menu.open(self.chat, event)


class NameBox(NameInput):
    """Takes a chat's place in the list while the user types a new name for it."""

    DEFAULT_CSS = f"""
    NameBox, NameBox:focus {{ height: 1; width: 100%; border: none; padding: 0 1; background: {HOVER}; color: #ffffff; }}
    """

    def __init__(self, chat):
        super().__init__(chat["title"], max_length=100, compact=True, select_on_focus=True)
        self.chat, self.closed = chat, False

    def on_mount(self):
        self.focus()

    def close(self, save=False):
        if self.closed:
            return
        self.closed = True
        title = " ".join(self.value.split())
        self.query_ancestor(ChatList).renamed(self)
        self.app.editor.focus()
        if save and title and title != self.chat["title"]:
            self.app.rename_chat(self.chat["id"], title)

    def on_input_submitted(self, event):
        event.stop()
        self.close(save=True)

    def on_blur(self):
        if self.app.app_focus:  # the user clicked elsewhere, but still in this window
            self.close(save=True)


class ChatList(VerticalScroll):
    """The user's chats, under DeepSeek's own headings such as Pinned and Today."""

    DEFAULT_CSS = "ChatList { scrollbar-size-vertical: 1; scrollbar-color: #5a5a5a; scrollbar-background: #222222; }"
    can_focus = False
    chats, opened = (), ""
    picked = None       # ids of the chats the user has ticked, or None while they aren't selecting
    everything = False  # they want all of them, also those that DeepSeek's page has yet to load
    asked = 0           # how often it was asked for more of them since the last ones came
    menu = ""           # the id of the chat whose menu is open

    def on_mount(self):
        self.set_interval(0.12, self.fade)
        self.set_interval(3, self.ask_for_more)

    def fade(self):
        for row in self.query(ChatRow):
            if row.chat and row.chat["state"] == "busy" and not row.under:
                row.draw()

    def show(self, chats, opened):
        before, ids = {chat["id"] for chat in self.chats}, {chat["id"] for chat in chats}
        self.chats, self.opened = chats, opened
        if self.everything:
            self.picked = ids
            if ids != before:
                self.asked = 0
                self.ask_for_more()
        elif self.picked:
            self.picked &= ids
        if self.menu and self.menu not in ids:
            self.app.query_one(ChatMenu).close()
        self.draw()

    def draw(self):
        self.query_ancestor(Sidebar).show_picked()
        if self.query(NameBox):
            return  # it would move
        lines, group = [], None
        for chat in self.chats:
            if chat["group"] != group:
                group = chat["group"]
                lines.append({"heading": group})
            lines.append({"chat": chat, "opened": chat["id"] == self.opened, "menu": chat["id"] == self.menu,
                          "picked": None if self.picked is None else chat["id"] in self.picked})
        rows = [row for row in self.query(ChatRow) if not row.has_class("gone")]
        with self.app.batch_update():
            for row in rows[len(lines):]:
                row.add_class("gone")
                row.remove()
            for row, line in zip(rows, lines):
                row.show(**line)
            new = [ChatRow() for _ in lines[len(rows):]]
            self.mount(*new)
            for row, line in zip(new, lines[len(rows):]):
                row.show(**line)

    # ---------------- selecting ----------------

    def select(self, chats):
        """Start selecting with these ticked, or stop with None."""
        self.picked, self.everything = chats, False
        self.draw()

    def select_all(self):
        """Tick every chat. DeepSeek's page only has the newest ones at first, so the others follow as it loads them."""
        self.picked, self.everything, self.asked = {chat["id"] for chat in self.chats}, True, 0
        self.ask_for_more()
        self.draw()

    def loading(self):
        """Whether there may be more chats than the list shows, while the user wants all of them."""
        return self.everything and self.asked < 3

    def ask_for_more(self):
        if self.loading():
            self.asked += 1
            self.app.more_chats()
            self.query_ancestor(Sidebar).show_picked()

    def all_picked(self):
        return bool(self.chats) and len(self.picked or ()) == len(self.chats)

    def pick(self, chat):
        self.picked, self.everything = self.picked ^ {chat}, False
        self.draw()

    def picked_chats(self):
        return [chat for chat in self.chats if chat["id"] in (self.picked or ())]

    # ---------------- the rest ----------------

    def rename(self, chat):
        row = next((row for row in self.query(ChatRow) if row.chat and row.chat["id"] == chat["id"]), None)
        if row and not self.query(NameBox):
            row.display = False
            self.mount(NameBox(chat), after=row)

    def renamed(self, box):
        for row in self.query(ChatRow):
            row.display = True

        async def back():
            await box.remove()
            self.draw()

        self.call_later(back)

    def watch_scroll_y(self, old, new):
        super().watch_scroll_y(old, new)
        if round(new) != round(old):
            self.app.query_one(ChatMenu).close()
        if new > old and new >= self.max_scroll_y - 5:
            self.app.more_chats()


class ChatMenu(Vertical):
    """What the user can do with a chat, where they pressed."""

    DEFAULT_CSS = f"""
    ChatMenu {{ layer: menus; display: none; width: 18; height: auto; background: #333333; border: round #6a6a6a; constrain: inside inside; }}
    ChatMenu Action {{ width: 100%; color: #e0e0e0; }}
    ChatMenu .delete {{ color: #ff6b6b; }}
    """
    chat = None
    closed = ""  # the id of the chat whose menu the last press of the mouse has closed

    def compose(self) -> ComposeResult:
        yield Action("Rename", lambda: self.app.query_one(ChatList).rename(self.chat))
        yield Action("Pin", lambda: self.app.pin_chats([self.chat["id"]], not self.chat["pinned"]), classes="pin")
        yield Action("Select", lambda: self.app.query_one(ChatList).select({self.chat["id"]}))
        yield Action("Delete", lambda: self.app.delete_chats([self.chat["id"]]), classes="delete")

    def pressed(self, event):
        """The mouse was pressed somewhere in the window. That closes the menu, unless it was in there."""
        self.closed = ""
        if self.display and not self.region.contains(int(event.screen_x), int(event.screen_y)):
            self.closed = self.chat["id"]
            self.close()

    def open(self, chat, event):
        self.chat = chat
        self.query_one(".pin").update("Unpin" if chat["pinned"] else "Pin")
        self.absolute_offset = Offset(int(event.screen_x), int(event.screen_y) + 1)
        self.display = True
        self.mark(chat["id"])

    def close(self):
        if self.display:
            self.display = False
            self.mark("")

    def mark(self, chat):
        chats = self.app.query_one(ChatList)
        chats.menu = chat
        chats.draw()

    def on_click(self):
        self.close()


class Sidebar(Vertical):
    """The user's chats, with what can be done with the ticked ones below while they are selecting."""

    DEFAULT_CSS = """
    Sidebar .row { height: 1; }
    Sidebar .fill { width: 1fr; padding: 0 1; }
    Sidebar .picking { display: none; }
    Sidebar.selecting .picking { display: block; }
    Sidebar.selecting .usual { display: none; }
    Sidebar .count { padding-right: 0; color: #ffffff; text-style: bold; text-wrap: nowrap; }
    Sidebar .bar { margin-top: 1; }
    Sidebar .bar Action { width: 1fr; text-align: center; }
    Sidebar .delete { color: #ff6b6b; }
    Sidebar .bar .off { color: #5a5a5a; }
    """

    def compose(self) -> ComposeResult:
        with Horizontal(classes="row usual"):
            yield Action("+ New chat", "/new")
            yield Static("", classes="fill")
            yield Action("Select", lambda: self.query_one(ChatList).select(set()), hint="Pin or delete several chats, or all of them")
        with Horizontal(classes="row picking"):
            yield Static("", classes="fill count")
            yield Action("Select all", self.toggle_all, id="all")
            yield Action("\u2715", self.stop, hint="Stop selecting (Esc)")
        yield ChatList(id="chats")
        with Horizontal(classes="row bar picking"):
            yield Action("Pin", self.pin, classes="pin")
            yield Action("Delete", self.delete, classes="delete")

    def show_picked(self):
        chats = self.query_one(ChatList)
        self.set_class(chats.picked is not None, "selecting")
        count = len(chats.picked or ())
        self.query_one(".count").update(f"{count} selected{'…' if chats.loading() else ''}" if count else "Select chats")
        self.query_one("#all").update("Deselect" if chats.all_picked() else "Select all")
        self.query_one(".bar .pin").update("Unpin" if self.all_pinned() else "Pin")
        for action in self.query(".bar Action"):
            action.set_class(not count, "off")

    def all_pinned(self):
        """Whether the ticked chats are all pinned. Then, like on DeepSeek's site, they can only be unpinned."""
        chats = self.query_one(ChatList).picked_chats()
        return bool(chats) and all(chat["pinned"] for chat in chats)

    def toggle_all(self):
        chats = self.query_one(ChatList)
        if chats.all_picked():
            chats.select(set())
        else:
            chats.select_all()

    def stop(self):
        self.query_one(ChatList).select(None)

    def pin(self):
        chats = [chat["id"] for chat in self.query_one(ChatList).picked_chats()]
        if chats:
            self.app.pin_chats(chats, not self.all_pinned())
            self.stop()

    def delete(self):
        chats = [chat["id"] for chat in self.query_one(ChatList).picked_chats()]
        if chats:
            self.app.delete_chats(chats)
