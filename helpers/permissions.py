"""What macOS has to allow before Lucy can work. The app's setup shows it, and only the user can say yes.

allow_scripts() then switches on the one Chrome setting Lucy needs, so the user doesn't have to look for it.
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import time
from ctypes import byref, c_bool, c_char_p, c_int32, c_long, c_uint32, c_void_p

# The apps that most tasks need. macOS asks about each app once, and about any other when a task first uses it.
APPS = {"com.google.Chrome": "Chrome", "com.apple.finder": "Finder", "com.apple.systemevents": "System Events"}
SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_"

# Each switch in System Settings: its key, its name there, what it's for, and the page it is on.
SWITCHES = [
    ("control", "Accessibility", "lets Lucy switch on the setting it needs in Chrome", "Accessibility"),
    ("screen", "Screen Recording", "lets DeepSeek see screenshots", "ScreenCapture"),
    ("disk", "Full Disk Access", "no question for each folder. Covers all files, even Mail", "AllFiles"),
]
SERVICES = {"control": "Accessibility", "screen": "ScreenCapture", "disk": "SystemPolicyAllFiles"}  # what tccutil calls them

# Whether the setup was done, and what was chosen in it. The app says where to keep it.
DONE_FILE = os.path.join(os.environ.get("LUCY_HOME", ""), "lucy-setup.json")

UTF8, YES = 0x08000100, 0
APP_BY_ID, ANY = (int.from_bytes(code, "big") for code in (b"bund", b"****"))


class Target(ctypes.Structure):
    _pack_ = 2
    _fields_ = [("kind", c_uint32), ("data", c_void_p)]


def framework(name, **functions):
    """A macOS framework, with (result, *arguments) for each function that is used."""
    library = ctypes.CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")
    for function, (result, *arguments) in functions.items():
        getattr(library, function).restype = result
        getattr(library, function).argtypes = arguments
    return library


CORE = framework(
    "CoreFoundation", CFStringCreateWithCString=(c_void_p, c_void_p, c_char_p, c_uint32),
    CFStringGetCString=(c_bool, c_void_p, c_char_p, c_long, c_uint32), CFGetTypeID=(c_long, c_void_p),
    CFStringGetTypeID=(c_long,), CFArrayGetTypeID=(c_long,), CFArrayGetCount=(c_long, c_void_p),
    CFArrayGetValueAtIndex=(c_void_p, c_void_p, c_long), CFRetain=(c_void_p, c_void_p), CFRelease=(None, c_void_p),
    CFDictionaryCreate=(c_void_p, c_void_p, c_void_p, c_void_p, c_long, c_void_p, c_void_p))
SCREEN = framework(
    "ApplicationServices", AXIsProcessTrusted=(c_bool,), AXIsProcessTrustedWithOptions=(c_bool, c_void_p),
    CGPreflightScreenCaptureAccess=(c_bool,), CGRequestScreenCaptureAccess=(c_bool,),
    AXUIElementCreateApplication=(c_void_p, c_int32), AXUIElementSetMessagingTimeout=(c_int32, c_void_p, ctypes.c_float),
    AXUIElementCopyAttributeValue=(c_int32, c_void_p, c_void_p, c_void_p), AXUIElementPerformAction=(c_int32, c_void_p, c_void_p))
EVENTS = framework(
    "CoreServices", AECreateDesc=(ctypes.c_int16, c_uint32, c_char_p, c_long, c_void_p),
    AEDeterminePermissionToAutomateTarget=(c_int32, c_void_p, c_uint32, c_uint32, c_bool))


# ============================================================
# ASKING MACOS
# ============================================================

def granted():
    """The keys of the SWITCHES that are on."""
    on = []
    if SCREEN.AXIsProcessTrusted():
        on.append("control")
    if SCREEN.CGPreflightScreenCaptureAccess():
        on.append("screen")
    try:
        os.listdir(os.path.expanduser("~/Library/Application Support/com.apple.TCC"))  # closed without it
        on.append("disk")
    except OSError:
        pass
    return on


def granted_now():
    """The same from a new process, because macOS gives a running one its old answers."""
    try:
        out = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], capture_output=True, text=True, timeout=10).stdout
        return json.loads(out)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return granted()


def signature(app):
    """What macOS knows the app at this path by. Unless it is signed with a certificate, that is this exact build."""
    try:
        return subprocess.run(["/usr/bin/codesign", "-d", "-r-", app], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


COPIES = """
ObjC.import('AppKit');
function run(argv) {
  if (argv[0] === 'trash') return String($.NSFileManager.defaultManager.trashItemAtURLResultingItemURLError($.NSURL.fileURLWithPath(argv[1]), null, null));
  const found = $.NSWorkspace.sharedWorkspace.URLsForApplicationsWithBundleIdentifier(argv[1]);
  return JSON.stringify(ObjC.unwrap(found).map(url => url.path.js));
}
"""


def other_copies(app, build):
    """Other versions of this app on the Mac. macOS keeps one entry per app, so allowing one of them locks the other out."""
    out = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", COPIES, "find", app], capture_output=True, text=True).stdout
    try:
        paths = json.loads(out)
    except ValueError:
        return []
    return [path for path in paths if not re.search(r"^/(private|Volumes)/|/\.Trash/", path) and signature(path) not in ("", build)]


def put_in_trash(path):
    subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", COPIES, "trash", path], capture_output=True)


def forget(key, app):
    """Take the app with this bundle id off the list of a switch. An entry from an earlier version stays there and looks
    on, but doesn't count for this one, not even after switching it off and on again."""
    subprocess.run(["/usr/bin/tccutil", "reset", SERVICES[key], app], capture_output=True)


