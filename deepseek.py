"""DeepSeek's API: replies as they are written, the credit on the account, and titles for chats."""
import json
import queue
import re
import socket
import threading
import time

import requests

BASE = "https://api.deepseek.com"
MODEL = "deepseek-flash"    # the one that can see pictures
LONGEST = 65_536            # tokens in one reply, thinking included
CONTEXT = 1_048_576         # tokens that fit in a chat
KEYS = "https://platform.deepseek.com/api_keys"  # where the user gets a key,
TOP_UP = "https://platform.deepseek.com/top_up"  # and more credit
QUIET = 12                  # seconds without a word from DeepSeek, after which Lucy looks whether the internet is still there
SIGNS = {"USD": "$", "CNY": "\u00a5"}

# DeepSeek decides itself when to search. The search runs on its side and costs nothing extra.
TOOLS = [{"type": "deepseek_web_search"}]

WEB = requests.Session()    # keeps the connection open between messages, which saves a moment each time


class ApiError(Exception):
    """Why there is no reply. kind says what helps: a new "key", more "credit", "wait", the internet ("offline"), a shorter chat
    ("long"), or nothing ("")."""

    def __init__(self, text, kind=""):
        super().__init__(text)
        self.kind = kind


def refused(response):
    """The error for an answer other than 200."""
    code = response.status_code
    try:
        said = str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        said = ""
    if code == 401:
        return ApiError("DeepSeek doesn't accept this API key.", "key")
    if code == 402:
        return ApiError(f"Your DeepSeek account is out of credit. Add some at {TOP_UP} and send that again.", "credit")
    if code in (408, 429) or code >= 500:
        return ApiError("DeepSeek is busy.", "wait")
    if re.search(r"context|too long|maximum.{0,30}(length|tokens)", said, re.I):
        return ApiError("This chat is too long for DeepSeek.", "long")
    return ApiError(f"DeepSeek turned that down: {said[:300] or code}")


def unreachable(problem):
    """The error for a connection that failed."""
    if isinstance(problem, requests.exceptions.SSLError):
        return ApiError("There is no secure connection to DeepSeek. Something on this network may be in the way.", "offline")
    return ApiError("Can't reach DeepSeek. Check the internet connection.", "offline")


def reachable():
    """Whether DeepSeek can be reached now, whatever it answers. On a connection of its own, because old ones may be dead."""
    try:
        with requests.Session() as web:
            web.trust_env = WEB.trust_env
            web.head(BASE, timeout=5)
        return True
    except requests.RequestException:
        WEB.close()  # what it kept open is no use any more. It opens new connections by itself
        return False


def headers(key):
    return {"Authorization": f"Bearer {key}"}


def clean(key):
    """A key as the user pasted it, without spaces and line breaks."""
    key = "".join(key.split())
    if not key.isascii() or not key.isprintable() or len(key) < 20:
        raise ApiError("That doesn't look like an API key. It starts with sk- and is longer.", "key")
    return key


def balance(key):
    """The credit left on the account: the amount, the sign of its currency, all of it in words such as "$4.21", and
    whether it is enough to go on. This costs nothing."""
    try:
        response = WEB.get(f"{BASE}/user/balance", headers=headers(key), timeout=15)
    except requests.RequestException as exc:
        raise unreachable(exc) from None
    if response.status_code != 200:
        raise refused(response)
    try:
        about = response.json()
        found = [(float(b["total_balance"]), SIGNS.get(b["currency"], b["currency"] + " "), b["total_balance"])
                 for b in about.get("balance_infos") or []]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ApiError("DeepSeek's answer about the credit makes no sense.", "wait") from None
    found = [f for f in found if f[0]] or found[:1]  # an account can have dollars and yuan
    amount, sign, _ = found[0] if found else (0.0, "", "")
    return amount, sign, " + ".join(sign + words for _, sign, words in found), bool(about.get("is_available"))


def counted(usage):
    """What a reply used, for helpers/usage.py."""
    usage = usage or {}
    return {"read": usage.get("prompt_tokens") or 0, "cached": usage.get("prompt_cache_hit_tokens") or 0,
            "written": usage.get("completion_tokens") or 0}


