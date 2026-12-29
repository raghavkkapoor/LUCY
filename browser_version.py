"""The browser version of Lucy: DeepSeek is reached through its web page, in tabs of the user's Chrome (deepseek_chat.py).

A Talk is one chat, and does the work in it on a thread of its own. DeepSeek's page can only be in one chat at a time, so
each chat that works has a tab to itself. Tabs hands them out: a chat gets one that isn't in use, or else a new one.
"""
import json
import re
import shutil
import time
import traceback
from queue import Queue
from threading import Condition, Event, Lock, Thread

from deepseek_chat import BRIDGE, BUSY, SITE, CantEdit, Chat, ChatError, ChromePage, JsDisabled, TabGone
from helpers import kept
from helpers.app import *
from helpers.Constants import *
from helpers.files import MAX_FILES, readable, to_upload, unreadable, uploads
from helpers.history import read_back, same_code
from helpers.lucy_tab import open_tabs
from helpers.talk import BaseTalk, BaseWindow, still_there, stop_talks

MOST_PICKED = 99    # chats that DeepSeek's page can select at a time
MOST_TABS = 5       # chats that can work at the same time
SPARE = 60          # seconds after which a tab that isn't needed any more is closed. One always stays
WAITS = [3, 6, 15, 30, 60, 60, 120, 120, 180]  # seconds between tries when DeepSeek is busy: about ten minutes in all

# ============================================================
# WHAT DEEPSEEK WRITES
# ============================================================

def plain(blocks):
    """Blocks of a reply as plain text."""
    lines = []
    for b in blocks:
        text = b["x"] if "x" in b else "\n".join(" | ".join(row) for row in b.get("rows") or [])
        lead = "  " * b["d"] + b["m"] + " " if b["t"] == "li" else ""
        lines.append(lead + text + ("" if b["t"] == "li" else "\n"))
    return visible(re.sub(r"[\x01-\x04]", "", "\n".join(lines))).strip()


def split_answer(blocks):
    """Python code blocks and the plain text of a reply."""
    code = [b for b in blocks if b["t"] == "code" and b["x"].strip()]
    prose = plain([b for b in blocks if b["t"] != "code"])

    scripts = [b["x"] for b in code if b["lang"].lower() in ("python", "py", "python3")]
    if not scripts:
        others = [b["x"] for b in code if not b["lang"] or b["lang"].lower() in ("code", "text", "plaintext")]
        if any(x.strip().startswith(MAGIC_STOP_WORD) for x in others):
            prose = "\n".join([prose, *others])
        else:
            scripts = others

    # DeepSeek sometimes writes the same command twice in one reply, most often screenshot().
    for i in range(len(scripts) - 1, 0, -1):
        if any(same_code(scripts[i], earlier) for earlier in scripts[:i]):
            del scripts[i]

    return scripts, prose.strip()


# ============================================================
# THE TABS
# ============================================================

class LucyChat(Chat):
    """The page in one tab, with sign-in handled in Lucy's window."""

    signing_in = Lock()     # the user only has to do it once, in one of the tabs

    def __init__(self, page, talk):
        super().__init__(page)
        self.talk = talk    # the Talk that is told when something is wrong

    def signed_out(self):
        waited = self.signing_in.locked()
        with self.signing_in:
            if waited:  # it was done in another tab
                self.page.run("goto", self.page.tab, SITE)
                end = time.monotonic() + 10
                while time.monotonic() < end and not self.page.call("state").get("ready"):
                    time.sleep(0.2)
                return
            talk = self.talk
            asked = talk.say("DeepSeek needs you in the Chrome window that just opened: sign in, or finish the check it shows. "
                             "Lucy comes back by itself afterwards.", ASK)
            connection("Not logged in", "ask")
            self.page.front()
            others = self.page.signed_in_tabs()

            while not STOP_REQUESTED.is_set():
                time.sleep(0.4)
                url = self.page.info()["url"]  # may be another site while signing in with Google or Apple
                if url.startswith(SITE) and "/sign_" not in url and self.page.call("state").get("ready"):
                    break
                now = self.page.signed_in_tabs()
                if now.items() - others.items():  # the user signed in in another tab
                    self.page.run("goto", self.page.tab, SITE)
                others = now

            if not STOP_REQUESTED.is_set():
                talk.unsay(asked)
                connection("Connecting")
                TABS.show_login()  # if this happened in the middle of a session
                tell("front")


