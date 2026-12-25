"""The words of a document, page by page, scans included.

A PDF's own text is taken where it has any.  A page that is only a picture is
read with tesseract, if that is installed.  Reading a scan takes a second or
two a page, so a call stops after BUDGET seconds and says where to go on.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List
from xml.etree import ElementTree

BUDGET = 25                     # seconds; an assistant gives up after about a minute
MOST = 40                       # pages at a time
_ENOUGH = 25                    # letters; a scan with a page number or a stamp still counts as a picture
_TURNS = threading.BoundedSemaphore(2)   # scans read at once, so that the app stays quick for everyone
_PICTURES = {"png", "jpg", "jpeg", "tif", "tiff", "webp", "gif"}


def _run(command: List[str], seconds: float) -> bytes:
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=max(1.0, seconds))
    except (OSError, subprocess.TimeoutExpired):
        return b""
    return done.stdout if done.returncode == 0 else b""


@lru_cache(maxsize=1)
def _languages() -> str:
    tesseract = shutil.which("tesseract")
    have = _run([tesseract, "--list-langs"], 10).decode("utf-8", "replace").split() if tesseract else []
    return "+".join(x for x in ("eng", "hin") if x in have)


def _read_picture(picture: Path, seconds: float) -> str:
    languages = _languages()
    if not languages or seconds <= 0:
        return ""
    began = time.monotonic()
    if not _TURNS.acquire(timeout=seconds):
        return ""
    try:
        seconds -= time.monotonic() - began
        return _run([shutil.which("tesseract"), str(picture), "stdout", "-l", languages], seconds).decode("utf-8", "replace")
    finally:
        _TURNS.release()


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t\xa0]+", " ", text.replace("\r", ""))
    return re.sub(r" ?\n(?: ?\n)+", "\n\n", text).strip()


def _word(path: Path) -> str:
    """The text of a Word file, tables included."""
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            if z.getinfo("word/document.xml").file_size > 60_000_000:
                raise ValueError
            data = z.read("word/document.xml")
        if b"<!DOCTYPE" in data[:2000]:
            raise ValueError
        body = ElementTree.fromstring(data)
    except (KeyError, ValueError, OSError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
        raise ValueError("This Word file cannot be opened. It may be damaged.") from exc
    signs = {w + "tab": "\t", w + "br": "\n", w + "cr": "\n"}
    return "\n".join("".join(n.text or "" if n.tag == w + "t" else signs.get(n.tag, "") for n in p.iter()) for p in body.iter(w + "p"))


def _pdf_pages(path: Path, first: int, last: int) -> List[str]:
    tool = shutil.which("pdftotext")
    if tool:
        text = _run([tool, "-enc", "UTF-8", "-f", str(first), "-l", str(last), str(path), "-"], BUDGET)
        return text.decode("utf-8", "replace").split("\f")[:last - first + 1]
    from pdfminer.high_level import extract_text

    return extract_text(str(path), page_numbers=list(range(first - 1, last))).split("\f")[:last - first + 1]


def _pdf_length(path: Path) -> int:
    from pypdf import PdfReader

    return len(PdfReader(str(path)).pages)


def read(path: Path, first: int = 1, count: int = 10, plain: Callable[[Path], str] = lambda p: "") -> Dict[str, Any]:
    """{"pages": how many there are, "text": [{"page", "text", "scan"}], "next": page or None}

    *plain* gives the text of a file that has no pages, such as a Word file.
    Raises ValueError when the file cannot be read at all.
    """
    kind = path.suffix.lower().lstrip(".")
    if kind in _PICTURES:
        text = _tidy(_read_picture(path, BUDGET))
        return {"pages": 1, "text": [{"page": 1, "text": text, "scan": True}], "next": None}
    if kind != "pdf":
        whole = _tidy(_word(path) if kind == "docx" else plain(path))
        size = 6000                         # letters to a "page", so that a long one also comes in parts
        parts = [whole[i:i + size] for i in range(0, len(whole), size)] or [""]
        first = max(first, 1)
        some = [{"page": first + i, "text": t, "scan": False} for i, t in enumerate(parts[first - 1:first - 1 + min(max(count, 1), MOST)])]
        after = first + len(some)
        return {"pages": len(parts), "text": some, "next": after if after <= len(parts) else None}

    try:
        total = _pdf_length(path)
    except Exception as exc:
        raise ValueError("This PDF cannot be opened. It may be damaged or have a password.") from exc
    ends = time.monotonic() + BUDGET
    first = max(first, 1)
    if first > total:
        raise ValueError(f"This document has {total} {'page' if total == 1 else 'pages'}.")
    last = min(first + min(max(count, 1), MOST) - 1, total)
    found = _pdf_pages(path, first, last)
    found += [""] * (last - first + 1 - len(found))
    out: List[Dict[str, Any]] = []
    draw = shutil.which("pdftoppm")
    for page, text in enumerate(found, first):
        scan = len(re.sub(r"\W", "", text)) < _ENOUGH
        if scan and draw and _languages():
            left = ends - time.monotonic()
            if left < 3 and out:
                return {"pages": total, "text": out, "next": page}
            with tempfile.TemporaryDirectory() as folder:
                _run([draw, "-r", "200", "-gray", "-png", "-singlefile", "-f", str(page), "-l", str(page), str(path), f"{folder}/p"], left)
                text = _read_picture(Path(folder, "p.png"), ends - time.monotonic()) or text
        out.append({"page": page, "text": _tidy(text), "scan": scan})
    return {"pages": total, "text": out, "next": last + 1 if last < total else None}
