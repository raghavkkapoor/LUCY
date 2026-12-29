"""Whether Shift is held down.

Apple's Terminal sends the same thing for Enter with and without Shift, so Lucy asks macOS. This needs no permission.
"""
import ctypes

SHIFT = 0x20000  # kCGEventFlagMaskShift

try:
    flags = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices").CGEventSourceFlagsState
    flags.restype, flags.argtypes = ctypes.c_uint64, [ctypes.c_int]
except (OSError, AttributeError):
    flags = None


def shift_held():
    return bool(flags and flags(0) & SHIFT)  # 0: the state of this login session's keyboards


class InOrder:
    """For a box to type in. Textual sends keys such as Backspace round the whole app to find out what they do, so on a
    busy Mac the next letter can overtake them. This box looks them up itself."""

    async def _on_key(self, event):
        for binding in self._bindings.key_to_bindings.get(event.key, ()):
            if await self.app.run_action(binding.action, self):  # not for Copy, say, when nothing is selected in the box
                event.stop()
                event.prevent_default()
                break