class Tab:
    """One of Lucy's DeepSeek tabs."""

    def __init__(self, page, chat):
        self.page, self.chat = page, chat
        self.user = None            # the Talk that works in it now, or Tabs while it does something there itself
        self.last = None            # the Talk whose chat it shows
        self.moving = True          # on its way to that chat, so what it shows doesn't count yet
        self.turn = 0               # goes up whenever it goes to another chat
        self.since = time.monotonic()   # when it was last given back
        self.list = []              # the chats in its sidebar
        self.stale = False          # whether another tab changed something this one doesn't show yet

    def leave(self):
        """What it shows doesn't count until it is in another chat."""
        self.moving = True
        self.turn += 1


class Tabs:
    """Lucy's DeepSeek tabs, and the list of chats, which is read from them."""

    def __init__(self):
        self.all = []
        self.coming = 0             # tabs that are opening now
        self.free = Condition()     # held while tabs change hands
        self.opening = Lock()       # one at a time, so that the user is asked to sign in only once
        self.ready = False          # there was a tab with DeepSeek in it
        self.most = MOST_TABS
        self.accepts = set()        # file extensions DeepSeek takes
        self.me = ""                # the name of the DeepSeek account
        self.look = Event()         # set to look at DeepSeek's list of chats right away
        self.chores = Queue()       # (what to do: "rename", "pin", "unpin" or "delete", chat ids, new title)
        self.gone = set()           # ids of chats the user deleted, also while DeepSeek is still at it
        self.names, self.pins = {}, {}  # what the user changed, for a tab that doesn't show it yet
        self.want_more = False      # the user scrolled to the end of the list
        self.rows = []              # the chats DeepSeek listed last

    # ---------------- opening and closing ----------------

    def start(self):
        """Open the first tab. Runs on a thread of its own, which then looks after the tabs."""
        problem, told = "", []
        while not STOP_REQUESTED.is_set():
            connection("Connecting")
            try:
                tab = self.open(WINDOW.talk)
                break
            except ChatError as exc:  # keep trying: without this Lucy would stay at "Connecting" for good
                if str(exc) != problem:
                    problem, talk = str(exc), WINDOW.talk
                    told.append((talk, talk.say(f"{problem} Trying again.", ASK)))
                STOP_REQUESTED.wait(5)
        else:
            return
        for talk, message in told:
            talk.unsay(message)
        with self.free:
            self.all.append(tab)
        self.ready = True
        self.show_login()
        WINDOW.wake_all()
        self.watch()

    def open(self, talk):
        """A new tab with DeepSeek in it. talk is told if the user has to do something."""
        with self.opening:
            page = ChromePage()
            try:
                self.wait_for_scripting(page, talk)
                chat = LucyChat(page, talk)
                if not chat.wait_ready().get("draws", True):
                    self.most = 1  # DeepSeek only draws in view here, and several tabs would keep pushing each other aside
                self.accepts = chat.accepts()
            except BaseException:
                page.close()
                raise
        self.look.set()
        return Tab(page, chat)

    def wait_for_scripting(self, page, talk):
        tried, asked = False, None

        while not STOP_REQUESTED.is_set():
            try:
                page.call("state")
                if tried and not asked:
                    talk.say("Lucy switched on \"Allow JavaScript from Apple Events\" in Chrome's View > Developer menu. While it's on, "
                             "any app you've allowed to control Chrome can run scripts in your tabs.", QUIET)
                break
            except JsDisabled:
                if not tried:
                    tried = True
                    page.reveal()  # the setting belongs to the profile of the window on top
                    if permissions.allow_scripts(page.pid):
                        time.sleep(0.5)
                        continue
                if not asked:
                    asked = talk.say("Lucy needs one Chrome setting. In the menu bar, with Chrome in front, tick:\n"
                                     "  View > Developer > Allow JavaScript from Apple Events\n"
                                     "While it's on, any app you've allowed to control Chrome can run scripts in your tabs.", ASK)
                    connection("Waiting for Chrome", "ask")
                    page.front()
                time.sleep(2)

        if asked:
            talk.unsay(asked)
            self.show_login()
            tell("front")

    def show_login(self):
        if self.ready:
            connection(f"Logged in as {self.me}" if self.me else "Logged in", "ok")

    def drop(self, tab):
        """This tab isn't there any more."""
        with self.free:
            if tab in self.all:
                self.all.remove(tab)
            self.free.notify_all()
        tab.page.close()

    def close_spare(self):
        """Close a tab that nobody has needed for a while, if there is another."""
        with self.free:
            tab = next((t for t in self.all[::-1] if t.user is None and time.monotonic() - t.since > SPARE), None)
            if tab is None or len(self.all) == 1:
                return
            self.all.remove(tab)
        tab.page.close()

    # ---------------- handing them out ----------------

    def take(self, talk):
        """A tab for this chat: the one it had, another that isn't in use, or a new one. None if the user stops the task."""
        told = False
        while not talk.interrupted():
            with self.free:
                idle = [tab for tab in self.all if tab.user is None]
                if idle:
                    tab = talk.tab if talk.tab in idle else min(idle, key=lambda t: t.since)
                    return self.hand_out(tab, talk)
                in_a_moment = any(tab.user is self for tab in self.all)
                if not in_a_moment and len(self.all) + self.coming < self.most:
                    self.coming += 1
                    break
                if not in_a_moment and not told:
                    told = True
                    if talk.work:
                        talk.status("Waiting for a free tab", f"Lucy works in {self.most} chat{'s' * (self.most > 1)} at a time")
                    else:
                        notify("This chat opens as soon as Lucy is done in another one.")
                self.free.wait(0.3)
        else:
            return None

        tab = None
        try:
            talk.status("Opening a DeepSeek tab")
            tab = self.open(talk)
        finally:
            with self.free:
                self.coming -= 1
                if tab:
                    self.all.append(tab)
                    self.hand_out(tab, talk)
                self.free.notify_all()
        return tab

    def hand_out(self, tab, talk):
        if tab.last is not talk:
            tab.leave()
            if tab.last is not None:
                tab.last.tab = None
        tab.user = tab.last = tab.chat.talk = talk
        return tab

    def give_back(self, tab):
        with self.free:
            tab.user, tab.since = None, time.monotonic()
            self.free.notify_all()
        self.look.set()

    def borrow(self, tab):
        """Have a tab for something else than a task, if it isn't in use. Whether that worked."""
        with self.free:
            if tab.user is not None:
                return False
            tab.user = self
            return True

    def clear(self, tab):
        """Load DeepSeek's page again in a tab that was borrowed. It then shows an empty chat and a complete list."""
        tab.leave()
        if tab.last is not None:
            tab.last.tab = tab.last = None
        tab.chat.new_chat()
        tab.stale = False
        self.read(tab)

    # ---------------- the list of chats ----------------

    def watch(self):
        """Keep the list of chats, their titles and the account's name up to date."""
        while not STOP_REQUESTED.is_set():
            self.look.wait(2)
            self.look.clear()
            try:
                self.do_chores()
                if self.want_more and self.main():
                    self.want_more = False
                    self.main().page.call("more")
                for tab in list(self.all):
                    self.read(tab)
                self.freshen()
                self.close_spare()
                WINDOW.show_chats()
            except ChatError as exc:
                print(f"The list of chats: {exc}", file=sys.stderr, flush=True)
            except Exception:  # without this thread the list would stand still
                traceback.print_exc()

    def main(self):
        """The tab whose list counts: the first one that is up to date. None if there are no tabs."""
        tabs = list(self.all)
        return next((tab for tab in tabs if tab.list and not tab.stale), tabs[0] if tabs else None)

    def read(self, tab):
        """Take over what DeepSeek's page shows in a tab."""
        turn, talk, moving = tab.turn, tab.last, tab.moving
        try:
            found = tab.chat.chats()
        except TabGone:
            if tab.user is None:  # otherwise the chat that works there notices, and gets another
                self.drop(tab)
            return
        if not found:
            return
        with LOCK:
            if found["me"] and found["me"] != self.me:
                self.me = found["me"]
                self.show_login()
            if found["list"]:
                tab.list = [self.changed(c) for c in found["list"]] if tab.stale else found["list"]
            if talk is None or moving or tab.turn != turn:
                return
            if found["id"] and not talk.id:
                talk.id = found["id"]
                self.stale(tab)
            if found["id"] == talk.id:
                talk.title = next((c["title"] for c in tab.list if c["id"] == talk.id and c["title"]), talk.title)

    def changed(self, chat):
        """A chat in the list of a tab that isn't up to date, with what the user changed in another."""
        pinned = self.pins.get(chat["id"], chat["pinned"])
        return {**chat, "title": self.names.get(chat["id"], chat["title"]), "pinned": pinned,
                "group": "Today" if chat["pinned"] and not pinned else chat["group"]}

    def stale(self, but):
        """Something changed in one tab, which the others don't show."""
        for tab in self.all:
            tab.stale = tab.stale or tab is not but

    def freshen(self):
        """Load the page again in the first tab when its list is out of date and nobody is using it."""
        tab = next((t for t in self.all if t.user is None and t is self.main() and t.stale), None)
        if tab and self.borrow(tab):
            try:
                self.clear(tab)
            finally:
                self.give_back(tab)

    def listing(self):
        """DeepSeek's chats, with what the user has changed since."""
        tab = self.main()
        if tab and tab.list:
            self.rows = tab.list
        return [c for c in self.rows if c["id"] not in self.gone]

    def do_chores(self):
        """Rename, pin and delete chats on DeepSeek, as the user asked."""
        for _ in range(self.chores.qsize()):
            action, chats, title, again = self.chores.get()
            tab = None
            try:
                tab = self.tab_with(chats)
                mine = self.borrow(tab)
                try:
                    if action == "delete":
                        self.leave(chats)
                    if action == "rename":
                        tab.chat.rename(chats[0], title)
                    else:
                        tab.chat.manage(chats, action)
                finally:
                    if mine:
                        self.give_back(tab)
            except TabGone:
                if tab and tab.user is None:
                    self.drop(tab)
                if again:
                    self.chores.put((action, chats, title, False))
                    self.look.set()
                    continue
                problem = "The DeepSeek tab was closed."
            except ChatError as exc:
                problem = str(exc)
            else:
                self.stale(tab)
                if action == "delete":
                    WINDOW.forget_talks(chats)
                continue
            self.gone.difference_update(chats)
            for chat in chats:
                self.names.pop(chat, None)
                self.pins.pop(chat, None)
            notify(problem, tone=ASK)

    def tab_with(self, chats):
        """A tab that has all these chats in its list, better one that isn't in use."""
        tabs = sorted(self.all, key=lambda t: (t.user is not None, t.stale))
        for tab in tabs:
            if set(chats) <= {c["id"] for c in tab.list}:
                return tab
        for tab in tabs:
            if self.borrow(tab):
                try:
                    self.clear(tab)
                finally:
                    self.give_back(tab)
                return tab
        if len(tabs) + self.coming < self.most:
            tab = self.open(WINDOW.talk)
            with self.free:
                self.all.append(tab)
            self.read(tab)
            return tab
        return tabs[0]

    def leave(self, chats):
        """Go to an empty chat in the tabs that show one of these, before they are deleted."""
        for tab in list(self.all):
            if tab.last is None or tab.last.id not in chats:
                continue
            mine = self.borrow(tab)
            try:
                if tab.user is self:
                    self.clear(tab)
            except TabGone:
                pass  # so it doesn't show that chat either
            finally:
                if mine:
                    self.give_back(tab)


