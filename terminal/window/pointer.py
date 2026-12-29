"""The pointing hand over things you can click, in Terminal.

Other terminals change the mouse cursor when an app asks for it, which Textual does. Terminal ignores that,
so here Lucy sets it herself. macOS lets a program in the background do so after SetsCursorInBackground.
"""
import ctypes
import os
import time
from ctypes import c_char_p, c_double, c_int, c_uint32, c_void_p

IBEAM, HAND = 1, 13  # macOS' numbers for its cursors. Terminal shows the first one over its text


class Point(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class Pointer:
    """Call moved() with every mouse event in Lucy's window, and changed() when something else changes what
    is under the mouse. The cursor belongs to the whole screen, so it's left alone if the mouse may be elsewhere."""

    def __init__(self):
        self.shown, self.place, self.time = IBEAM, None, 0
        self.system = self.connect() if os.environ.get("TERM_PROGRAM") == "Apple_Terminal" else None

    def connect(self):
        """macOS' graphics functions, or None if this macOS doesn't have them."""
        try:
            system = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            system.CGEventCreate.restype, system.CGEventCreate.argtypes = c_void_p, [c_void_p]
            system.CGEventGetLocation.restype, system.CGEventGetLocation.argtypes = Point, [c_void_p]
            system.CFRelease.argtypes = [c_void_p]
            system.CFStringCreateWithCString.restype = c_void_p
            system.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
            system.CGSSetConnectionProperty.argtypes = [c_int, c_int, c_void_p, c_void_p]
            system.CoreCursorSet.argtypes = [c_int, c_int]
            self.me = system.CGSMainConnectionID()
            name = system.CFStringCreateWithCString(None, b"SetsCursorInBackground", 0x08000100)
            yes = c_void_p.in_dll(system, "kCFBooleanTrue")
            return system if self.me and system.CGSSetConnectionProperty(self.me, self.me, name, yes) == 0 else None
        except (OSError, AttributeError, ValueError):
            return None

    def mouse(self):
        event = self.system.CGEventCreate(None)
        if not event:
            return None
        point = self.system.CGEventGetLocation(event)
        self.system.CFRelease(event)
        return point.x, point.y

    def show(self, cursor):
        # The hand is set every time, because Terminal may have put its own cursor back.
        if cursor == HAND or cursor != self.shown:
            self.system.CoreCursorSet(self.me, cursor)
            self.shown = cursor

    def moved(self, clickable):
        if self.system:
            self.place, self.time = self.mouse(), time.monotonic()
            self.show(HAND if clickable else IBEAM)

    def leave(self):
        """Lucy is closing."""
        if self.system and self.shown == HAND and self.mouse() == self.place:
            self.show(IBEAM)

    def changed(self, clickable):
        if self.system and self.place and time.monotonic() - self.time < 1 and self.mouse() == self.place:
            self.show(HAND if clickable else IBEAM)
