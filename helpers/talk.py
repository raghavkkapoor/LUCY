"""What a chat and the window around it do, apart from asking DeepSeek and keeping the chats.

A BaseTalk is one chat. It works on its messages one after the other, on a thread of its own, so several chats can work
at once. talks.py builds its Talk, which knows how to ask DeepSeek, and its Window on this.
"""
import json
import os
import tempfile
import time
import traceback
from queue import Queue
from threading import Event, Thread

from helpers import kept, tab_group
from helpers.app import *
from helpers.chrome import ChromeError
from helpers.Constants import *
from helpers.files import ROOM, inside
from helpers.history import knows, step_name, told_later
from helpers.lucy_tab import CHROME_HELP, Page, remove_labels
from helpers.screen import SCREEN_HELP, take_done, take_shots, take_shown


class Asked:
    """A message of the user, and what it takes to put another in its place later."""

    def __init__(self, text, files=(), unseen="", stopped=False):
        self.id = next(IDS)                 # its number on screen
        self.text, self.files = text, list(files)
        self.unseen, self.stopped = unseen, stopped  # how the chat stood before it, see BaseTalk
        self.at = None                      # the number of its message in the chat, once it is there


class BaseTalk:
    """One chat, and the work Lucy does in it."""

    window = None           # the Window it is shown in
    expected = ()           # errors that say what went wrong in words for the user
    split = None            # turns a reply into (scripts, text)

    def __init__(self):
        self.key = next(IDS)                # its number on screen
        self.tasks = []                     # (task, result) of each task so far
        self.asked = []                     # an Asked for each of them, and for the one she works on
        self.unseen = ""                    # what DeepSeek hasn't been told, for the start of the next message
        self.stopped = False                # whether its last task was stopped
        self.replying = False               # whether DeepSeek was at it when the user stopped it
        self.queue = []                     # Waiting messages, next one first
        self.busy = False                   # working on a task
        self.running = False                # whether its thread is there
        self.cancel = Event()               # stop the current task
        self.process = None                 # the script that is running
        self.review = None                  # (step, answer) while a command waits for the user
        self.work = None                    # the current task's status line
        self.news = False                   # something happened that the user hasn't seen
        self.ran, self.so_far = False, ""   # whether the last script was started, and what it has printed
        self.left = None                    # the task that was going on when Lucy was closed: {"text", "files", "at", "ran", "output"}
        self.paused = False                 # Lucy was closed with work left here. It waits until the user wants it to go on
        self.room = ROOM                    # how much text in files DeepSeek gets with a message
        self.folder = tempfile.mkdtemp(dir=FOLDER)
        self.tabs_file, self.shots_file = (os.path.join(self.folder, name) for name in ("tabs.json", "shots.txt"))
        with open(self.tabs_file, "w", encoding="utf-8") as f:
            json.dump({"pid": 0, "tabs": {}}, f)
        self.begin("", [])

    def begin(self, task, files):
        self.task, self.files = task, files
        self.rules = rules(kept.read(kept.ABOUT))
        self.steps, self.code, self.output, self.shots = [], "", "", []
        self.to_show = []                   # what opens in front of the user when it is done, see show() in screen.py
        self.start_clock()

    def start_clock(self):
        self.deadline = time.monotonic() + TASK_HOURS * 3600

    def out_of_time(self):
        return time.monotonic() > self.deadline

    def interrupted(self):
        return self.cancel.is_set() or STOP_REQUESTED.is_set() or self.out_of_time()

    def tell(self, what, **about):
        """Add something to this chat's history on screen."""
        tell(what, talk=self.key, **about)

    def say(self, message, tone=NORMAL):
        """Show a message in this chat."""
        self.tell("say", text=visible(message), tone=tone)

    def status(self, label, detail=""):
        """Show what Lucy is doing right now, in the status line of the current task."""
        if self.work is not None:
            self.work.show(label, detail)

    # ---------------- messages ----------------

    def heard(self):
        """The messages of the user that DeepSeek still has in this chat."""
        raise NotImplementedError

    @property
    def begun(self):
        """Whether DeepSeek has the rules for this task in the chat. It doesn't after the user changed their instructions."""
        return knows(self.heard(), self.rules)

    @property
    def results_file(self):
        """Where it is kept how the tasks in this chat ended, or None if there is no place yet."""
        raise NotImplementedError

    def sees(self, path):
        """Whether DeepSeek gets what is in this file."""
        raise NotImplementedError

    def exchange(self, text, files=()):
        """Send text with files and return DeepSeek's reply, or None if it was interrupted. Without text, DeepSeek replies to
        what is there already."""
        raise NotImplementedError

    def keep_state(self):
        """Keep what is left to do here, in case Lucy is closed in the middle of it."""

    def task_text(self):
        """The task, with where its files are on this Mac so that code can use them too."""
        if not self.files:
            return self.task
        lines = []
        for path in self.files:
            if os.path.isdir(path):
                names = [os.path.relpath(f, path) for f in inside(path)]
                shown = ", ".join(names[:40]) + (", ..." if len(names) > 40 else "")
                lines.append(f"- {path} (folder, {len(names)} files: {shown or 'none'})")
            else:
                lines.append(f"- {path}" + ("" if self.sees(path) else " (on disk only, you can't see it)"))
        return f"{self.task}\n\nAttached:\n" + "\n".join(lines)

    def full_prompt(self, lost=False):
        """A message with the rules. If what was said before is lost, it tells what happened there."""
        unseen, self.unseen = self.unseen, ""
        earlier = [(shorten(task), shorten(result)) for task, result in self.tasks[-10:]] if lost else []
        text = fresh_prompt(self.rules, self.task_text(), earlier, self.steps, self.code, self.output)
        return f"{unseen}\n\n{text}" if unseen and not lost else text

    def last_answer(self):
        """The reply of DeepSeek that nothing was done with yet, or None if it has to reply first."""
        raise NotImplementedError

    def next_message(self, text):
        """text as the next message, after anything DeepSeek hasn't been told."""
        if not self.begun:
            return self.full_prompt()
        unseen, self.unseen = self.unseen, ""
        return f"{unseen}\n\n{text}" if unseen else text

    # ---------------- tasks ----------------

    def remember(self, past):
        """Take over the tasks of a chat that was read back. Returns them with an Asked for each."""
        pairs = [(task, Asked(task.task, task.files, task.unseen, task.stopped)) for task in past if task.task]
        for task, asked in pairs:
            task.id = asked.id
            self.asked.append(asked)
            self.tasks.append((task.task, task.result))
        if past:
            self.unseen = past[-1].untold
        return pairs

    def go_back(self, id):
        """Take back the message with this number and everything after it, so that another can take its place."""
        at = next((i for i, asked in enumerate(self.asked) if asked.id == id), None)
        if at is None:
            return
        gone = self.asked[at:]
        del self.asked[at:], self.tasks[at:]
        self.unseen, self.stopped = gone[0].unseen, gone[0].stopped
        self.take_back(gone)
        tell("cut", talk=self.key, id=id)

    def take_back(self, gone):
        """Have DeepSeek forget these messages too, at the latest with the next one. They are the last in the chat."""
        raise NotImplementedError

    def give_up(self):
        """The user does something else than to go on with what was left when Lucy was closed."""
        left, self.left, self.paused = self.left, None, False
        if left:
            self.tasks[-1] = self.tasks[-1][0], self.stop(*self.last_words(left))[0]
        self.window.show_left(self)

    def last_words(self, left):
        """What DeepSeek should know of the task that was left."""
        if left["ran"]:
            return STOPPED_CODE, left["output"]
        return [STOPPED_REPLY] if self.last_answer() else []

    def run_task(self, task, files, left=None):
        """Work on a task, with its steps behind one status line in the history, then show the result. With left, go on with
        the one that was going on when Lucy was closed."""
        self.begin(task, files)
        self.ran, self.so_far = False, ""
        if left:
            self.tasks.pop()
        else:
            self.asked.append(Asked(task, files, self.unseen, self.stopped))
            self.tell("message", id=self.asked[-1].id, text=visible(task), files=[about_file(f) for f in files])
        self.work = self.start_work()
        self.keep_state()
        result, tone, label = "It failed.", NORMAL, "Failed after"

        try:
            result, tone = self.work_on_task(left)
            label = "Stopped after" if self.stopped else "Worked for" if self.steps else "Thought for"
        except Exception as exc:
            result, tone = f"It failed: {exc}", BAD
            raise
        finally:
            self.tasks.append((task, result))
            count = f" \u00b7 {len(self.steps)} command{'s' * (len(self.steps) > 1)}" if self.steps else ""
            self.work.finish(f"{label} {self.work.took()}{count}")
            if not self.stopped and not STOP_REQUESTED.is_set():
                self.window.tell_elsewhere(self, shorten(result, 200), tone)

        if not self.stopped:
            self.say(result, tone)
            if tone == NORMAL and not result.endswith("?") and not STOP_REQUESTED.is_set():
                self.show_things()

    def show_things(self):
        """Open what the task was about in front of the user. If they are busy in another app, a tab only waits in the Lucy
        group, which is unfolded."""
        for thing in self.to_show:
            if "tab" in thing:
                try:
                    page = Page(*thing["tab"])
                    if user_is_here() or not tab_group.unfold(page.pid, page.tab):
                        page.front()
                except ChromeError:
                    pass  # it was closed
            else:
                tell("show", **thing)

    def start_work(self):
        """The status line of a new task."""
        return Work(self)

    def stop(self, *told):
        """End the task because the user stopped it. told is what DeepSeek should know of that."""
        self.stopped = True
        self.unseen = "\n".join([self.unseen, *told]).strip()
        return "Stopped by me before it was finished.", ASK

    def work_on_task(self, left=None):
        """Returns the message to finish with, and how it looks."""
        text, files = None, []
        if not left:
            text, files = self.next_message((OVERRIDE_PROMPT if self.stopped else "") + self.task_text()), self.files
        self.stopped = False
        nudges = 0

        while True:
            self.replying = False
            again, left = left, None
            answer = again and self.last_answer() or self.exchange(text, files)

            if self.cancel.is_set():
                return self.stop(*[STOPPED_REPLY] * self.replying)

            if STOP_REQUESTED.is_set():
                return "", NORMAL

            if self.out_of_time():
                self.say_out_of_time()
                text, files = self.next_message(NEW_APPROACH_PROMPT), []
                continue

            scripts, prose = self.split(answer)

            if not scripts and MAGIC_STOP_WORD in prose:
                return finished(prose.replace(MAGIC_STOP_WORD, "").strip(" :,-\n") or "Done.")

            if not scripts:
                nudges += 1
                if nudges == 3:
                    return f"Lucy stopped without finishing. DeepSeek said:\n{prose or '(nothing)'}", NORMAL
                text, files = NUDGE_PROMPT, []
                continue

            nudges = 0
            self.code = "\n\n".join(scripts)
            name = visible(step_name(self.code))
            step = Step(self.work, name, visible(self.code))

            asked, answer, started = time.monotonic(), Queue(), bool(again and again["ran"])
            if started:
                self.say("This script had already started when Lucy was closed. Run it again?", ASK)
            self.window.ask_review(self, step, answer, always=started)
            run, note, files = answer.get()
            self.deadline += time.monotonic() - asked  # waiting for the user isn't work
            self.shots = files

            if not run:
                if self.cancel.is_set():
                    step.finish(f"{name} \u00b7 not run")
                    return self.stop(STOPPED_REPLY)
                step.finish(f"{name} \u00b7 denied" + (f": {note[:60]}" if note else ""))
                text = self.output = denied_prompt(note)
                continue

            self.status(name)
            self.steps.append(name)

            def progress(output):
                output = visible(output.strip())
                if output:
                    self.status(name, output.rpartition("\n")[2])
                    self.so_far = trim(output)
                    step.output(self.so_far, live=True)
                    self.keep_state()

            self.ran, self.so_far = True, ""
            self.keep_state()
            self.output, worked = run_python_code(self, scripts, progress)
            self.status(name)
            step.output(visible(self.output))
            stopped = not worked and self.interrupted()

            self.shots = files = take_shots(self.shots_file)
            if files:
                step.add_files(files)
                self.output += "\n\nAttached: " + ", ".join(os.path.basename(f) for f in files)
            for advice in (SCREEN_HELP, CHROME_HELP):
                if advice in self.output:
                    self.say(advice, ASK)

            step.finish(name if worked else f"{name} \u00b7 {'stopped' if stopped else 'failed'}")
            result, shown = take_done(self.shots_file), take_shown(self.shots_file)
            if shown and worked:
                self.to_show = shown

            if result and worked and not files:  # with a picture, DeepSeek looks at it first
                self.unseen = told_later(self.output, result)  # for a follow-up task
                if self.results_file:
                    try:
                        kept.keep_result(self.results_file, self.code, self.output, result)
                    except OSError:
                        pass  # it only matters after Lucy was closed
                return finished(result)

            if self.cancel.is_set():
                return self.stop(STOPPED_AFTER if worked else STOPPED_CODE, self.output)

            if self.out_of_time():
                self.say_out_of_time()
                text = f"{self.output}\n\n{NEW_APPROACH_PROMPT}"
            else:
                text = f"{self.output}\n\n{NEXT_STEP_PROMPT}"

    def say_out_of_time(self):
        self.say(f"{TASK_HOURS} hours without finishing. Trying a new approach.", ASK)
        self.start_clock()

    # ---------------- its thread ----------------

    def can_work(self):
        """Whether there is something to do, and DeepSeek can be reached."""
        return bool(self.queue) and not self.paused and self.window.ready()

    def wake(self):
        """Start working on the messages that wait, if there are any."""
        with LOCK:
            if not self.running and self.can_work() and not STOP_REQUESTED.is_set():
                self.running = True
                Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            with LOCK:
                self.busy = self.can_work() and not STOP_REQUESTED.is_set()
                if not self.busy:
                    self.running = False
                    self.keep_state()
                    self.window.changed(self)
                    return
                task = self.queue.pop(0)
                self.cancel.clear()
                self.window.changed(self)
            try:
                if task.instead:
                    self.go_back(task.instead)
                self.run_task(task.text, task.files, task.left)
            except Exception as exc:
                self.failed(exc)
            finally:
                self.work = None
                try:
                    remove_labels(self.tabs_file)
                except OSError:
                    pass  # no website was used, or Lucy is closing
                self.after_task()

    def failed(self, exc):
        """A task ended with an error."""
        if not isinstance(exc, self.expected):
            traceback.print_exc()
        if not STOP_REQUESTED.is_set():
            self.say(str(exc) if isinstance(exc, self.expected) else f"{type(exc).__name__}: {exc}", BAD)

    def after_task(self):
        """A task is over, whether it worked or not."""


