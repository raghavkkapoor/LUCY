"""The chats, kept on this Mac. The API doesn't remember anything, so every message goes along again each time.

Each chat has a folder: about.json with its title, messages.jsonl with a message on each line, its pictures, and while there
is something left to do in it, open.json with that.
"""
import base64
import json
import os
import shutil
import time
from threading import Lock

from helpers import kept
from helpers.usage import NONE, added

FOLDER = os.path.join(os.environ.get("LUCY_HOME") or "", "chats")
SAVING = Lock()              # a chat can get its title just as a message is added
MOST_PICTURES = 30_000_000   # bytes of pictures in one request. DeepSeek takes 48 MiB, and they grow by a third on the way


class Chat:
    def __init__(self, name="", about=None):
        self.id = name or f"{int(time.time())}-{os.urandom(3).hex()}"
        self.folder = os.path.join(FOLDER, self.id)
        self.about = about or {"title": "", "pinned": False, "changed": time.time(), "used": dict(NONE), "long": 0}
        if not name:
            os.makedirs(FOLDER, mode=0o700, exist_ok=True)
            os.mkdir(self.folder, 0o700)
            self.save()

    def save(self, **about):
        """Keep the title and so on. The file is replaced in one go, so a crash can't leave half of it."""
        path = os.path.join(self.folder, "about.json")
        with SAVING:
            self.about.update(about)
            with open(path + ".new", "w", encoding="utf-8") as f:
                json.dump(self.about, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(path + ".new", path)

    def add(self, message):
        with open(os.path.join(self.folder, "messages.jsonl"), "a", encoding="utf-8") as f:
            f.write("\n" + json.dumps(message))  # on a new line even if Lucy was killed while writing the last one
            f.flush()
            os.fsync(f.fileno())
        self.save(changed=time.time())

    def keep_open(self, work):
        """Keep what is left to do here, in case Lucy is closed in the middle of it. With "", nothing is."""
        kept.write(os.path.join(self.folder, "open.json"), work)

    def left_open(self):
        """What was left to do here when Lucy was closed, or {}."""
        try:
            work = json.loads(kept.read(os.path.join(self.folder, "open.json")) or "{}")
        except ValueError:
            return {}
        return work if isinstance(work, dict) else {}

    def count(self, used):
        """Add the tokens of a reply to those of this chat. With the last one, they are also how long the chat is by now."""
        self.save(used=added(self.about["used"], used), long=used["read"] + used["written"])

    def go_back(self, count):
        """Keep only the first count messages. The others stay in the file, but don't count any more."""
        self.add({"back": count})

    def messages(self):
        found = []
        try:
            with open(os.path.join(self.folder, "messages.jsonl"), encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue  # an empty line, or Lucy was killed while writing it
                    if not isinstance(message, dict):
                        continue
                    if "back" in message:
                        del found[message["back"]:]
                    else:
                        found.append(message)
        except FileNotFoundError:
            pass
        return found

    def delete(self):
        shutil.rmtree(self.folder, ignore_errors=True)


def all_chats():
    """Every chat on this Mac, by id."""
    found = {}
    try:
        names = os.listdir(FOLDER)
    except FileNotFoundError:
        return found
    for name in names:
        try:
            with open(os.path.join(FOLDER, name, "about.json"), encoding="utf-8") as f:
                about = json.load(f)
            found[name] = Chat(name, {"title": str(about["title"]), "pinned": bool(about["pinned"]), "changed": float(about["changed"]),
                                      "used": added(about.get("used") or NONE, NONE), "long": int(about.get("long") or 0)})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            try:  # the file is damaged, but what was said is still there
                changed = os.path.getmtime(os.path.join(FOLDER, name, "messages.jsonl"))
            except OSError:
                continue
            found[name] = Chat(name, {"title": "", "pinned": False, "changed": changed, "used": dict(NONE), "long": 0})
    return found


def group(changed, now=None):
    """The heading a chat is listed under."""
    today = time.localtime(now)
    midnight = time.mktime((*today[:3], 0, 0, 0, 0, 0, -1))
    for days, name in ((0, "Today"), (1, "Yesterday"), (7, "Last 7 days"), (30, "Last 30 days")):
        if changed >= midnight - days * 86400:
            return name
    return time.strftime("%B %Y", time.localtime(changed))


def from_user(message, folder, pictures):
    """A message of the user as parts for the API. pictures are the names of those that are still shown."""
    parts = [f"[file name]: {name}\n[file content begin]\n{text}\n[file content end]" for name, text in message.get("texts") or []]
    parts = [{"type": "text", "text": "\n\n".join([*parts, message["text"]])}]
    for name in message.get("pictures") or []:
        if name not in pictures:
            parts.append({"type": "text", "text": f"[{name} isn't shown any more]"})
            continue
        with open(os.path.join(folder, name), "rb") as f:
            data = base64.b64encode(f.read()).decode()
        kind = "png" if name.endswith(".png") else "jpeg"
        parts.append({"type": "image_url", "image_url": {"url": f"data:image/{kind};base64,{data}"}})
    return parts


def for_api(messages, folder, fill=False):
    """messages the way the API takes them. When there are too many pictures, the oldest are left out.

    With fill, replies without thoughts say so. DeepSeek may ask for that once DeepThink is on."""
    room, pictures = MOST_PICTURES, set()
    for name in [name for m in messages for name in m.get("pictures") or []][::-1]:
        try:
            room -= os.path.getsize(os.path.join(folder, name))
        except OSError:
            continue
        if room < 0:
            break
        pictures.add(name)

    ready = []
    for m in messages:
        if m["role"] == "user":
            parts = from_user(m, folder, pictures)
            if ready and ready[-1]["role"] == "user":  # the reply in between was stopped before it began
                ready[-1]["content"] += parts
            else:
                ready.append({"role": "user", "content": parts})
        elif m.get("content") or m.get("server_tool_calls"):
            ready.append({**({"reasoning_content": ""} if fill else {}),
                          **{k: m[k] for k in ("role", "content", "reasoning_content", "server_tool_calls") if k in m}})
    for m in ready:
        if m["role"] == "user" and len(m["content"]) == 1:
            m["content"] = m["content"][0]["text"]
    return ready