def request(key):
    """Have macOS put this app in the list of a switch, and open that list."""
    if key == "control":
        names = (c_void_p * 1)(c_void_p.in_dll(SCREEN, "kAXTrustedCheckOptionPrompt").value)
        values = (c_void_p * 1)(c_void_p.in_dll(CORE, "kCFBooleanTrue").value)
        options = CORE.CFDictionaryCreate(None, names, values, 1, None, None)
        SCREEN.AXIsProcessTrustedWithOptions(options)
        CORE.CFRelease(options)
    elif key == "screen":
        SCREEN.CGRequestScreenCaptureAccess()
    else:
        granted()  # trying is what puts it in the list
    page = next(page for k, _, _, page in SWITCHES if k == key)
    subprocess.run(["/usr/bin/open", SETTINGS + page], capture_output=True)


def may_control(app, ask=False):
    """Whether this app may control another: True, False, or None if the user hasn't said. With ask, macOS asks them."""
    target = Target()
    EVENTS.AECreateDesc(APP_BY_ID, app.encode(), len(app.encode()), byref(target))
    return {0: True, -1743: False}.get(EVENTS.AEDeterminePermissionToAutomateTarget(byref(target), ANY, ANY, ask))


APP_CALLS = """
ObjC.import('AppKit');
function run(argv) {
  const running = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(argv[1]);
  if (argv[0] === 'running') return String(Number(running.count) > 0);
  if (argv[0] === 'installed') return String(!$.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier(argv[1]).isNil());
  for (let i = 0; i < Number(running.count); i++) running.objectAtIndex(i).terminate;
}
"""


def app_call(what, app):
    return subprocess.run(["osascript", "-l", "JavaScript", "-e", APP_CALLS, what, app], capture_output=True, text=True).stdout.strip() == "true"


def ask_about(app):
    """Have macOS ask whether this app may control another. It has to run for that, so it is opened, hidden, if needed."""
    if not app_call("installed", app):
        return
    opened = not app_call("running", app)
    if opened:
        subprocess.run(["/usr/bin/open", "-g", "-j", "-b", app], capture_output=True)
        end = time.time() + 8
        while time.time() < end and not app_call("running", app):
            time.sleep(0.2)
    if may_control(app) is None:
        may_control(app, ask=True)  # waits for the answer
    if opened:
        app_call("quit", app)


# ============================================================
# THE SETUP
# ============================================================

def remembered():
    try:
        with open(DONE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def remember(app, **what):
    """Keep something about the setup."""
    known = remembered()
    known[app] = {**known.get(app, {}), **what}
    try:
        with open(DONE_FILE, "w", encoding="utf-8") as f:
            json.dump(known, f)
    except OSError:
        pass  # it will ask again next time


# ============================================================
# CHROME'S SETTING
# ============================================================

def text_for(string):
    return CORE.CFStringCreateWithCString(None, string.encode(), UTF8)


def attribute(element, name):
    """An attribute of a part of another app's window: a string, a list of parts, another part, or None."""
    value, key = c_void_p(), text_for(name)
    failed = SCREEN.AXUIElementCopyAttributeValue(element, key, byref(value))
    CORE.CFRelease(key)
    if failed or not value.value:
        return None
    kind = CORE.CFGetTypeID(value)
    if kind == CORE.CFStringGetTypeID():
        room = ctypes.create_string_buffer(2000)
        CORE.CFStringGetCString(value, room, len(room), UTF8)
        CORE.CFRelease(value)
        return room.value.decode(errors="replace")
    if kind == CORE.CFArrayGetTypeID():
        parts = [CORE.CFRetain(CORE.CFArrayGetValueAtIndex(value, i)) for i in range(CORE.CFArrayGetCount(value))]
        CORE.CFRelease(value)
        return parts
    return value.value


def scripts_item(element, depth=0):
    """The menu entry "Allow JavaScript from Apple Events". Both names stay the same in other languages."""
    title = attribute(element, "AXTitle") or ""
    if depth > 3 and "JavaScript" in title and "Apple" in title:
        return element
    if depth < 7:
        for part in attribute(element, "AXChildren") or []:
            found = scripts_item(part, depth + 1)
            if found:
                return found
    return None


def allow_scripts(pid):
    """Tick View > Developer > Allow JavaScript from Apple Events in Chrome. This needs Accessibility.
    Returns whether it is ticked."""
    if not SCREEN.AXIsProcessTrusted():
        return False
    chrome = SCREEN.AXUIElementCreateApplication(pid)
    SCREEN.AXUIElementSetMessagingTimeout(chrome, 5)
    bar = attribute(chrome, "AXMenuBar")
    item = scripts_item(bar) if bar else None
    if not item:
        return False
    if attribute(item, "AXMenuItemMarkChar"):
        return True  # pressing it again would switch it off
    press = text_for("AXPress")
    failed = SCREEN.AXUIElementPerformAction(item, press)
    CORE.CFRelease(press)
    return not failed


if __name__ == "__main__":
    print(json.dumps(granted()))
