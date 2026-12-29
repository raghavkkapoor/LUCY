"""Files in the terminal version's window: picking and dropping them, and small previews made of characters."""
import os
import re
import shlex
import struct
import subprocess
import tempfile
from urllib.parse import unquote

from rich.text import Text

from helpers.files import IMAGES, extension

QUICK_LOOK = {".pdf", ".svg", ".ppt", ".pptx", ".key", ".doc", ".docx", ".pages", ".xls", ".xlsx", ".numbers",
              ".mov", ".mp4", ".m4v"}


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
    const app = $.NSApplication.sharedApplication, panel = $.NSOpenPanel.openPanel;
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
    panel.canChooseFiles = panel.canChooseDirectories = panel.allowsMultipleSelection = true;
    panel.message = 'Choose files or folders for Lucy';
    panel.prompt = 'Attach';
    app.activateIgnoringOtherApps(true);
    const chosen = Number(panel.runModal) === 1 ? ObjC.unwrap(panel.URLs).map(url => url.path.js) : [];
    chosen.join('\\n');
"""


def pick_files():
    """Ask for files and folders with the usual macOS dialog."""
    out = subprocess.run(["osascript", "-l", "JavaScript", "-e", PICKER], capture_output=True, text=True).stdout
    return [p for p in out.splitlines() if os.path.exists(p)]


# Previews: each character cell shows 2 x 2 pixels, using block characters in two colours.
BLOCKS = " \u2598\u259d\u2580\u2596\u258c\u259e\u259b"  # top left = 1, top right = 2, bottom left = 4
PANEL = (43, 43, 43)  # shown behind transparent pictures


def pixels(path, width, height, fine=4):
    """The picture scaled to width x height, as rows of (r, g, b). Each pixel averages fine x fine of the picture's."""
    with tempfile.TemporaryDirectory() as folder:
        out = os.path.join(folder, "small.bmp")
        subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", "-z", str(height * fine), str(width * fine), path, "--out", out],
                       capture_output=True, timeout=20)
        with open(out, "rb") as f:
            data = f.read()
    start, = struct.unpack_from("<I", data, 10)
    wide, tall = struct.unpack_from("<ii", data, 18)
    size = struct.unpack_from("<H", data, 28)[0] // 8
    stride = (wide * size + 3) // 4 * 4
    rows = []
    for y in range(abs(tall)):
        line = start + (y if tall < 0 else tall - 1 - y) * stride
        row = []
        for x in range(wide):
            b, g, r = data[line + x * size:line + x * size + 3]
            if size == 4:
                a = data[line + x * size + 3] / 255
                r, g, b = (int(c * a + p * (1 - a)) for c, p in zip((r, g, b), PANEL))
            row.append((r, g, b))
        rows.append(row)
    return [[tuple(sum(p[c] for line in rows[y * fine:(y + 1) * fine] for p in line[x * fine:(x + 1) * fine]) // fine ** 2
                   for c in range(3)) for x in range(width)] for y in range(height)]


def cell(four):
    """The block character and two colours that come closest to 2 x 2 pixels."""
    best = None
    for mask in range(8):
        front = [c for i, c in enumerate(four) if mask >> i & 1]
        back = [c for i, c in enumerate(four) if not mask >> i & 1]
        ink, paper = (tuple(sum(v) // len(s) for v in zip(*s)) if s else PANEL for s in (front, back))
        error = sum((p - q) ** 2 for i, c in enumerate(four) for p, q in zip(c, ink if mask >> i & 1 else paper))
        if best is None or error < best[0]:
            best = (error, BLOCKS[mask], ink, paper)
    return best[1], "rgb(%d,%d,%d) on rgb(%d,%d,%d)" % (best[2] + best[3])


def preview(path, width, height):
    """A small picture of the file, at most width x height characters, or None if it has none."""
    try:
        with tempfile.TemporaryDirectory() as folder:
            if extension(path) in QUICK_LOOK:
                # qlmanage hangs on some files. The alarm ends it even if Lucy has closed by then.
                subprocess.run(["/usr/bin/perl", "-e", "alarm 8; exec @ARGV", "/usr/bin/qlmanage", "-t", "-s", "256", "-o", folder, path],
                               capture_output=True, timeout=20)
                path = os.path.join(folder, os.listdir(folder)[0])
            elif extension(path) not in IMAGES:
                return None
            sizes = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", path],
                                   capture_output=True, text=True, timeout=20).stdout
            wide, tall = (int(n) for n in re.findall(r"pixel\w+: (\d+)", sizes))
            cols = max(1, min(width, round(height * 2 * wide / tall)))  # a cell is twice as tall as it is wide
            rows = max(1, min(height, round(cols * tall / wide / 2)))
            return mosaic(pixels(path, cols * 2, rows * 2))
    except (OSError, ValueError, IndexError, struct.error, subprocess.TimeoutExpired):
        return None


def mosaic(grid):
    """Rows of pixels as text, 2 x 2 of them to a character."""
    text = Text()
    for y in range(0, len(grid), 2):
        if y:
            text.append("\n")
        for x in range(0, len(grid[y]), 2):
            text.append(*cell([grid[y][x], grid[y][x + 1], grid[y + 1][x], grid[y + 1][x + 1]]))
    return text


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