def title(key, text):
    """A short title for a chat that starts with text, or "" if DeepSeek gives none, and the tokens that took."""
    body = {"model": MODEL, "messages": [{"role": "user", "content": text[:2000]}], "thinking": {"type": "disabled"},
            "max_tokens": 16, "title": {"enabled": True}}
    try:
        about = WEB.post(f"{BASE}/chat/completions", json=body, headers=headers(key), timeout=30).json()
        return " ".join((about["choices"][0]["message"].get("title") or "").split()), counted(about.get("usage"))
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return "", counted(None)


def pieces(key, body, cancelled):
    """The pieces of a reply while DeepSeek writes it, and {} while there is nothing new. Ends early once cancelled() is true."""
    found, open_now, gone, heard = queue.Queue(), [], threading.Event(), time.monotonic()

    def read():  # on a thread of its own, because nothing may arrive for a while
        nonlocal heard
        response = None
        try:
            response = WEB.post(f"{BASE}/chat/completions", json=body, headers=headers(key), stream=True, timeout=(10, 120))
            open_now.append(response)
            if gone.is_set():  # it was stopped before DeepSeek had answered
                return
            if response.status_code != 200:
                raise refused(response)
            for line in response.iter_lines():
                heard = time.monotonic()
                if gone.is_set():
                    return
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":  # other lines only keep the connection open
                    found.put(json.loads(line[5:]))
            found.put(None)
        except ApiError as exc:
            found.put(exc)
        except (requests.RequestException, OSError, ValueError, AttributeError) as exc:
            found.put(unreachable(exc))
        finally:
            if response is not None:
                response.close()

    def watch():  # when the internet goes away, nothing says so: it only gets quiet
        looked = heard
        while not gone.wait(3):
            if time.monotonic() - max(heard, looked) > QUIET:
                if not reachable() and not reachable():
                    found.put(unreachable(None))
                    return
                looked = time.monotonic()

    threading.Thread(target=read, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    try:
        while not cancelled():
            try:
                piece = found.get(timeout=0.05)
            except queue.Empty:
                piece = {}
            if piece is None:
                return
            if isinstance(piece, Exception):
                raise piece
            yield piece
    finally:
        gone.set()
        for response in open_now:
            try:  # hanging up makes DeepSeek stop writing, and charging for it
                response.raw.connection.sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass  # it had ended already


def ask(key, messages, think, show, cancelled):
    """DeepSeek's reply to messages, as the message to add to them, and the tokens it used. If it was cancelled, what there
    was of the reply, with "cut". DeepSeek doesn't say then what it used.

    show(thought, text, searches) is called while it is being written, at most 20 times a second."""
    body = {"model": MODEL, "messages": messages, "stream": True, "stream_options": {"include_usage": True}, "max_tokens": LONGEST,
            "tools": TOOLS, "thinking": {"type": "enabled" if think else "disabled"}}
    thought, text, ended, calls, searches, used = "", "", "", [], [], None
    last_step, shown, new = 0, 0.0, False

    for piece in pieces(key, body, cancelled):
        if piece.get("error"):
            raise ApiError("DeepSeek broke off its reply.", "wait")
        used = piece.get("usage") or used
        for choice in piece.get("choices") or []:
            more, event = choice.get("delta") or {}, choice.get("server_tool_event") or {}
            new = True
            thought += more.get("reasoning_content") or ""
            text += more.get("content") or ""
            calls = more.get("server_tool_calls") or calls
            ended = choice.get("finish_reason") or ended
            if event.get("type") == "step_reasoning_done":  # what it thinks after this belongs to the next step
                thought = thought.rstrip() + "\n\n"
                last_step = len(thought)
            elif event.get("type") == "call_started":
                action = (event.get("call") or {}).get("action") or {}
                searches.append(", ".join(action.get("queries") or []) or action.get("url") or "")
        if new and (ended or time.monotonic() - shown >= 0.05):
            shown, new = time.monotonic(), False
            show(thought, text, searches)

    reply = {"role": "assistant", "content": text}
    if not ended:
        if cancelled():
            return {**reply, "cut": True}, counted(used)
        raise ApiError("DeepSeek broke off its reply.", "wait")
    if ended == "content_filter":
        raise ApiError("DeepSeek's content filter stopped its reply.")
    if ended == "insufficient_system_resource":
        raise ApiError("DeepSeek is busy.", "wait")
    if thought[last_step:].strip():
        reply["reasoning_content"] = thought[last_step:]
    if calls:
        reply["server_tool_calls"] = calls  # DeepSeek wants these back as they are
    if thought.strip():
        reply["thought"] = thought.strip()  # all of it, for the screen
    return reply, counted(used)
