"""Lucy's chats, and the DeepSeek account that pays for them. DeepSeek is reached through its API, see deepseek.py.

A Talk is one chat. What it does with a reply is in helpers/talk.py; here is how it asks DeepSeek, and what it keeps.
"""
import ast
import json
import os
import re
import shutil
import time
import warnings
from threading import Event, Thread

import deepseek
from deepseek import ApiError
from helpers import kept
from helpers.app import *
from helpers.chats import Chat, all_chats, for_api, group
from helpers.Constants import *
from helpers.files import unreadable
from helpers.history import read_back, same_code
from helpers.reading import MOST, can_read, gather
from helpers.talk import BaseTalk, BaseWindow, still_there, stop_talks
from helpers.usage import NONE, Usage, tokens_of

# ============================================================
# WHAT DEEPSEEK WRITES
# ============================================================

FENCE = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*([\w+#.-]*)[^`]*")
PYTHON = ("python", "py", "python3")


def is_python(code):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(code)
        return True
    except (SyntaxError, ValueError):
        return False


def split_blocks(text):
    """The code blocks of a reply as [(language, code)], and the text around them. A block that was cut off is left out."""
    lines, code, prose, i = text.split("\n"), [], [], 0
    while i < len(lines):
        opened = FENCE.fullmatch(lines[i])
        if not opened:
            prose.append(lines[i])
            i += 1
            continue
        closing = re.compile(rf" {{0,3}}{re.escape(opened[1])}+[ \t]*")
        ends = [n for n in range(i + 1, len(lines)) if closing.fullmatch(lines[n])]
        if not ends:
            break
        end, language = ends[0], opened[2].lower()
        if language in PYTHON:  # a script can have such a line in it, when it writes Markdown
            end = next((n for n in ends if is_python("\n".join(lines[i + 1:n]))), end)
        code.append((language, "\n".join(lines[i + 1:end])))
        prose.append("")
        i = end + 1
    return code, "\n".join(prose)


def plain(text):
    """Text without the marks that Markdown puts around it."""
    text = re.sub(r"^(\s*)[*+-] +(?=\S)", "\\1\u2022 ", text, flags=re.M)
    text = re.sub(r"^ {0,3}#{1,6} +", "", text, flags=re.M)
    text = re.sub(r"^ {0,3}([-*_])( *\1){2,} *$", "", text, flags=re.M)
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", text)
    text = re.sub(r"(?<!`)`([^`\n]+)`(?!`)", r"\1", text)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", lambda m: m[2] if m[1] == m[2] else f"{m[1]} ({m[2]})", text)
    return visible(re.sub(r"\n{3,}", "\n\n", text)).strip()


def split_answer(text):
    """The scripts in a reply, and its text."""
    code, prose = split_blocks(text)
    code, prose = [(language, x) for language, x in code if x.strip()], plain(prose)

    scripts = [x for language, x in code if language in PYTHON]
    if not scripts:
        others = [x for language, x in code if language in ("", "code", "text", "plaintext")]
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
# THE ACCOUNT
# ============================================================

class Account:
    """The DeepSeek account that pays for the replies: its key, and what is left on it."""

    LABELS = {"wait": "Connecting", "none": "API key needed", "empty": "Out of credit", "offline": "Can't reach DeepSeek"}

    def __init__(self):
        self.key = ""
        self.state = "wait"         # at the start. Then "none", "ok", "empty" or "offline"
        self.left, self.whole, self.part = "", "", 0.0  # the credit now and at the last top-up, in words, and the part that is left
        self.looked = 0
        self.usage = Usage()

    def about(self):
        """All of it, for the window."""
        return {"state": self.state, "label": self.LABELS.get(self.state, ""), "left": self.left, "whole": self.whole, "part": self.part,
                "ends": self.key[-4:], "today": self.usage.today(), "total": self.usage.total, "since": self.usage.since}

    def take(self, key):
        """See what is left with this key, and go on with it."""
        amount, sign, left, enough = deepseek.balance(key)
        self.looked = time.monotonic()
        with LOCK:
            new, self.key, self.left, self.part = key != self.key, key, left, self.usage.part_left(amount)
            self.whole = f"{sign}{self.usage.full:.2f}"
            self.state = "ok" if enough else "empty"
            WINDOW.show_account()
            if new:
                WINDOW.wake_all()

    def begin(self, key):
        """Lucy has opened. The key from last time is used without internet too, but not if DeepSeek refuses it."""
        try:
            self.take(key)
        except ApiError as exc:
            if exc.kind == "key":
                self.turned_down(self.key)
                return
            self.key, self.state = key, "offline"
            WINDOW.show_account()
            WINDOW.wake_all()

    def change(self, key):
        """The user typed a key. The one from before stays if it doesn't work."""
        try:
            self.take(deepseek.clean(key))
        except ApiError as exc:
            tell("key", ok=False, text=f"{exc} Make sure you copied all of it." if exc.kind == "key" else str(exc))
            return
        tell("key", ok=True)
        try:
            kept.write(kept.KEY, self.key)
        except OSError as exc:
            notify(f"The key works, but it couldn't be saved, so Lucy will ask for it again next time: {exc.strerror}", tone=ASK)

    def refresh(self, seconds=5):
        """See what is left now, unless that was done in the last few seconds."""
        if not self.key or time.monotonic() - self.looked < seconds:
            return
        self.looked = time.monotonic()

        def look(key):
            try:
                self.take(key)
            except ApiError as exc:
                if exc.kind == "key":
                    self.turned_down(key)
                elif self.state != "offline" and key == self.key:
                    self.state = "offline"
                    WINDOW.show_account()

        Thread(target=look, args=(self.key,), daemon=True).start()

    def lost(self):
        """There is no internet."""
        with LOCK:
            if self.state != "offline" and self.key:
                self.state = "offline"
                WINDOW.show_account()

    def watch(self):
        """Look again from time to time, soon if the user may be adding credit or the internet was gone."""
        while not STOP_REQUESTED.wait(5):
            self.refresh(600 if self.state == "ok" else 15)

    def turned_down(self, key):
        """DeepSeek doesn't take this key any more."""
        with LOCK:
            if key != self.key:
                return  # the user has entered another one meanwhile
            self.key, self.state = "", "none"
            WINDOW.show_account()
            WINDOW.show_queue()
        WINDOW.ask_key("DeepSeek doesn't accept your saved API key any more. Enter a new one.")

    def count(self, used):
        """Add the tokens of a reply."""
        self.usage.add(used)
        with LOCK:
            WINDOW.show_account()


# ============================================================
# ONE CHAT
# ============================================================

# Seconds between tries when DeepSeek is busy: about ten minutes in all.
WAITS = [1, 3, 6, 15, 30, 60, 60, 120, 120, 180]
# Seconds between looks whether the internet is back. There is no limit to that.
LOOKS = 3


class Talk(BaseTalk):
    """One chat, and the work Lucy does in it."""

    expected = ApiError
    split = staticmethod(split_answer)

    def __init__(self, chat=None):
        super().__init__()
        self.chat = chat                    # where it is kept on this Mac, once there is something in it
        self.messages = chat.messages() if chat else []
        self.take_stock()
        for past, asked in self.remember(self.past()):
            asked.at = past.at
        self.kept = None                    # (texts, pictures) from the files of a message that is being replaced
        self.fill = False                   # see for_api()
        self.known = None                   # what is in the chat's open.json
        if chat:
            self.take_up(chat.left_open())

    def sees(self, path):
        return can_read(path)

    # ---------------- what is kept ----------------

    @property
    def title(self):
        return self.chat.about["title"] if self.chat else ""

    def take_stock(self):
        """Work out what DeepSeek gets with the next message: everything from here on. It moves up when the chat becomes too long."""
        self.since = max((i for i, m in enumerate(self.messages) if m.get("again")), default=0)

    def heard(self):
        return [m.get("text", "") for m in self.messages[self.since:]]

    @property
    def results_file(self):
        return self.chat and os.path.join(self.chat.folder, "results.json")

    def past(self):
        """The tasks in this chat, as read_back() gives them."""
        shown = [i for i, m in enumerate(self.messages) if not m.get("again")]
        messages = [{"who": m["role"], "text": m.get("text", ""), "files": [], "think": m.get("thought", ""), "answer": m.get("content", "")}
                    for m in map(self.messages.__getitem__, shown)]
        ended = kept.results(self.results_file) if self.chat else lambda code: None
        tasks, ids = read_back(messages, split_answer, plain, ended), {asked.at: asked.id for asked in self.asked}
        for task in tasks:
            task.at = None if task.at is None else shown[task.at]
            task.id = ids.get(task.at, 0)
        if self.left and tasks:
            command = tasks[-1].last_command()
            if command:
                command[2:] = self.left["output"], "interrupted" if self.left["ran"] else "not run"
            tasks[-1].result = tasks[-1].untold = ""
        return tasks

    # ---------------- when Lucy is closed in the middle of something ----------------

    def lasting(self, path):
        """The path of a file that is still there after Lucy was closed. What was pasted is only in a temporary folder."""
        if not path.startswith(FOLDER + os.sep) or not os.path.isfile(path):
            return path
        copy = os.path.join(self.chat.folder, "waiting-" + os.path.relpath(path, FOLDER).replace(os.sep, "-"))
        if not os.path.exists(copy):
            shutil.copyfile(path, copy)
        return copy

    def keep_state(self):
        if self.chat is None or STOP_REQUESTED.is_set():
            return
        with LOCK:
            state, task = {}, self.left or next((w.left for w in self.queue if w.left), None)
            if self.work is not None:
                task = {"text": self.task, "files": self.files, "at": self.asked[-1].at, "ran": self.ran, "output": self.so_far}
            try:
                if task:
                    state["task"] = {**task, "files": [self.lasting(f) for f in task["files"]]}
                waiting = [{"text": w.text, "files": [self.lasting(f) for f in w.files]} for w in self.queue if not w.left]
                if waiting:
                    state["queue"] = waiting
                if self.stopped:
                    state["stopped"] = self.unseen
                state = json.dumps(state) if state else ""
                if state != self.known:
                    self.chat.keep_open(state)
                    self.known = state
            except OSError:
                pass  # it only matters if Lucy is closed now

    def take_up(self, state):
        """See what was left to do here when Lucy was closed."""
        try:
            self.queue = [Waiting(str(w["text"]), still_there(w["files"])) for w in state.get("queue") or []]
            task = state.get("task")
            if "stopped" in state:
                self.stopped, self.unseen = True, str(state["stopped"])
            if task:
                task = {"text": str(task["text"]), "files": list(task["files"]), "at": task["at"], "ran": bool(task["ran"]), "output": str(task["output"])}
                if task["at"] is None or task["at"] >= len(self.messages):  # DeepSeek never got it
                    self.queue.insert(0, Waiting(task["text"], still_there(task["files"])))
                elif self.asked and self.asked[-1].at == task["at"] and not self.is_over():
                    self.left, self.unseen = task, ""
        except (KeyError, TypeError, AttributeError):
            pass  # the file is damaged
        self.paused = bool(self.left or self.queue)

    def last_answer(self):
        last = self.messages[-1] if self.messages else {}
        return last.get("content") or None if last.get("role") == "assistant" else None

    def is_over(self):
        """Whether the last task had just ended when Lucy was closed."""
        answer, past = self.last_answer(), self.past()[-1]
        if not answer:
            return False
        scripts, prose = split_answer(answer)
        return past.last_command() is None if scripts else MAGIC_STOP_WORD in prose

    def take_back(self, gone):
        at = next((asked.at for asked in gone if asked.at is not None), None)
        if at is None:
            return  # none of them got as far as being kept
        if gone[0].at is not None:
            self.kept = self.messages[at].get("texts") or [], self.messages[at].get("pictures") or []
        del self.messages[at:]
        self.chat.go_back(at)
        self.take_stock()

    def add(self, message):
        self.messages.append(message)
        self.chat.add(message)

    def write(self, text, files=(), **about):
        """Add a message of the user, with what is in its files."""
        if self.kept:  # the user changed the words of a message, which leaves its files as they were
            (texts, pictures), cut, self.kept = self.kept, [], None
        else:
            if files:
                self.status(f"Reading {len(files)} file{'s' * (len(files) > 1)}")
            texts, pictures, cut = gather(files, self.chat.folder, self.room)
        self.add({"role": "user", "text": text, "texts": texts, "pictures": pictures, **about})
        return cut

    def name_it(self, text):
        """Name a new chat after its first task: at once with its first words, and then with DeepSeek's title for it."""
        first = self.chat.about["title"] = shorten(text, 40)

        def ask():
            title, used = deepseek.title(ACCOUNT.key, text)
            if not title and not deepseek.reachable():
                while not deepseek.reachable():
                    if STOP_REQUESTED.wait(LOOKS):
                        return
                title, used = deepseek.title(ACCOUNT.key, text)
            ACCOUNT.count(used)
            with LOCK:
                if title and self.title == first and os.path.isdir(self.chat.folder):  # not renamed or deleted meanwhile
                    self.chat.save(title=visible(title)[:100])
                    WINDOW.show_chats()

        Thread(target=ask, daemon=True).start()

    # ---------------- messages ----------------

    def exchange(self, text, files=()):
        """Send text with files and return DeepSeek's reply, or None if it was interrupted. Without text, DeepSeek replies to
        what is there already."""
        line, shown = None, ""

        def show(thought, answer, searches):
            nonlocal line, shown
            thought = visible(thought).strip()
            if thought and thought != shown:
                line, shown = line or Thought(self.work), thought
                line.update(thought)
            if answer.strip():
                self.status("Writing code" if "```" in answer else "Writing a reply")
            elif searches:
                self.status("Searching the web", visible(searches[-1]))

        for f in files:
            if unreadable(f):
                self.say(f"DeepSeek won't get {os.path.basename(f)}: {unreadable(f)}", ASK)

        asked = self.asked[-1]
        if asked.at is None:
            asked.at = len(self.messages)
            self.keep_state()
        cut = [] if text is None else self.write(text, files)
        self.ran, self.so_far = False, ""
        self.keep_state()
        if cut:
            self.say(f"{listed(cut)} {'is' if len(cut) == 1 else 'are'} too long for DeepSeek to read whole. It gets the start "
                     "and end, and Lucy's scripts can use the rest.", QUIET)
        tries = shorter = 0

        while not self.interrupted():
            self.status("Thinking")
            line, shown, key = None, "", ACCOUNT.key
            try:
                messages = for_api(self.messages[self.since:], self.chat.folder, self.fill)
                reply, used = deepseek.ask(key, messages, WINDOW.think, show, self.interrupted)
            except ApiError as exc:
                if self.interrupted():
                    break
                if exc.kind == "long" and shorter < 3:
                    shorter += 1
                    self.say(f"{exc} Lucy carries on with a summary of it.", ASK)
                    if len(self.messages) - self.since == 1:  # it was this message, not the chat before it
                        self.room //= 4
                    self.since = len(self.messages)
                    self.write(self.full_prompt(lost=True), [*self.files, *self.shots], again=True)
                elif exc.kind == "offline" and self.wait_for_internet():
                    pass
                elif exc.kind in ("wait", "offline") and tries < len(WAITS):
                    if tries == 1:
                        self.say(f"{exc} Lucy keeps trying.", ASK)
                    self.status("Waiting for DeepSeek", str(exc))
                    self.cancel.wait(WAITS[tries])
                    tries += 1
                elif exc.kind == "key" and ACCOUNT.key not in ("", key):
                    pass  # the user has entered another one meanwhile
                elif "reasoning_content" in str(exc) and not self.fill:
                    self.fill = True
                else:
                    if exc.kind == "key":
                        ACCOUNT.turned_down(key)
                    raise
                continue

            if used["written"]:
                self.chat.count(used)
                ACCOUNT.count(used)
                ACCOUNT.refresh(30)
            if reply.get("cut"):
                if reply["content"].strip() and not STOP_REQUESTED.is_set():  # then DeepSeek can write it again
                    self.add(reply)
                self.replying = bool(reply["content"].strip() or shown)
                return None
            self.add(reply)
            if reply["content"].strip():
                return reply["content"]
            raise ApiError("DeepSeek didn't answer.")
        return None

    def wait_for_internet(self):
        """Wait until DeepSeek can be reached again, however long that takes. False if it can be: then something else was wrong."""
        if deepseek.reachable():
            return False
        began = time.monotonic()
        ACCOUNT.lost()
        self.status("Waiting for internet connection")
        self.say("No internet connection. Lucy waits, and carries on by herself once it's back.", ASK)
        back = Event()

        def look():  # on a thread of its own, because it can take a few seconds, and the user may stop the task meanwhile
            while not (self.cancel.wait(LOOKS) or STOP_REQUESTED.is_set()):
                if deepseek.reachable():
                    back.set()
                    return

        Thread(target=look, daemon=True).start()
        while not (back.wait(0.1) or self.cancel.is_set() or STOP_REQUESTED.is_set()):
            pass
        self.deadline += time.monotonic() - began  # this isn't work
        if not self.interrupted():
            self.say("The internet is back. Lucy carries on.", QUIET)
            ACCOUNT.refresh(0)
        return True

    # ---------------- tasks ----------------

    def run_task(self, task, files, left=None):
        self.earlier = len(self.past())
        super().run_task(task, files, left)

    def failed(self, exc):
        super().failed(exc)
        if isinstance(exc, ApiError) and exc.kind == "credit":
            ACCOUNT.looked = 0  # show it at the top right now

    def after_task(self):
        ACCOUNT.refresh()


# ============================================================
# WHAT IS ON SCREEN
# ============================================================

class Window(BaseWindow):
    """What the app shows, and what the user does there. Its talks are kept by the chats' ids."""

    Talk = Talk
    most = MOST
    too_many = f"Lucy takes at most {MOST} files with one message. Attach their folder instead."

    def __init__(self):
        super().__init__()
        self.chats = all_chats()    # every chat on this Mac, by id
        left = [Talk(chat) for chat in sorted(self.chats.values(), key=lambda c: c.about["changed"]) if chat.left_open()]
        self.talks = {talk.chat.id: talk for talk in left if talk.paused}  # Lucy was closed with work left in these
        if self.talks:
            self.talk = [*self.talks.values()][-1]

    def start_work(self):
        """Connect with the key from last time."""
        key = kept.read(kept.KEY)
        if key:
            Thread(target=ACCOUNT.begin, args=(key,), daemon=True).start()
        else:
            ACCOUNT.state = "none"
            self.show_account()
            self.ask_key()
        Thread(target=ACCOUNT.watch, daemon=True).start()

    def ready(self):
        return bool(ACCOUNT.key)

    # ---------------- the account ----------------

    @locked
    def show_account(self):
        """Show what is left on the account, and what was used in all and in the open chat."""
        about = self.talk.chat.about if self.talk.chat else {"used": NONE, "long": 0}
        tell("account", **ACCOUNT.about(), chat=tokens_of(about["used"]), full=about["long"] / deepseek.CONTEXT)

    def ask_key(self, why=""):
        """Ask for the API key."""
        tell("ask_key", text=why)

    def do_key(self, key):
        """The user typed a key."""
        Thread(target=ACCOUNT.change, args=(key,), daemon=True).start()

    def do_look(self):
        """The user looks at the account, so it should be up to date."""
        ACCOUNT.refresh()

    # ---------------- chats ----------------

    def listing(self):
        chats = sorted(self.chats.values(), key=lambda c: (not c.about["pinned"], -c.about["changed"]))
        return {"open": self.talk.chat.id if self.talk.chat else "", "title": self.talk.title or "New chat",
                "list": [{"id": c.id, "title": c.about["title"] or "Untitled chat", "pinned": c.about["pinned"],
                          "state": self.state(self.talks.get(c.id)),
                          "group": "Pinned" if c.about["pinned"] else group(c.about["changed"])} for c in chats]}

    def repeat(self, talk):
        """Fill a chat's history with tasks from before."""
        if talk.chat is None:
            return
        tell("past", talk=talk.key, tasks=past_tasks(talk.past()[:talk.earlier if talk.work else None]))
        if talk.work:  # the page is loading again in the middle of a task
            tell("message", talk=talk.key, id=talk.asked[-1].id, text=visible(talk.task), files=[about_file(f) for f in talk.files])
            talk.work.repeat()
        elif talk.paused:
            self.show_left(talk)

    def keep(self, talk, text):
        if talk.chat is None:
            talk.chat = Chat()
            self.chats[talk.chat.id], self.talks[talk.chat.id] = talk.chat, talk
            talk.name_it(text)

    def show_talk(self, talk):
        super().show_talk(talk)
        self.show_account()

    # ---------------- the user does something ----------------

    def do_send(self, text):
        super().do_send(text)
        if self.talk.queue and ACCOUNT.state == "none":
            self.ask_key()  # the message waits for it

    def do_continue(self):
        super().do_continue()
        if self.talk.queue and ACCOUNT.state == "none":
            self.ask_key()

    def do_open(self, chat):
        if self.talk.chat and chat == self.talk.chat.id or chat not in self.chats:
            return
        talk = self.talks.get(chat)
        if talk is None:
            talk = self.talks[chat] = Talk(self.chats[chat])
            tell("talk", key=talk.key)
            self.repeat(talk)
        self.show_talk(talk)

    def do_rename(self, title, chat=""):
        chat, title = self.chats.get(chat) or self.talk.chat, " ".join(title.split())[:100]
        if chat and title:
            chat.save(title=title)
            self.show_chats()

    def do_pin(self, chats, pin):
        for chat in filter(None, map(self.chats.get, chats)):
            chat.save(pinned=pin)
        self.show_chats()

    def do_delete(self, chats):
        """Delete chats from this Mac. The app has asked the user already."""
        talks = [self.talks[chat] for chat in chats if chat in self.talks]
        if self.are_busy(talks):
            return
        if self.talk in talks:
            self.show_talk(Talk())
        for talk in talks:
            del self.talks[talk.chat.id]
            tell("forget", key=talk.key)
        for chat in filter(None, [self.chats.pop(chat, None) for chat in chats]):
            chat.delete()
        self.show_chats()


ACCOUNT = Account()
BaseTalk.window = WINDOW = Window()


def shut_down():
    """Stop everything that is running, and take the labels off Lucy's tabs."""
    stop_talks(list(WINDOW.talks.values()))
    shutil.rmtree(FOLDER, ignore_errors=True)  # screenshots and pasted pictures
