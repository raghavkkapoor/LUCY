"""Reads attached files, on this Mac: DeepSeek's API gets their text, and pictures in the size it looks at."""
import os
import re
import shutil
import subprocess
import tempfile

from helpers.files import (FOLDER_ROOM, IMAGES, MAX_SIZE, ROOM, extension, inside, office_words, pdf_words, start_and_end,
                           tokens, unreadable, without_copies)

MOST = 50                   # files with one message
PIXELS = 1300 * 1300        # DeepSeek scales larger pictures down to this many
PAGES = 10                  # pages of a scanned document, which go as pictures
OFFICE = {".docx", ".pptx", ".xlsx"}
TEXTUTIL = {".doc", ".rtf", ".odt", ".webarchive"}

SCAN = """
    ObjC.import('PDFKit');
    ObjC.import('AppKit');
    function run([path, folder, most]) {
      const pdf = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(path));
      if (pdf.isNil()) return;
      for (let i = 0; i < Math.min(Number(pdf.pageCount), Number(most)); i++) {
        const picture = pdf.pageAtIndex(i).thumbnailOfSizeForBox($.NSMakeSize(1300, 1300), 1);
        $.NSBitmapImageRep.imageRepWithData(picture.TIFFRepresentation)
          .representationUsingTypeProperties($.NSBitmapImageFileTypeJPEG, $()).writeToFileAtomically(folder + '/page-' + (i + 1) + '.jpg', true);
      }
    }
"""


def is_text(path):
    """Whether a file holds text, going by how it starts."""
    try:
        with open(path, "rb") as f:
            start = f.read(8192)
    except OSError:
        return False
    if start[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return True
    return bool(start) and b"\0" not in start and "\ufffd" not in start[:-4].decode("utf-8", "replace")[:-1]


def can_read(path):
    """Whether DeepSeek can get what is in this file."""
    try:
        if not 0 < os.path.getsize(path) <= MAX_SIZE:
            return False
    except OSError:
        return False
    return extension(path) in IMAGES | OFFICE | TEXTUTIL | {".pdf"} or is_text(path)


def text_of(path):
    """The text in a file, or "" if there is none."""
    kind = extension(path)
    try:
        if kind == ".pdf":
            return pdf_words(path)
        if kind in OFFICE:
            return office_words(path, kind)
        if kind in TEXTUTIL:
            return subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", path], capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
        with open(path, "rb") as f:
            data = f.read()
        return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
    except Exception:  # a damaged document can fail in many ways
        return ""


def new_name(folder, path, ending):
    """A free name for a picture in folder."""
    stem, n = re.sub(r"[^\w-]+", "-", os.path.splitext(os.path.basename(path))[0]).strip("-") or "picture", 1
    name = stem + ending
    while os.path.exists(os.path.join(folder, name)):
        n += 1
        name = f"{stem}-{n}{ending}"
    return name


def keep_picture(path, folder):
    """Copy a picture into folder, no larger than DeepSeek looks at. Returns its name there, or "" if it can't be read."""
    about = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", path], capture_output=True, text=True, timeout=30).stdout
    size = [int(n) for n in re.findall(r"pixel\w+: (\d+)", about)]
    if len(size) != 2 or not all(size):
        return ""
    wide, tall = size
    if wide * tall <= PIXELS and max(size) <= 4096 and extension(path) in (".png", ".jpg", ".jpeg") and os.path.getsize(path) < 1_000_000:
        name = new_name(folder, path, extension(path))
        shutil.copyfile(path, os.path.join(folder, name))
        return name
    scale = min(1, (PIXELS / (wide * tall)) ** 0.5, 4096 / max(size))
    name = new_name(folder, path, ".jpg")
    subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "90",
                    "-z", str(max(1, int(tall * scale))), str(max(1, int(wide * scale))), path, "--out", os.path.join(folder, name)],
                   capture_output=True, timeout=60)
    return name if os.path.exists(os.path.join(folder, name)) else ""


def scanned(path, folder):
    """The pages of a document without text, as pictures in folder. Returns their names."""
    with tempfile.TemporaryDirectory() as pages:
        subprocess.run(["osascript", "-l", "JavaScript", "-e", SCAN, path, pages, str(PAGES)], capture_output=True, timeout=60)
        found = sorted(os.listdir(pages), key=lambda n: int(re.search(r"\d+", n)[0]))
        stem = os.path.splitext(os.path.basename(path))[0]
        names = []
        for page in found:
            named = os.path.join(pages, f"{stem}-{page}")
            os.rename(os.path.join(pages, page), named)
            names.append(keep_picture(named, folder))
    return [n for n in names if n]


def gather(paths, folder, room=ROOM):
    """What DeepSeek gets of attached files: [(name, text)], the names of pictures now in folder, and the names of
    files that were too long, of which it gets the start and end. What is in folders comes last."""
    direct = [p for p in paths if not os.path.isdir(p)]
    chosen = [p for p in direct if can_read(p) and not unreadable(p)][-MOST:]
    for path in filter(os.path.isdir, paths):
        for file in inside(path):
            if len(chosen) >= MOST:
                break
            if can_read(file) and not unreadable(file):
                chosen.append(file)

    texts, pictures, cut = {}, [], []
    for path in without_copies(chosen):
        if extension(path) in IMAGES:
            pictures += filter(None, [keep_picture(path, folder)])
            continue
        text = text_of(path)
        if text.strip():
            texts[path] = text
        elif extension(path) == ".pdf":
            pictures += scanned(path, folder)

    # Short files go whole, and the long ones share the room that is left.
    sizes = {path: tokens(text) for path, text in texts.items()}
    for n, path in enumerate(sorted(texts, key=sizes.get)):
        share = room // (len(texts) - n)
        if path not in direct:
            share = min(share, FOLDER_ROOM)
        if sizes[path] > share:
            texts[path] = start_and_end(path, texts[path], share / sizes[path])
            cut.append(os.path.basename(path))
        room -= min(sizes[path], share)
    return [(path, text) for path, text in texts.items()], pictures, cut