# ============================================================
# ONE CHAT
# ============================================================

class Talk(BaseTalk):
    """One DeepSeek chat, and the work Lucy does in it."""

    expected = ChatError
    split = staticmethod(split_answer)

    def __init__(self, chat="", title=""):
        super().__init__()
        self.id, self.title = chat, title   # DeepSeek gives both after the first message
        self.unread = bool(chat)            # its history has to be read from DeepSeek's page first
        self.tab = None                     # the Tab that shows it
        self.shown = []                     # its history on screen, to repeat it if the page has to load again
        self.instead = []                   # each Asked that the next message replaces on DeepSeek, oldest first

    @property
    def chat(self):
        return self.tab.chat

    def tell(self, what, **about):
        self.shown.append((what, about))
        super().tell(what, **about)

    def unsay(self, id):
        with LOCK:
            self.shown = [row for row in self.shown if isinstance(row, Work) or row[0] != "say" or row[1]["id"] != id]
            super().unsay(id)

    def heard(self):
        return [asked.sent for asked in self.asked]

    @property
    def results_file(self):
        return results_of(self.id) if self.id else None

    def repeat(self):
        if self.unread:
            super().tell("past", tasks=[])  # empty until its history is there
        for row in self.shown:
            if isinstance(row, Work):
                row.repeat()
            else:
                super().tell(row[0], **row[1])

    def start_work(self):
        work = super().start_work()
        self.shown.append(work)
        return work

    def sees(self, path):
        return bool(to_upload(path, self.folder, TABS.accepts))

    # ---------------- its tab ----------------

    def take_tab(self):
        """Have a tab to work in. False if the user stopped the task before there was one."""
        if self.tab is None or self.tab.user is not self:
            tab = TABS.take(self)
            if tab is None:
                return False
            self.tab = tab
            tabs = open_tabs(self.tabs_file)
            with open(self.tabs_file, "w", encoding="utf-8") as f:
                json.dump({"pid": tab.page.pid, "home": tab.page.tab, "tabs": tabs}, f)
        return True

    def go(self):
        """Show this chat in its tab."""
        self.chat.go_to(self.id, bool(self.instead) or any(self.heard()))
        self.tab.moving = False

    def fresh_chat(self):
        """Go on in a new DeepSeek chat, in the same tab."""
        self.tab.leave()
        self.chat.new_chat()
        self.lose_chat()
        self.tab.moving = False

    def lose_chat(self):
        """The next message begins a new DeepSeek chat, and nothing from before is in that."""
        self.id, self.instead = "", []
        for asked in self.asked:
            asked.sent = ""

    def reconnect(self):
        """Get another tab after this one was closed, and go back to the same chat. Returns whether that worked."""
        for _ in range(3):
            tab, self.tab = self.tab, None
            if tab:
                TABS.drop(tab)
            if not self.take_tab():
                return False
            if not self.id:
                break
            try:
                self.go()
                return True
            except TabGone:
                continue
            except ChatError:
                break
        self.lose_chat()
        return False

    def learn(self):
        """Take over the id of a chat that has just begun, before the tab goes to another one."""
        end = time.monotonic() + 3
        while not self.id and time.monotonic() < end and not STOP_REQUESTED.is_set():
            TABS.read(self.tab)
            if not self.id:
                time.sleep(0.1)

    def after_task(self):
        if self.tab is not None and self.tab.user is self:
            TABS.give_back(self.tab)

    def arrived(self, text):
        """Whether text is in the chat already, although sending it seemed to go wrong."""
        try:
            return self.tab is not None and self.chat.arrived(text)
        except ChatError:
            return False

    # ---------------- messages ----------------

    def take_back(self, gone):
        """DeepSeek changes its chat when the next message is sent. Until then this only remembers what that replaces."""
        self.instead = [asked for asked in [*gone, *self.instead] if asked.sent]
        for i, row in enumerate(self.shown):
            what, about = row if isinstance(row, tuple) else ("", {})
            if what == "message" and about["id"] == gone[0].id:
                del self.shown[i:]
                break
            n = next((n for n, task in enumerate(about.get("tasks", [])) if task["id"] == gone[0].id), None)
            if n is not None:
                self.shown[i:] = [(what, {**about, "tasks": about["tasks"][:n]})]
                break

    def is_first(self):
        """Whether nothing comes before the next message in its DeepSeek chat."""
        return not self.id or bool(self.instead) and self.instead[0].alone

    def arrive(self, text, alone):
        """DeepSeek has this message now. The first one for a task has the task in it."""
        asked = self.asked[-1]
        if not asked.sent:
            asked.sent, asked.alone = text, alone
        self.instead = []

    def full_prompt(self):
        """What a chat needs as its first message. One that is only missing the rules has the rest already."""
        return super().full_prompt(lost=self.is_first())

    def exchange(self, text, files=()):
        """Send text with files and return the reply's blocks, or None if it was interrupted."""
        thought, line, told = "", None, set()
        attempt = waits = 0
        renew = False   # go on in a new chat

        def show(reply, final, settle):
            nonlocal thought, line
            now = plain(reply["think"])
            if now and now != thought:
                line = line or Thought(self.work)
                thought = now
                line.update(thought)
            if reply["answer"]:
                self.status("Writing code" if any(b["t"] == "code" for b in reply["answer"]) else "Writing a reply")

        def waiting(hint):
            if hint:
                self.say(hint, ASK)
            elif self.chat.sent:
                self.status("Thinking")

        for f in files:
            if unreadable(f):
                self.say(f"DeepSeek won't get {os.path.basename(f)}: {unreadable(f)}", ASK)

        # Twice in this chat, and only then in a new one: a chat can be too long to go on.
        while attempt < 3:
            thought, line, first, sent = "", None, not self.begun, False
            alone = self.is_first()

            try:
                if not self.take_tab():
                    if self.begun:
                        self.unseen = text
                    return None
                self.chat.sent = False
                if renew:
                    renew = False
                    self.fresh_chat()
                    alone = True
                    text, files = self.full_prompt(), [*self.files, *self.shots]
                if self.instead and still_there(self.instead[0].files) != list(files):
                    raise CantEdit("DeepSeek keeps the files of a message that is changed, and this one has others.")
                chosen, cut = uploads(files, self.folder, TABS.accepts, self.room) if not self.instead else ([], [])
                if not told.issuperset(cut):
                    told.update(cut)
                    self.say(f"{listed(cut)} {'is' if len(cut) == 1 else 'are'} too long for DeepSeek to read whole. It gets the start "
                             "and end, and Lucy's scripts can use the rest.", QUIET)
                self.status(f"Uploading {len(chosen)} file{'s' * (len(chosen) > 1)}" if chosen else "Thinking")
                self.go()
                self.chat.want = [self.window.think, True]  # DeepThink, and Smart Search, which is always on
                self.chat.apply_switches()
                reply = self.chat.follow(text, show, waiting, self.interrupted, chosen, [asked.sent for asked in self.instead])
                self.replying = self.chat.sent
                if reply is None or self.interrupted():
                    if self.begun and not self.chat.sent:
                        self.unseen = text
                    return None
                if reply["answer"]:
                    return reply["answer"]
                problem = f"DeepSeek didn't answer: {reply['raw'][:200] or 'empty reply'}"
            except TabGone:
                if STOP_REQUESTED.is_set():
                    return None
                attempt += 1
                unseen = "" if self.chat.sent else text
                problem = "The DeepSeek tab keeps closing."
                self.say("The DeepSeek tab was closed. Opening a new one and carrying on.", ASK)
                if not self.reconnect():
                    if self.interrupted():
                        if self.begun:
                            self.unseen = unseen
                        return None
                    text, files = self.full_prompt(), [*self.files, *self.shots]
                elif self.arrived(text):
                    self.arrive(text, alone)
                    text, files = RESEND_PROMPT, []
                continue
            except CantEdit as exc:
                self.say(f"{exc} Going on in a new chat, which knows what came before it.", ASK)
                renew = True
                continue
            except ChatError as exc:
                problem = str(exc)
            finally:
                if self.tab and self.chat.sent:
                    sent = True
                    self.arrive(text, alone)
                    try:
                        self.learn()
                    except ChatError:
                        pass  # the next message will tell
                TABS.look.set()

            if self.interrupted():
                return None
            if BUSY.search(problem) and waits < len(WAITS):
                if waits == 1:
                    self.say(f"{problem} Lucy keeps trying.", ASK)
                self.status("Waiting for DeepSeek", problem)
                self.cancel.wait(WAITS[waits])
                waits += 1
            elif attempt == 0 and not CHAT_FULL.search(problem):
                attempt += 1
                self.say(f"{problem} Trying again.", ASK)
                self.cancel.wait(2)
            else:
                attempt += 1
                if attempt < 3:
                    self.say(f"{problem} Carrying on in a new chat, in the same tab.", ASK)
                    if first and TOO_LONG.search(problem):  # it was this message, not the chat before it
                        self.room //= 4
                    renew = True
                continue
            if sent or self.arrived(text):  # never put the same message in a chat twice
                self.arrive(text, alone)
                text, files = RESEND_PROMPT, []

        raise ChatError(f"{problem} Gave up after three tries.")

    # ---------------- its history ----------------

    def can_work(self):
        return self.window.ready() and (self.unread or bool(self.queue))

    def run(self):
        try:
            if self.unread and not self.read_history():
                with LOCK:
                    self.queue, self.running = [], False
                    self.window.changed(self)
                return
            super().run()
        finally:
            BRIDGE.stop()

    def read_history(self):
        """Read what is in the chat from DeepSeek's page. Returns whether that worked."""
        self.start_clock()
        for last in (False, True):
            try:
                self.cancel.clear()
                if not self.take_tab():
                    return False
                self.chat.open_chat(self.id)
                messages, whole = self.chat.history()
                self.tab.moving = False
                break
            except ChatError as exc:
                if isinstance(exc, TabGone) and not last:
                    tab, self.tab = self.tab, None
                    if tab:
                        TABS.drop(tab)
                    continue
                self.failed(exc)
                return False
            finally:
                self.after_task()
        past = read_back(messages, split_answer, plain, kept.results(self.results_file))
        with LOCK:
            for task, asked in self.remember(past):
                asked.sent, asked.alone = messages[task.at]["text"], whole and task.at == 0
            self.shown = []
            self.tell("past", tasks=past_tasks(past), whole=whole)
            self.unread = False
            self.window.show_chats()
        return True


