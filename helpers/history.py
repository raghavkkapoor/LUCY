"""Reads the messages of a DeepSeek chat back as tasks, to show a chat that was opened from the sidebar."""
import ast
import re

from helpers.Constants import MAGIC_STOP_WORD

# What Lucy writes around the user's own words and around the output of code. See Constants.py.
# "New task, same rules:" is only in older chats: it made DeepSeek forget what was said before.
NEXT_TASK = re.compile(r"(?:^|\n)(?:New task, same rules:|(My new message comes first\..*?Same rules:)) ?", re.S)
FOLLOW_UP = re.compile(r"(?:^|\n)That finished the task: [^\n]*\n\n")
CARRIED_OVER = re.compile(r"\n+(?:Earlier in this session, oldest first:|This continues an earlier chat, so).*", re.S)
ATTACHED = re.compile(r"\n+Attached:\n(- .*)", re.S)
REMINDER = re.compile(r"\n+If that finishes the task, reply .*", re.S)
FINISHED = re.compile(r"\n?That finished the task: (.*)", re.S)
DENIED = re.compile(r"I denied that block, so nothing ran\.(?: Do this instead: (.*))?", re.S)
NOT_A_TASK = re.compile(r"Reply with one ```python block|Your reply didn't arrive|I stopped your last reply, so nothing in it ran")
# The rules with the user's own instructions, up to the task. Those can have a line in them that starts with "Task:" too.
RULES = re.compile(r"(You are Lucy,(?:(?!<about_me>).)*?(?:<about_me>.*?</about_me>\s*)?)\n+Task: ?", re.S)
OUT_OF_TIME = re.compile(r"(?:^|\n\n)This has taken \d+ hours, so I stopped it\.")


class Past:
    """A task from an earlier message."""

    def __init__(self, text="", files=(), at=None, unseen="", stopped=False):
        attached = ATTACHED.search(text)
        self.id = 0             # its number on screen, if it can be edited
        self.at = at            # the number of the message it is from
        self.unseen, self.stopped = unseen, stopped  # what else that message told DeepSeek, see BaseTalk
        self.task = ATTACHED.sub("", text).strip()
        self.files = re.findall(r"^- (/.*?)(?: \(.*\))?$", attached[1], re.M) if attached else list(files)
        self.parts = []   # ["thought", text] or ["command", code, output, how it ended]
        self.result = ""
        self.untold = ""  # what its last script printed, if DeepSeek hasn't been told

    def last_command(self):
        """The command that waits for its output, or None."""
        last = self.parts[-1] if self.parts else ["none"]
        return last if last[0] == "command" and last[2] is None else None


def step_name(code):
    """What a script says it does, in its first line."""
    name = (re.findall(r"^#\s*step:\s*(.+)$", code, re.M | re.I) or ["Run a command"])[0].strip().rstrip(".")
    return name[:1].upper() + name[1:]


def same_text(code):
    """A text that is the same for all scripts that do the same, whatever their comments and spacing."""
    try:
        return ast.dump(ast.parse(code))
    except (SyntaxError, ValueError):
        return " ".join(code.split())


def same_code(a, b):
    return same_text(a) == same_text(b)


def result_in(code):
    """The sentence in a script's done("..."), if it is written out."""
    try:
        calls = [n for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "done" and n.args]
        return next((c.args[0].value for c in calls if isinstance(c.args[0], ast.Constant)), "")
    except (SyntaxError, ValueError):
        return ""


def find_rules(text):
    """Where the rules are in a message, or None. Only the output of the task before can come first."""
    at = 0
    if not text.startswith("You are Lucy,"):
        at = text.find("\nYou are Lucy,") + 1 if "That finished the task: " in text or text.startswith("I stopped") else 0
        if not at:
            return None
    return RULES.match(text, at)


def knows(texts, rules):
    """Whether these are the rules DeepSeek was given last, in a chat with these messages."""
    found = next(filter(None, map(find_rules, reversed(texts))), None)
    return found is not None and found[1].split() == rules.split()


