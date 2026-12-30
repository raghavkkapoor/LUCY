"""Pictures in Lucy's window, as sharp as the screen can show them.

A terminal has no pictures, so Lucy Terminal.app draws them itself (terminal/app/Pictures.swift). A widget here fills its
place with characters that nothing else uses, and tells the app which file they stand for. The app then draws the part of
the picture that belongs to each of them, so scrolling and whatever lies on top work as with any text.
"""
import base64
from collections import deque

from rich.text import Text
from textual.widgets import Static

FIRST, PLACES, LAST = 0xF4000, 128, 0xFFFFD     # the characters, and how many of them each picture has. The app knows these too
FREE = deque(range((LAST + 1 - FIRST) // PLACES))


class Picture(Static):
    """A file as a picture of width x height characters, or in other terminals the text in instead."""

    ALLOW_SELECT = False

    def __init__(self, path, width, height, instead, round=False, **options):
        super().__init__(instead, **options)
        self.path, self.round, self.number = path, round, None
        self.room = width, height
        self.styles.width, self.styles.height = width, height

    def on_mount(self):
        self.show(self.path)

    def show(self, path):
        self.path = path
        if not (path and self.app.in_app):
            return
        if self.number is None:
            if not FREE:
                return
            self.number = FREE.popleft()
        width, height = self.room
        name = base64.b64encode(path.encode("utf-8", "surrogateescape")).decode()
        self.app.tell_app(f"9002;{self.number};{width};{height};{int(self.round)};{name}")
        start = FIRST + self.number * PLACES
        self.update(Text("\n".join("".join(chr(start + y * width + x) for x in range(width)) for y in range(height)), "#ffffff", no_wrap=True))

    def on_unmount(self):
        if self.number is not None:
            self.app.tell_app(f"9002;{self.number}")
            FREE.append(self.number)
            self.number = None