def results_of(chat):
    return os.path.join(kept.RESULTS, os.path.basename(chat) + ".json")


# What DeepSeek says when a chat can't go on.
TOO_LONG = re.compile(r"(content|message|input).{0,40}too long", re.I)
CHAT_FULL = re.compile(rf"(length|context|conversation|chat).{{0,40}}(limit|too long|maximum|full)|start a new chat|{TOO_LONG.pattern}",
                       re.I | re.S)


# ============================================================
# WHAT IS ON SCREEN
# ============================================================

class Window(BaseWindow):
    """What the app shows, and what the user does there."""

    Talk = Talk
    version, most = "browser", MAX_FILES
    too_many = f"DeepSeek takes at most {MAX_FILES} files in one message."

    def ready(self):
        return TABS.ready

    def start_work(self, started=Event()):
        """Connect to DeepSeek, once."""
        if started.is_set():
            return
        started.set()

        def run():
            try:
                TABS.start()
            except Exception as exc:
                traceback.print_exc()
                if not STOP_REQUESTED.is_set():
                    self.talk.say(f"{exc}\nLucy can't continue. Quit and open her again.", BAD)
                    connection("Disconnected", "bad")

        Thread(target=run, daemon=True, name="LucyTabs").start()

    # ---------------- chats ----------------

    def name(self, talk):
        """What the app calls a chat: DeepSeek's id for it, or a number of Lucy's own until there is one."""
        return "" if talk not in self.talks.values() else talk.id or f"new-{talk.key}"

    def find(self, name):
        """The open chat with this name. The app may still use the one it had before DeepSeek gave it an id."""
        return next((talk for talk in self.talks.values() if name and name in (talk.id, f"new-{talk.key}")), None)

    def names(self, chats):
        """What these chats are called now."""
        return [self.name(self.find(chat)) or chat for chat in chats]

    def listing(self):
        """DeepSeek's list, and at its top the chats that aren't in it yet."""
        rows, open_talks = TABS.listing(), {self.name(talk): talk for talk in self.talks.values()}
        for row in rows:
            talk = open_talks.pop(row["id"], None)
            if talk and talk.tab is None:
                talk.title = row["title"] or talk.title
        new = [{"id": name, "title": talk.title, "pinned": TABS.pins.get(name, False), "group": "Today"}
               for name, talk in reversed(open_talks.items()) if name not in TABS.gone]
        rows = [*rows, *new]
        rows = [*[c for c in rows if c["pinned"]], *new_first(rows, new)]
        chats = [{"id": c["id"], "title": getattr(self.find(c["id"]), "title", "") or c["title"] or "Untitled chat", "pinned": c["pinned"],
                  "state": self.state(self.find(c["id"])), "group": "Pinned" if c["pinned"] else c["group"]} for c in rows]
        title = self.talk.title or "New chat"
        return {"open": self.name(self.talk), "title": f"Opening {title}" if self.talk.unread and self.talk.running else title, "list": chats}

    def repeat(self, talk):
        talk.repeat()

    def fits(self, path):
        return bool(readable(path, TABS.accepts)) if TABS.accepts else True

    def keep(self, talk, text):
        if talk not in self.talks.values():
            self.talks[talk.key] = talk
            talk.title = shorten(text, 40)  # until DeepSeek has a title for it

    @locked
    def forget_talks(self, chats):
        """Drop the history of deleted chats, and what was kept about them."""
        for chat in chats:
            kept.write(results_of(chat), "")
        for talk in [talk for talk in self.talks.values() if talk.id in chats]:
            del self.talks[talk.key]
            tell("forget", key=talk.key)

    # ---------------- the user does something ----------------

    def do_open(self, chat):
        talk = self.find(chat)
        if talk is None:
            title = next((c["title"] for c in TABS.listing() if c["id"] == chat), None)
            if title is None:
                return
            if not self.ready():
                notify("Lucy is still connecting to DeepSeek.")
                return
            talk = Talk(chat, title)
            self.talks[talk.key] = talk
            tell("talk", key=talk.key)
            talk.repeat()
        if talk is not self.talk:
            self.show_talk(talk)
        talk.wake()  # reads its history, if that hasn't been done
        self.show_chats()

    def do_more(self):
        TABS.want_more = True
        TABS.look.set()

    def do_chore(self, action, chats, title=""):
        """Have something done on DeepSeek. False if it doesn't know one of the chats yet."""
        if any(talk.id == "" and self.name(talk) in chats for talk in self.talks.values()):
            notify("DeepSeek is still setting this chat up. Try again in a moment.")
            return False
        for i in range(0, len(chats), MOST_PICKED):
            TABS.chores.put((action, chats[i:i + MOST_PICKED], title, True))
        TABS.look.set()
        return True

    def do_rename(self, title, chat=""):
        (chat,), title = self.names([chat or self.name(self.talk)]), " ".join(title.split())
        if chat and title and self.do_chore("rename", [chat], title):
            TABS.names[chat] = title
            talk = self.find(chat)
            if talk:
                talk.title = title
            for tab in TABS.all:
                tab.list = [{**c, "title": title} if c["id"] == chat else c for c in tab.list]
        self.show_chats()

    def do_pin(self, chats, pin):
        chats = self.names(chats)
        if self.do_chore("pin" if pin else "unpin", chats):
            TABS.pins.update(dict.fromkeys(chats, pin))

    def do_delete(self, chats):
        """Delete chats from DeepSeek. The app has asked the user already."""
        chats = self.names(chats)
        talks = list(filter(None, map(self.find, chats)))
        if self.are_busy(talks):
            return
        if self.talk in talks:
            self.show_talk(Talk())
        for talk in talks:
            if not talk.id:  # its first message never got to DeepSeek
                del self.talks[talk.key]
                tell("forget", key=talk.key)
                chats = [chat for chat in chats if chat != f"new-{talk.key}"]
        if chats:
            TABS.gone.update(chats)
            self.do_chore("delete", chats)
        self.show_chats()


def new_first(rows, new):
    """The chats that aren't pinned, starting with the new ones."""
    return [*[c for c in new if not c["pinned"]], *[c for c in rows if not c["pinned"] and c not in new]]


TABS = Tabs()
BaseTalk.window = WINDOW = Window()


def shut_down():
    """Stop any running script, take the labels off Lucy's tabs and close the DeepSeek ones."""
    stop_talks(list(WINDOW.talks.values()))
    ChromePage.close_all([tab.page for tab in TABS.all])
    shutil.rmtree(FOLDER, ignore_errors=True)  # screenshots and pasted pictures
