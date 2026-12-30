"""Files the user attaches: from the clipboard, in folders, and what DeepSeek gets of them."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from html import unescape

from helpers.screen import HOST

MAX_SIZE = 100 * 1024 * 1024     # bytes of a file that Lucy reads
ROOM = 600_000                   # tokens of text to send with a message. DeepSeek takes about a million, and these are estimates
FOLDER_ROOM = 30_000             # and for each file that is only there because its folder was attached
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".ico", ".avif", ".heic", ".heif"}
SKIP = {"node_modules", "__pycache__", "venv", "site-packages"}  # folders that aren't worth a look


def extension(path):
    return os.path.splitext(path)[1].lower()


def unreadable(path):
    """Why Lucy can't open a file, or "" if she can."""
    try:
        if os.path.isdir(path):
            os.listdir(path)
        else:
            with open(path, "rb") as f:
                f.read(1)
        return ""
    except FileNotFoundError:
        return "it was moved or deleted."
    except PermissionError:
        return (f"macOS won't let Lucy read it. Copy it to another folder, or allow {HOST} under "
                "System Settings > Privacy & Security > Files & Folders.")
    except OSError as exc:
        return exc.strerror or str(exc)


def keep(path, folder):
    """The path to attach for a file the user chose. A temporary file, such as a screenshot dragged
    from the corner of the screen, soon disappears, so that one is copied into folder."""
    temporary = os.path.realpath(tempfile.gettempdir()) + os.sep
    real = os.path.realpath(path)
    if os.path.isdir(path) or not real.startswith(temporary) or real.startswith(os.path.realpath(folder) + os.sep):
        return path
    copy = os.path.join(tempfile.mkdtemp(dir=folder), os.path.basename(path))
    shutil.copyfile(path, copy)
    return copy


def inside(folder, limit=2000):
    """The files in a folder and its subfolders, nearest first, without hidden ones."""
    found = []
    for at, folders, names in os.walk(folder):
        folders[:] = sorted(f for f in folders if not f.startswith(".") and f not in SKIP)
        found += [os.path.join(at, n) for n in sorted(names) if not n.startswith(".")]
        if len(found) >= limit:
            break
    return sorted(found[:limit], key=lambda p: (p.count(os.sep), p.lower()))


def fingerprint(path):
    """The same for two files with the same contents, or the path if it can't be read or is a folder."""
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return path


def without_copies(paths):
    """paths without files whose contents are already in the list."""
    first = {}
    for path in paths:
        first.setdefault(fingerprint(path), path)
    return list(first.values())


def clipboard_files(folder, board=""):
    """Files copied in Finder, or a copied picture saved into folder."""
    path = os.path.join(folder, "pasted.png")
    n = 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, f"pasted-{n}.png")
    out = subprocess.run(["osascript", "-l", "JavaScript", "-e", """
        ObjC.import('AppKit');
        function run([path, name]) {
          const board = name ? $.NSPasteboard.pasteboardWithName(name) : $.NSPasteboard.generalPasteboard;
          const files = ObjC.deepUnwrap(board.propertyListForType('NSFilenamesPboardType'));
          if (files && files.length) return files.join('\\n');
          const kind = ['public.png', 'public.tiff'].find(t => !board.dataForType(t).isNil());
          if (!kind) return '';
          const png = $.NSBitmapImageRep.imageRepWithData(board.dataForType(kind))
            .representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $());
          return png.writeToFileAtomically(path, true) ? path : '';
        }
    """, path, board], capture_output=True, text=True).stdout
    return [p for p in out.splitlines() if os.path.exists(p)]


def start_and_end(path, text, part):
    """Only the start and end of a text that is too long: this part of the whole, from 0 to 1."""
    size = int(len(text) * part)
    head, tail = size * 2 // 3, size - size * 2 // 3
    return (f"[{path} is too long to show whole. This is its start and end. The whole file is on this Mac: "
            f"use code to search or read the rest.]\n\n{text[:head]}\n\n"
            f"[... {len(text) - size:,} characters left out ...]\n\n{text[len(text) - tail:]}")


def tokens(text):
    """About how many tokens a text is for DeepSeek, going by its start, middle and end."""
    size, middle = 20_000, len(text) // 2
    sample = text if len(text) <= 3 * size else text[:size] + text[middle:middle + size] + text[-size:]
    pieces = len(re.findall(r"[A-Z]?[a-z]{1,8}|[A-Z]{1,4}|\d{1,3}|[^\W\dA-Za-z_]{1,2}|[^\w\s]|_", sample))
    return int(1.3 * pieces * len(text) / max(1, len(sample)))


def pdf_words(path):
    return subprocess.run(["osascript", "-l", "JavaScript", "-e", """
        ObjC.import('PDFKit');
        function run([path]) {
          const pdf = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(path));
          return pdf.isNil() || pdf.string.isNil() ? '' : pdf.string.js;
        }
    """, path], capture_output=True, text=True, errors="replace", timeout=60).stdout


def office_words(path, kind):
    """The text of a Word, PowerPoint or Excel file. Those are zip files with XML in them."""
    def plain(xml):
        return unescape(re.sub(r"<[^>]*>", "", xml))

    with zipfile.ZipFile(path) as file:
        def read(name):
            with file.open(name) as f:
                return f.read(50_000_000).decode("utf-8", "replace")  # more than enough to see it's too long

        def parts(pattern):
            found = [n for n in file.namelist() if re.fullmatch(pattern, n)]
            return sorted(found, key=lambda n: int(re.search(r"(\d*)\.xml", n)[1] or 0))

        if kind != ".xlsx":
            pages = ["word/document.xml"] if kind == ".docx" else parts(r"ppt/slides/slide\d+\.xml")
            return "\n\n".join(plain(re.sub(r"</[wa]:p>", "\n", read(n))) for n in pages)
        shared = []
        if "xl/sharedStrings.xml" in file.namelist():
            shared = [plain(s) for s in re.findall(r"<si>(.*?)</si>", read("xl/sharedStrings.xml"), re.S)]
        rows = []
        for sheet in parts(r"xl/worksheets/sheet\d+\.xml"):
            for row in re.findall(r"<row\b[^>]*>(.*?)</row>", read(sheet), re.S):
                cells = re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S)
                rows.append("\t".join(shared[int(plain(v))] if 't="s"' in about else plain(re.sub(r"<f\b.*?</f>", "", v, flags=re.S))
                                      for about, v in cells))
            rows.append("")
        return "\n".join(rows)
