"""How many tokens Lucy has used, and how much credit there was at the last top-up. DeepSeek's API tells neither, so
they are counted here and kept in a file."""
import json
import time
from threading import Lock

from helpers import kept

NONE = {"read": 0, "cached": 0, "written": 0}  # cached is the part of read that DeepSeek still knew, which costs far less
DAYS = 31           # how many of them are kept
TOP_UP = 1          # credit can't go up by less, except when it is rounded


def added(a, b):
    return {k: int(a.get(k, 0)) + int(b.get(k, 0)) for k in NONE}


def tokens_of(used):
    return used["read"] + used["written"]


class Usage:
    def __init__(self):
        self.lock = Lock()
        try:
            known = json.loads(kept.read(kept.USAGE) or "{}")
            self.days = {str(day): added(used, NONE) for day, used in known.get("days", {}).items()}
            self.total = added(known.get("total", NONE), NONE)
            self.since = str(known.get("since", ""))
            self.left, self.full = float(known.get("left", 0)), float(known.get("full", 0))
        except (ValueError, TypeError, AttributeError):  # the file is damaged
            self.days, self.total, self.since, self.left, self.full = {}, dict(NONE), "", 0.0, 0.0

    def save(self):
        try:
            kept.write(kept.USAGE, json.dumps({"since": self.since, "total": self.total, "left": self.left, "full": self.full,
                                               "days": dict(sorted(self.days.items())[-DAYS:])}))
        except OSError:
            pass  # it is counted on until Lucy closes

    def today(self):
        return self.days.get(time.strftime("%Y-%m-%d"), dict(NONE))

    def add(self, used):
        """Count the tokens of a reply."""
        day = time.strftime("%Y-%m-%d")
        with self.lock:
            self.since = self.since or day
            self.days[day] = added(self.days.get(day, NONE), used)
            self.total = added(self.total, used)
            self.save()

    def part_left(self, left):
        """How much of the credit is left, from 0 to 1, going by what there was at the last top-up or when Lucy first looked."""
        with self.lock:
            if left != self.left or left > self.full:
                self.full = left if left >= self.left + TOP_UP else max(self.full, left)
                self.left = left
                self.save()
            return left / self.full if self.full > 0 else 0.0