class BaseWindow(Screen):
    """What the app shows, and what the user does there."""

    Talk = BaseTalk         # the kind of chat this version has

    def __init__(self):
        super().__init__()
        self.think = False      # DeepThink
        self.talks = {}         # the chats with something in them that were opened since Lucy started
        self.talk = self.Talk() # the open one
        self.listed = None      # what the app was last told about the chats
        self.working = False    # whether it was told that Lucy is working

    def ready(self):
        """Whether DeepSeek can be asked something."""
        raise NotImplementedError

    # ---------------- chats ----------------

    def listing(self):
        """The list of chats and the title, as the app takes them."""
        raise NotImplementedError

    def repeat(self, talk):
        """Put a chat's history on a page that has just loaded."""
        raise NotImplementedError

    def state(self, talk):
        """What the mark beside a chat says."""
        return "" if talk is None else "left" if talk.paused else "ask" if talk.review else "busy" if talk.busy else "news" if talk.news else ""

    @locked
    def show_talk(self, talk):
        """Put a chat's history on screen."""
        self.talk = talk
        talk.news = False
        tell("talk", key=talk.key)
        self.changed(talk)

    @locked
    def changed(self, talk):
        """Show what a chat is doing now."""
        if talk is self.talk:
            self.show_queue()
        self.show_chats()
        working = any(t.busy for t in self.talks.values())
        if working != self.working:
            self.working = working
            tell("working", now=working)

    @locked
    def show_chats(self):
        now = self.listing()
        if now != self.listed:
            self.listed = now
            tell("chats", **now)

    @locked
    def tell_elsewhere(self, talk, text, tone=NORMAL):
        """Something happened in a chat that isn't on screen."""
        if talk is not self.talk:
            talk.news = True
            notify(visible(text), title=talk.title, tone=tone)

    def show_left(self, talk):
        """Say that Lucy was closed with something left to do in this chat, or take that away again."""
        text = ""
        if talk.paused:
            text = "Lucy was closed before this was finished." if talk.left else "Lucy was closed before she got to this."
        talk.tell("left", text=text)

    # ---------------- messages that wait ----------------

    @locked
    def show_queue(self):
        talk = self.talk
        tell("queue", busy=talk.busy, ready=self.ready(), asking=bool(talk.review),
             list=[{"id": w.id, "text": w.text, "files": len(w.files)} for w in talk.queue])

    def add_task(self, talk, text, files=()):
        self.keep(talk, text)
        if talk.paused:
            talk.give_up()
            talk.queue.insert(0, Waiting(text, files))
        else:
            talk.queue.append(Waiting(text, files))
        talk.keep_state()
        if talk.running or not self.ready():
            self.changed(talk)
        talk.wake()

    def keep(self, talk, text):
        """Put a chat in the list, if this is its first message."""
        raise NotImplementedError

    @locked
    def wake_all(self):
        for talk in self.talks.values():
            talk.wake()
        self.show_queue()

    # ---------------- manual and auto ----------------

    @locked
    def ask_review(self, talk, step, answer, always=False):
        """Put (run, note, files) in answer: at once in auto mode, else when the user has decided. With always, ask in any case."""
        if talk.cancel.is_set() or STOP_REQUESTED.is_set():
            answer.put((False, "", []))
        elif self.auto and not always:
            answer.put((True, "", []))
        else:
            talk.review = step, answer
            talk.work.start_review(step)
            self.tell_elsewhere(talk, "Lucy wants to run a command there. Open the chat to see it.", ASK)
            self.changed(talk)

    def decide(self, talk, run, note="", files=()):
        if talk.review is None:
            return
        step, answer = talk.review
        talk.review = None
        talk.work.end_review(step)
        self.changed(talk)
        answer.put((run, note, list(files)))

    def stop_work(self, talk):
        talk.cancel.set()
        self.decide(talk, False)
        process = talk.process
        if process is not None:
            Thread(target=stop_process, args=(process,), daemon=True).start()

    def fits(self, path):
        """Whether DeepSeek can get what is in this file."""
        return self.talk.sees(path)

    def explain_folder(self, path):
        """Say what DeepSeek gets of a folder, if that isn't everything."""
        files = inside(path)
        fit = sum(map(self.fits, files))
        if fit > self.most or fit < len(files):
            notify(f"{os.path.basename(path)} has {len(files)} files. DeepSeek gets {min(fit, self.most)} of them, "
                   "and Lucy's scripts can use all.")

    # ---------------- the user does something ----------------

    def do_show(self):
        """Tell the window everything it shows."""
        self.listed, self.working = None, False
        tell("modes", think=self.think, auto=self.auto)
        for talk in dict.fromkeys([*self.talks.values(), self.talk]):
            tell("talk", key=talk.key)
            self.repeat(talk)
        self.show_talk(self.talk)
        self.show_files()

    def do_send(self, text):
        text, talk = text.strip(), self.talk
        if not text:
            if self.files:
                notify("Type what to do with the attached files.")
            return
        word = text.lower()
        if talk.review and word in ("y", "yes", "run"):
            self.decide(talk, True)
        elif talk.review and word in ("n", "no", "deny"):
            self.decide(talk, False)
        elif talk.review:
            self.decide(talk, False, text, self.take_files())
        else:
            self.add_task(talk, text, self.take_files())

    def do_edit(self, id, text):
        """Put text in place of a message from before, and go on from there. If Lucy is working in this chat, she stops."""
        text, talk = text.strip(), self.talk
        asked = next((a for a in talk.asked if a.id == id), None)
        if not text or asked is None:
            return
        if talk.paused:
            talk.left, talk.paused = None, False
            self.show_left(talk)
        talk.queue = [task for task in talk.queue if not task.instead and not task.left]
        talk.queue.insert(0, Waiting(text, still_there(asked.files), id))
        talk.keep_state()
        if talk.busy:
            self.stop_work(talk)
        if talk.running or not self.ready():
            self.changed(talk)
        talk.wake()

    def do_decide(self, run, step=None):
        talk = next((t for t in self.talks.values() if t.review and t.review[0].id == step), self.talk if step is None else None)
        if talk:
            self.decide(talk, run)

    def do_stop(self):
        if self.talk.busy:
            self.stop_work(self.talk)

    def do_now(self, id=None):
        """Stop what is going on in this chat and work on a waiting message instead."""
        talk = self.talk
        for task in talk.queue:
            if talk.busy and (task.id == id or id is None):
                talk.queue.remove(task)
                talk.queue.insert(0, task)
                talk.keep_state()
                self.stop_work(talk)
                break

    def do_unqueue(self, id):
        talk = self.talk
        talk.queue = [task for task in talk.queue if task.id != id]
        if talk.paused and not talk.left and not talk.queue:
            talk.give_up()  # nothing is left
        talk.keep_state()
        self.changed(talk)

    def do_continue(self):
        """Go on with what was left when Lucy was closed."""
        talk = self.talk
        if not talk.paused:
            return
        left, talk.left, talk.paused = talk.left, None, False
        if left:
            talk.queue.insert(0, Waiting(left["text"], still_there(left["files"]), left=left))
        self.show_left(talk)
        self.changed(talk)
        talk.wake()

    def do_new(self):
        if self.talk in self.talks.values():
            self.show_talk(self.Talk())

    def are_busy(self, talks):
        """Whether Lucy is working in one of these chats, so they can't be deleted. Says so too."""
        if not any(talk.running or talk.queue and not talk.paused for talk in talks):
            return False
        notify("Lucy is working in " + ("one of these chats" if len(talks) > 1 else "this chat") + ". Stop her there first.", tone=ASK)
        return True

    def do_think(self, on):
        self.think = on  # from the next message on
        tell("modes", think=on, auto=self.auto)

    def do_auto(self, on):
        self.auto = on
        tell("modes", think=self.think, auto=on)
        if on:
            for talk in list(self.talks.values()):
                self.decide(talk, True)  # commands that were waiting run too


def still_there(files):
    """Those of the files that came with a message that are still on this Mac."""
    return [f for f in files if os.path.isabs(f) and os.path.exists(f)]


def stop_talks(talks):
    """Lucy is closing: stop everything that is running, and take the labels off the tabs she used."""
    STOP_REQUESTED.set()
    for talk in talks:
        talk.cancel.set()
        if talk.process is not None:
            stop_process(talk.process)
    for talk in talks:
        try:
            remove_labels(talk.tabs_file)
        except OSError:
            pass