def own_words(text):
    """Where the user's own words begin in a later message, or None if it only has what Lucy says. And whether they had
    stopped her just before."""
    starts = list(NEXT_TASK.finditer(text))
    if starts:
        return starts[-1].end(), bool(starts[-1][1])
    follow_up = FOLLOW_UP.search(text)
    if follow_up:
        return follow_up.end(), False
    hers = NOT_A_TASK.match(text) or DENIED.match(text) or REMINDER.search(text) or OUT_OF_TIME.search(text)
    return None if hers else 0, False


def lucy_from(messages):
    """The number of the first message that is Lucy's work. Before it, or without it, a chat is an ordinary one."""
    texts = [m["text"].strip() if m["who"] == "user" else "" for m in messages]
    for i, text in enumerate(texts):
        if text.startswith("You are Lucy,") or find_rules(text):
            return i
    return 0 if any(NEXT_TASK.search(t) or FOLLOW_UP.search(t) or REMINDER.search(t) for t in texts) else len(messages)


def told_later(output, result):
    """What the next message says about a script that finished its task. The result is on one line, so that read_back()
    knows where the user's words begin."""
    return f"{output}\nThat finished the task: {' '.join(result.split())}"


def add_output(past, text):
    """Put what a message says about the last command with that command."""
    command, denied = past.last_command(), DENIED.match(text)
    finished = FINISHED.search(text)
    if finished:
        past.result = finished[1].strip()
    output = FINISHED.sub("", REMINDER.sub("", text)).strip()
    if command and denied:
        command[2:] = "", "denied" + (f": {denied[1].strip()[:60]}" if denied[1] else "")
    elif command:
        command[2:] = output, "failed" if output.startswith("Failed.") else "stopped" if output.startswith("I stopped that") else ""


def read_back(messages, split_answer, plain, ended=lambda code: None):
    """The tasks in a chat's messages, oldest first. ended says how a script ended its task, see kept.results()."""
    tasks, lucy = [], lucy_from(messages)
    given = filter(None, (find_rules(m["text"].strip()) for m in messages if m["who"] == "user"))
    old = not any("done(" in found[1] for found in given)  # the words around output were others once
    for i, m in enumerate(messages):
        if i < lucy:  # an ordinary chat, whose code nobody ran
            if m["who"] == "user":
                tasks.append(Past(m["text"].strip(), m["files"], i))
                continue
            if not tasks:
                tasks.append(Past())
            if plain(m["think"]):
                tasks[-1].parts.append(["thought", plain(m["think"])])
            tasks[-1].result = plain(m["answer"])
            continue

        if m["who"] == "user":
            text = m["text"].strip()
            rules = find_rules(text)
            if rules:
                before = text[:rules.start()].strip()
                if tasks and before:
                    add_output(tasks[-1], before)
                tasks.append(Past(CARRIED_OVER.sub("", text[rules.end():]), m["files"], i, before))
                continue
            start, stopped = own_words(text)
            if start == 0 and old and tasks and tasks[-1].last_command():
                start = None
            before = NEXT_TASK.sub("", text[:start]).strip()
            if tasks and before:
                add_output(tasks[-1], before)
            if start is not None:
                tasks.append(Past(text[start:], m["files"], i, before, stopped))
            continue

        if not tasks:
            tasks.append(Past())  # its question wasn't loaded
        past, (scripts, prose) = tasks[-1], split_answer(m["answer"])
        thought = plain(m["think"])
        if thought:
            past.parts.append(["thought", thought])
        if scripts:
            past.parts.append(["command", "\n\n".join(scripts), None, ""])
        elif prose:
            past.result = prose.replace(MAGIC_STOP_WORD, "").strip(" :,-\n")

    for past in tasks:
        command = past.last_command()
        if command and not past.result:  # it finished the task by itself
            command[2], past.result = ended(command[1]) or (None, result_in(command[1]))
            if command[2] is not None and past is tasks[-1]:
                past.untold = told_later(command[2], past.result)
    return tasks
