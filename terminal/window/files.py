"""Files in Lucy's window: picking and dropping them, and what stands in for their pictures."""
import os
import shlex
import subprocess
from urllib.parse import unquote

from rich.text import Text

from helpers.files import extension

def dropped_files(text):
    """The files and folders in text if it holds nothing else, as when they are dropped on a terminal."""
    text = text.strip()
    try:
        words = shlex.split(text)
    except ValueError:
        words = []
    for names in ([text], words, text.splitlines()):
        paths = [os.path.expanduser(unquote(n[7:]) if n.startswith("file://") else n) for n in names]
        if paths and all(p.startswith("/") and p.strip("/") and os.path.exists(p) for p in paths):
            return paths
    return []


PICKER = """
    ObjC.import('AppKit');
    function run([message, prompt, pictures]) {
      const app = $.NSApplication.sharedApplication, panel = $.NSOpenPanel.openPanel;
      app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
      panel.canChooseDirectories = panel.allowsMultipleSelection = !pictures;
      if (pictures) panel.allowedFileTypes = $(['public.image']);
      panel.message = message;
      panel.prompt = prompt;
      app.activateIgnoringOtherApps(true);
      return Number(panel.runModal) === 1 ? ObjC.unwrap(panel.URLs).map(url => url.path.js).join('\\n') : '';
    }
"""


def pick_files(message="Choose files or folders for Lucy", pictures=False):
    """Ask for files and folders, or for one picture, with the usual macOS dialog."""
    words = [message, "Choose", "pictures"] if pictures else [message, "Attach"]
    out = subprocess.run(["osascript", "-l", "JavaScript", "-e", PICKER, *words], capture_output=True, text=True).stdout
    return [p for p in out.splitlines() if os.path.exists(p)]


def badge(path, width, height):
    """What stands in for a file without a picture: its type, on a colour."""
    kind = "FOLDER" if os.path.isdir(path) else extension(path)[1:6].upper() or "FILE"
    colors = {"PDF": "#b3423a", "CSV": "#2f7d4f", "XLS": "#2f7d4f", "XLSX": "#2f7d4f", "DOC": "#2f5f9e", "DOCX": "#2f5f9e",
              "PPT": "#b5622b", "PPTX": "#b5622b", "FOLDER": "#3f7cac", "ZIP": "#8a7430", "PY": "#35618c"}
    lines = [" " * width] * height
    lines[(height - 1) // 2] = kind.center(width)
    return Text("\n".join(lines), style=f"bold #ffffff on {colors.get(kind, '#565656')}")


def short_name(path, width):
    """The file's name, cut in the middle so the ending stays readable."""
    name = os.path.basename(path)
    if len(name) <= width:
        return name
    tail = min(len(extension(path)) + 2, width // 2)
    return name[:width - tail - 1] + "\u2026" + name[-tail:]
