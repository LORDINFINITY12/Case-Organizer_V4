"""Case files: moving, copying, deleting, restoring, merging and undoing.

The disk is the truth.  The database only remembers what a disk cannot: who
added a file, stars, previous versions, the bin, and what each action did.

Every change goes through :class:`Op`.  It writes the database and moves the
files as one unit: if any part fails, all of it is taken back.  What it did is
kept as a list of small steps, and undoing an action is those steps in reverse.

Deleted items live in ``FS_ROOT/.bin`` and previous versions in
``FS_ROOT/.versions``.  Both are on the same disk as the cases, so moving
something there is a rename, instant at any size.  Neither can be browsed.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
import zipfile
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from services import calendar_events as cal
from services import court
from services import invoices as inv

BIN, VERSIONS, CHAT = ".bin", ".versions", ".chat"
RESERVED = frozenset({BIN, VERSIONS, CHAT})
STAGING = "staging"

# The folders every case type can hold, as offered by Manage Case.
STANDARD_SUBDIRS = (
    "Primary Documents", "Case Law", "Research", "Annexures", "Drafts",
    "Notes", "Court Copies", "Pleadings", "Judgments & Orders",
)
# Folders that sit directly in a case and hold files themselves.
CASE_FOLDERS = ("Primary Documents", "Case Laws", "Legal Notices", "Invoices", "Judgments & Orders", "Office Reports")
# Kept on their own pages, which have records about them; only shown here.
FIRM_FOLDERS = {
    "Case Law": "Case Law", "Invoices": "Invoices", "Legal_Notices": "Legal Notices",
    "Certificates": "Certificates", "Letterheads": "Letterheads", "Vakalatnamas": "Vakalatnamas",
}
# The app finds these two by name, directly in the case folder.
FIXED_FILES = frozenset({"Note.json", "Brief.pdf"})

UNDO_DAYS = 30
_YEAR = re.compile(r"\d{4}")
_TOKEN = re.compile(r"[0-9a-f]{16}")
Parts = Tuple[str, ...]


class FilesError(ValueError):
    """Something the person asked for cannot be done; the text is for them."""

    def __init__(self, msg: str, status: int = 400, **extra: Any) -> None:
        super().__init__(msg)
        self.status = status
        self.extra = extra


# ---- File types ----------------------------------------------------------

def _starts(*heads: bytes) -> Callable[[bytes], bool]:
    return lambda head: head.startswith(heads)


def _riff(kind: bytes) -> Callable[[bytes], bool]:
    return lambda head: head[:4] == b"RIFF" and head[8:12] == kind


def _iso_media(head: bytes) -> bool:
    return head[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"}


def _mpeg_audio(head: bytes) -> bool:
    return head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)


_MARKUP = (b"<!doctype", b"<html", b"<head", b"<body", b"<script", b"<svg", b"<?xml")


def _plain_text(head: bytes) -> bool:
    return not head.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith(_MARKUP)


_OLE = _starts(b"\xD0\xCF\x11\xE0")
_ZIPPED = _starts(b"PK\x03\x04")
FILE_TYPES: Dict[str, Callable[[bytes], bool]] = {
    "pdf": _starts(b"%PDF"), "png": _starts(b"\x89PNG"),
    "jpg": _starts(b"\xFF\xD8\xFF"), "jpeg": _starts(b"\xFF\xD8\xFF"),
    "gif": _starts(b"GIF8"), "webp": _riff(b"WEBP"), "heic": _iso_media,
    "tif": _starts(b"II*\x00", b"MM\x00*"), "tiff": _starts(b"II*\x00", b"MM\x00*"),
    "doc": _OLE, "xls": _OLE, "ppt": _OLE, "msg": _OLE,
    "docx": _ZIPPED, "xlsx": _ZIPPED, "pptx": _ZIPPED, "odt": _ZIPPED,
    "rtf": _starts(b"{\\rtf"),
    "txt": _plain_text, "json": _plain_text, "csv": _plain_text, "eml": _plain_text,
    "mp3": _mpeg_audio, "aac": lambda h: _mpeg_audio(h) or h.startswith(b"ADIF"),
    "wav": _riff(b"WAVE"), "ogg": _starts(b"OggS"), "opus": _starts(b"OggS"),
    "flac": _starts(b"fLaC"), "amr": _starts(b"#!AMR"),
    "m4a": _iso_media, "mp4": _iso_media, "m4v": _iso_media, "mov": _iso_media, "3gp": _iso_media,
    "webm": _starts(b"\x1A\x45\xDF\xA3"), "mkv": _starts(b"\x1A\x45\xDF\xA3"), "avi": _riff(b"AVI "),
}
# Shown in the browser.  Everything else is sent as a download, whatever it is.
PICTURES = ("JPEG", "PNG", "GIF", "WEBP")       # all that Pillow is asked to read of what people send
SHOWN_INLINE = frozenset({
    "pdf", "png", "jpg", "jpeg", "gif", "webp", "txt", "json", "csv",
    "mp3", "aac", "wav", "ogg", "opus", "flac", "m4a", "mp4", "m4v", "mov", "webm",
})
_HIDDEN_TYPES = frozenset({
    "html", "htm", "xhtml", "xht", "shtml", "svg", "xml", "js", "mjs", "php", "phtml",
    "exe", "sh", "bat", "com", "msi", "scr", "cmd", "ps1", "vbs", "jar",
})


def extension(name: str) -> str:
    return name.rsplit(".", 1)[1].lower() if "." in name else ""


def name_problem(name: str) -> Optional[str]:
    """Why a file of this name is refused, or None."""
    parts = name.lower().split(".")
    ext = extension(name)
    if ext in {"zip", "rar", "7z", "tar", "gz"}:
        return "ZIP files are not accepted. Unpack it and add the folder."
    if ext not in FILE_TYPES:
        return f".{ext} files are not accepted." if ext else "Files need an extension, such as .pdf."
    if any(p.strip() in _HIDDEN_TYPES for p in parts[1:-1]):
        return "That file name hides another file type."
    return None


def content_problem(path: Path, name: str) -> Optional[str]:
    """Why the contents do not match the name, or None."""
    ext = extension(name)
    with path.open("rb") as fh:
        head = fh.read(512)
    if not FILE_TYPES[ext](head):
        return f"This is not a real .{ext} file."
    if FILE_TYPES[ext] is _ZIPPED:
        try:
            with zipfile.ZipFile(path) as zf:
                inside = set(zf.namelist())
        except (zipfile.BadZipFile, OSError):
            return f"This .{ext} file is damaged."
        if not inside & {"[Content_Types].xml", "mimetype"}:
            return f"This is a ZIP file, not a .{ext} file."
    return None


_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL",
                      *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))})


def clean_name(name: str) -> str:
    """*name* as something every computer can store, otherwise unchanged."""
    text = re.sub(r"\s+", " ", _ILLEGAL.sub(" ", name or "")).strip().rstrip(". ")
    text = text.lstrip(".") or ""
    if text.split(".", 1)[0].strip().upper() in _DEVICES:
        text = "_" + text
    stem, dot, ext = text.rpartition(".")
    if dot and len(ext) <= 5:
        while len(f"{stem}.{ext}".encode()) > 200:
            stem = stem[:-1]
        return f"{stem.rstrip()}.{ext}"
    while len(text.encode()) > 200:
        text = text[:-1]
    return text.rstrip(". ")


# ---- Where things are ----------------------------------------------------

def resolve(root: Path, rel: str, *, firm: bool = False) -> Tuple[Path, Parts]:
    """The path for *rel*, held inside the case tree (or a firm folder to read).

    Shortcuts are refused, so one placed inside a case cannot lead out of it.
    """
    given = [p for p in (rel or "").replace("\\", "/").split("/") if p]
    if any(p in {".", ".."} or "\x00" in p for p in given):
        raise FilesError("Invalid path")
    base = root.resolve()
    walk = base
    for part in given:
        walk = walk / part
        if walk.is_symlink():
            raise FilesError("Outside the case tree")
    try:
        target = walk.resolve()
        parts = target.relative_to(base).parts
    except (ValueError, OSError):
        raise FilesError("Invalid path")
    if parts and not _YEAR.fullmatch(parts[0]) and not (firm and parts[0] in FIRM_FOLDERS):
        raise FilesError("Outside the case tree")
    if any(p in RESERVED for p in parts):
        raise FilesError("Outside the case tree")
    return target, parts


def is_firm(parts: Parts) -> bool:
    return bool(parts) and parts[0] in FIRM_FOLDERS


def place(parts: Parts) -> str:
    """What kind of folder this is, which decides what may go in it."""
    if is_firm(parts):
        return "firm"
    if len(parts) < 4:
        return ("root", "year", "month", "case")[len(parts)]
    if parts[3] in CASE_FOLDERS or any(p in STANDARD_SUBDIRS for p in parts[4:]):
        return "final"
    return "type" if len(parts) == 4 else "sub"


def _folder_rule(parent: Parts, name: str) -> Optional[str]:
    """Why a folder called *name* may not be made in *parent*, or None."""
    where = place(parent)
    if where == "final":
        return None
    if where in {"type", "sub"}:
        return None if name in STANDARD_SUBDIRS else \
            "Only the standard folders can be made here: " + ", ".join(STANDARD_SUBDIRS) + "."
    if where == "case":
        return None if name in CASE_FOLDERS else "Use New to choose what this is for."
    return "Nothing can be added here. Open a case first."


def destination(root: Path, rel: str) -> Tuple[Path, Parts]:
    """A folder that exists, or a standard one that may be made on first use."""
    target, parts = resolve(root, rel)
    if len(parts) < 3:
        raise FilesError("Nothing can be added here. Open a case first.")
    if not (root / Path(*parts[:3])).is_dir():
        raise FilesError("That case is no longer there.", 404)
    for i in range(3, len(parts)):
        folder = root / Path(*parts[:i + 1])
        if folder.is_dir():
            continue
        if folder.exists():
            raise FilesError("That is a file, not a folder.")
        why = _folder_rule(parts[:i], parts[i])
        if why or place(parts[:i]) == "final":
            raise FilesError(why or "That folder is no longer there.", 400 if why else 404)
    return target, parts


def _free(path: Path) -> Path:
    """*path*, or the same name with (1), (2) … if it is taken."""
    if not os.path.lexists(path):
        return path
    stem, suffix = (path.name, "") if path.is_dir() else (path.stem, path.suffix)
    n = 1
    while os.path.lexists(path.with_name(f"{stem} ({n}){suffix}")):
        n += 1
    return path.with_name(f"{stem} ({n}){suffix}")


def tree(path: Path) -> Iterator[Path]:
    """Every real file under *path*; links and hidden files are left out."""
    if path.is_symlink():
        return
    if path.is_file():
        yield path
        return
    for folder, dirs, files in os.walk(path):
        dirs[:] = sorted((d for d in dirs if not d.startswith(".")
                          and not (Path(folder) / d).is_symlink()), key=str.lower)
        for name in sorted(files, key=str.lower):
            item = Path(folder) / name
            if not name.startswith(".") and not item.is_symlink():
                yield item


def measure(path: Path) -> Tuple[int, int]:
    """(files, bytes) under *path*."""
    count = size = 0
    for item in tree(path):
        with suppress(OSError):
            size += item.stat().st_size
            count += 1
    return count, size


def _print(path: Path) -> List[int]:
    """Enough about a file or folder to tell whether it changed since."""
    if path.is_file():
        st = path.stat()
        return [1, st.st_size, st.st_mtime_ns]
    stats = [p.stat() for p in tree(path)]
    return [len(stats), sum(s.st_size for s in stats), max((s.st_mtime_ns for s in stats), default=0)]


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1024 * 1024):
            h.update(block)
    return h.hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ---- One action ----------------------------------------------------------
# Tables that follow a file wherever it goes, the bin included.
_FOLLOW = ("file_meta", "file_stars", "file_versions", "file_activity", "chat_links")


def _rekey(conn: sqlite3.Connection, old: str, new: str, tables: Sequence[str] = _FOLLOW) -> None:
    for table in tables:
        conn.execute(
            f"UPDATE OR REPLACE {table} SET rel = ? || substr(rel, ?) "
            "WHERE rel = ? OR substr(rel, 1, ?) = ?",
            (new, len(old) + 1, old, len(old) + 1, old + "/"))


class Op:
    """One action by one person, done completely or not at all.

    Use as a context manager.  With *kind* it is remembered for undo; with
    *extend* its steps join an earlier action, so ten dropped files undo as one.
    """

    def __init__(self, conn: sqlite3.Connection, root: Path, user: Any, kind: str = "",
                 *, extend: Optional[int] = None) -> None:
        self.conn, self.root, self.user, self.kind = conn, root.resolve(), user, kind
        self.uid = int(user["id"])
        self.admin = user["role"] == "admin"
        self.steps: List[Dict[str, Any]] = []
        self.needs_admin = False
        self.id = extend
        self._back: List[Callable[[], Any]] = []
        self._after: List[Callable[[], Any]] = []

    # -- begin / end
    def __enter__(self) -> "Op":
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
        if self.id is not None:
            row = self.conn.execute(
                "SELECT * FROM file_ops WHERE id = ? AND user_id = ? AND kind = ? AND undone = 0",
                (self.id, self.uid, self.kind)).fetchone()
            if row is None:
                self.id = None
            else:
                self.steps = json.loads(row["steps"])
                self.needs_admin = bool(row["needs_admin"])
        return self

    def __exit__(self, kind, exc, tb) -> bool:
        try:
            if exc is None:
                self._remember()
                self.conn.commit()
                for fn in self._after:
                    with suppress(OSError):
                        fn()
                return False
        except BaseException:
            self._take_back()
            raise
        self._take_back()
        return False

    def _take_back(self) -> None:
        for fn in reversed(self._back):
            with suppress(OSError):
                fn()
        self.conn.rollback()

    def _remember(self) -> None:
        if not self.kind or not self.steps:
            return
        text = json.dumps(self.steps, ensure_ascii=False)
        if self.id is not None:
            self.conn.execute("UPDATE file_ops SET steps = ? WHERE id = ?", (text, self.id))
            return
        self.conn.execute("DELETE FROM file_ops WHERE created_at < datetime('now', ?)", (f"-{UNDO_DAYS} days",))
        self.id = self.conn.execute(
            "INSERT INTO file_ops (user_id, kind, needs_admin, steps) VALUES (?, ?, ?, ?)",
            (self.uid, self.kind, int(self.needs_admin), text)).lastrowid

    # -- disk
    def path(self, rel: str) -> Path:
        return self.root.joinpath(*rel.split("/"))

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _rename(self, a: Path, b: Path) -> None:
        if not os.path.lexists(a):
            raise FilesError(f"“{a.name}” is no longer there.", 409)
        if os.path.lexists(b) and not (a.parent == b.parent and a.name.lower() == b.name.lower()
                                       and os.path.samefile(a, b)):
            raise FilesError(f"Something called “{b.name}” is there now.", 409)
        try:
            os.rename(a, b)
        except PermissionError:
            raise FilesError(f"“{a.name}” is open in another program, or cannot be changed.", 409)
        self._back.append(lambda: os.rename(b, a))

    def _hidden(self, area: str, name: str) -> Tuple[str, Path]:
        token = secrets.token_hex(8)
        folder = self.root / area / token
        folder.mkdir(parents=True)
        self._back.append(folder.rmdir)
        return token, folder / name

    # -- steps
    def log(self, rel: str, action: str, detail: str = "") -> None:
        self.conn.execute("INSERT INTO file_activity (rel, user_id, action, detail) VALUES (?, ?, ?, ?)",
                          (rel, self.uid, action, detail))

    def _set_meta(self, rel: str, added_by: Optional[int], added_at: Optional[str]) -> None:
        self.conn.execute("INSERT OR REPLACE INTO file_meta (rel, added_by, added_at) VALUES (?, ?, ?)",
                          (rel, added_by, added_at))

    def mkdir(self, folder: Path) -> None:
        """Make *folder* and whatever is missing above it."""
        if folder.is_dir():
            return
        if len(folder.relative_to(self.root).parts) <= 3:
            raise FilesError("That case is no longer there.", 404)
        self.mkdir(folder.parent)
        folder.mkdir()
        self._back.append(folder.rmdir)
        rel = self.rel(folder)
        self._set_meta(rel, self.uid, now())
        self.steps.append({"t": "mkdir", "p": rel})

    def move(self, a: Path, b: Path) -> None:
        self.mkdir(b.parent)
        self._move(self.rel(a), self.rel(b))
        self.steps.append({"t": "mv", "a": self.rel(a), "b": self.rel(b)})

    def _move(self, a: str, b: str) -> None:
        self._rename(self.path(a), self.path(b))
        _rekey(self.conn, a, b)
        old, new = a.split("/"), b.split("/")
        if len(old) == 3:           # a case: its hearings and invoices follow
            cal.rename_case_events(self.conn, old[0], old[1], old[2], new[2])
            inv.rename_case(self.conn, old[0], old[1], old[2], new[2])
            court.rename_case(self.conn, old[0], old[1], old[2], new[2])

    def add(self, staged: Path, b: Path) -> None:
        """Put a finished upload or copy in place."""
        self.mkdir(b.parent)
        self._rename(staged, b)
        self.adopt(b)

    def adopt(self, b: Path) -> None:
        """Record something already written at *b* as new."""
        rel = self.rel(b)
        self._set_meta(rel, self.uid, now())
        self.steps.append({"t": "new", "p": rel, "fp": _print(b)})

    def delete(self, path: Path) -> str:
        rel = self.rel(path)
        token = self._delete(rel)
        self.steps.append({"t": "del", "p": rel, "bin": token})
        return token

    def _delete(self, rel: str) -> str:
        path, parts = self.path(rel), rel.split("/")
        if not os.path.lexists(path):
            raise FilesError(f"“{path.name}” is no longer there.", 409)
        is_dir = path.is_dir()
        count, size = measure(path)
        hearings: List[Any] = []
        noted: Dict[str, Any] = {}
        if len(parts) == 3:
            self.needs_admin = True
            ids = [r["id"] for r in self.conn.execute(
                "SELECT id FROM case_events WHERE case_year = ? AND case_month = ? AND case_name = ?", parts)]
            hearings = [cal.snapshot_event(self.conn, i) for i in ids]
            cal.delete_case_events(self.conn, *parts)
            noted = court.take_out(self.conn, parts)
        token, dest = self._hidden(BIN, path.name)
        self._rename(path, dest)
        _rekey(self.conn, rel, self.rel(dest))
        self.conn.execute(
            "INSERT INTO bin_items (token, name, rel, is_dir, files, size, deleted_by, hearings, court)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (token, path.name, rel, int(is_dir), count, size, self.uid,
             json.dumps(hearings, ensure_ascii=False, default=str), json.dumps(noted, ensure_ascii=False)))
        return token

    def restore(self, token: str, dest: Path) -> None:
        rel = self.rel(dest)
        if rel.count("/") > 2:
            self.mkdir(dest.parent)
        self._restore(token, rel)
        self.steps.append({"t": "undel", "p": rel, "bin": token})

    def _restore(self, token: str, rel: str) -> None:
        row = self.conn.execute("SELECT * FROM bin_items WHERE token = ?", (token,)).fetchone()
        if row is None:
            raise FilesError("That is no longer in the bin.", 409)
        src = self.root / BIN / token / row["name"]
        dest, parts = self.path(rel), rel.split("/")
        if len(parts) == 3:         # a month folder left empty may have been tidied away
            dest.parent.mkdir(parents=True, exist_ok=True)
        elif not dest.parent.is_dir():
            raise FilesError("The folder it was in is no longer there.", 409)
        self._rename(src, dest)
        _rekey(self.conn, self.rel(src), rel)
        court.put_back(self.conn, json.loads(row["court"] or "{}"), parts[:3])
        linked = []                 # hearings can point to each other, so links go in last
        for snap in json.loads(row["hearings"] or "[]"):
            event = snap["event"]
            event.update(case_year=parts[0], case_month=parts[1], case_name=parts[2])
            linked.append((event["id"], event.get("related_event_id")))
            event["related_event_id"] = None
            cal.restore_event(self.conn, _still_valid(self.conn, snap))
        for event_id, other in linked:
            self.conn.execute("UPDATE case_events SET related_event_id = ? WHERE id = ?"
                              " AND EXISTS (SELECT 1 FROM case_events WHERE id = ?)", (other, event_id, other))
        self.conn.execute("DELETE FROM bin_items WHERE token = ?", (token,))
        self._after.append((self.root / BIN / token).rmdir)

    def archive(self, path: Path) -> None:
        """Set the current file aside as a previous version of itself."""
        rel = self.rel(path)
        older = [r["id"] for r in self.conn.execute("SELECT id FROM file_versions WHERE rel = ?", (rel,))]
        self.steps.append({"t": "ver", "p": rel, "v": self._archive(rel), "older": older})

    def _archive(self, rel: str, row: Optional[Dict[str, Any]] = None) -> int:
        path = self.path(rel)
        if not path.is_file():
            raise FilesError(f"“{path.name}” is no longer there.", 409)
        meta = self.conn.execute("SELECT * FROM file_meta WHERE rel = ?", (rel,)).fetchone()
        st = path.stat()
        token, dest = self._hidden(VERSIONS, path.name)
        self._rename(path, dest)
        row = row or {"added_by": meta["added_by"] if meta else None,
                      "added_at": meta["added_at"] if meta else None}
        return self.conn.execute(
            "INSERT INTO file_versions (id, rel, token, name, size, mtime, added_by, added_at, replaced_by)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (row.get("id"), rel, token, path.name, st.st_size, int(st.st_mtime),
             row["added_by"], row["added_at"], self.uid)).lastrowid

    def make_current(self, version_id: int, path: Path) -> None:
        rel = self.rel(path)
        self.steps.append({"t": "cur", "p": rel, "row": self._unarchive(version_id, rel)})

    def _unarchive(self, version_id: int, rel: str, older: Iterable[int] = ()) -> Dict[str, Any]:
        row = self.conn.execute("SELECT * FROM file_versions WHERE id = ?", (version_id,)).fetchone()
        if row is None:
            raise FilesError("That version is no longer there.", 409)
        folder = self.root / VERSIONS / row["token"]
        self._rename(folder / row["name"], self.path(rel))
        self.conn.execute("DELETE FROM file_versions WHERE id = ?", (version_id,))
        for other in older:
            self.conn.execute("UPDATE file_versions SET rel = ? WHERE id = ?", (rel, other))
        self._set_meta(rel, row["added_by"], row["added_at"])
        self._after.append(folder.rmdir)
        return {"id": row["id"], "added_by": row["added_by"], "added_at": row["added_at"]}

    # -- undo / redo, one step at a time
    def reverse(self, s: Dict[str, Any]) -> None:
        t = s["t"]
        if t == "mkdir":
            path = self.path(s["p"])
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
                self._back.append(path.mkdir)
                s["gone"] = True
        elif t == "mv":
            self._move(s["b"], s["a"])
        elif t == "new":
            path = self.path(s["p"])
            if not path.exists() or _print(path) != s["fp"]:
                raise FilesError(f"“{path.name}” has been changed since, so this was not undone.", 409)
            s["bin"] = self._delete(s["p"])
        elif t == "del":
            self._restore(s["bin"], s["p"])
        elif t == "undel":
            s["bin"] = self._delete(s["p"])
        elif t == "ver":
            self._unarchive(s["v"], s["p"], s["older"])
        elif t == "cur":
            self._archive(s["p"], s["row"])

    def repeat(self, s: Dict[str, Any]) -> None:
        t = s["t"]
        if t == "mkdir":
            path = self.path(s["p"])
            if s.pop("gone", None) and not path.exists():
                path.mkdir()
                self._back.append(path.rmdir)
        elif t == "mv":
            self._move(s["a"], s["b"])
        elif t in {"new", "undel"}:
            self._restore(s["bin"], s["p"])
        elif t == "del":
            s["bin"] = self._delete(s["p"])
        elif t == "ver":
            s["v"] = self._archive(s["p"])
        elif t == "cur":
            s["row"] = self._unarchive(s["row"]["id"], s["p"])


def _still_valid(conn: sqlite3.Connection, snap: Dict[str, Any]) -> Dict[str, Any]:
    """A hearing without the people whose accounts have since been removed."""
    users = {r["id"] for r in conn.execute("SELECT id FROM users")}
    if snap["event"].get("created_by") not in users and "created_by" in snap["event"]:
        snap["event"]["created_by"] = None
    kids = snap.get("children") or {}
    kids["event_assignees"] = [r for r in kids.get("event_assignees", []) if r["user_id"] in users]
    for person in kids.get("event_participants", []):
        if person.get("user_id") not in users:
            person["user_id"] = None
    return snap


def undo(conn: sqlite3.Connection, root: Path, user: Any, op_id: int, *, redo: bool = False) -> str:
    """Reverse (or repeat) one of the person's own actions; returns its kind."""
    with Op(conn, root, user) as op:
        row = conn.execute("SELECT * FROM file_ops WHERE id = ? AND user_id = ?", (op_id, op.uid)).fetchone()
        if row is None:
            raise FilesError("That can no longer be undone.", 404)
        if bool(row["undone"]) is not redo:
            raise FilesError("That has already been done.", 409)
        if row["needs_admin"] and not op.admin:
            raise FilesError("Only an admin can do that.", 403)
        steps = json.loads(row["steps"])
        for step in (steps if redo else reversed(steps)):
            (op.repeat if redo else op.reverse)(step)
        conn.execute("UPDATE file_ops SET undone = ?, steps = ? WHERE id = ?",
                     (int(not redo), json.dumps(steps, ensure_ascii=False), op_id))
        return row["kind"]


# ---- What people can do --------------------------------------------------

def _existing(root: Path, rel: str) -> Tuple[Path, Parts]:
    path, parts = resolve(root, rel)
    if len(parts) < 3:
        raise FilesError("Year and month folders cannot be changed.", 403)
    if not path.exists():
        raise FilesError(f"“{path.name}” is no longer there.", 404)
    return path, parts


def _inside(root: Path, rel: str) -> Tuple[Path, Parts]:
    """Something within a case that may be renamed or moved."""
    path, parts = _existing(root, rel)
    if len(parts) == 3:
        raise FilesError("A whole case cannot be moved. Hearings and invoices point to it.", 403)
    if len(parts) == 4 and path.name in FIXED_FILES:
        raise FilesError(f"{path.name} belongs to the case and has to stay where it is.", 403)
    return path, parts


def _items(root: Path, rels: Sequence[str]) -> List[Tuple[Path, Parts]]:
    """The chosen items, without any that sit inside another chosen folder."""
    if not rels:
        raise FilesError("Nothing is selected.")
    found = [_inside(root, r) for r in dict.fromkeys(rels)]
    return [(p, q) for p, q in found if not any(p != o and p.is_relative_to(o) for o, _ in found)]


def new_folder(conn, root: Path, user, rel: str, name: str) -> Dict[str, Any]:
    folder, parts = destination(root, rel)
    if name != clean_name(name) or not name:
        raise FilesError("A folder name cannot use \\ / : * ? \" < > | or end with a dot.")
    why = _folder_rule(parts, name)
    if why or name in RESERVED:
        raise FilesError(why or "Choose another name.")
    if (folder / name).exists():
        raise FilesError("There is already something with that name.", 409)
    with Op(conn, root, user, "New folder") as op:
        op.mkdir(folder / name)
        op.log(op.rel(folder / name), "created")
    return {"rel": "/".join(parts + (name,)), "op": op.id}


def rename(conn, root: Path, user, rel: str, name: str) -> Dict[str, Any]:
    path, parts = _existing(root, rel)
    admin = user["role"] == "admin"
    if len(parts) == 3:
        if not admin:
            raise FilesError("Only an admin can rename a case.", 403)
    else:
        _inside(root, rel)
    if not name or name != clean_name(name):
        raise FilesError("A name cannot use \\ / : * ? \" < > | or end with a dot.")
    if path.is_file():
        # Changing the extension could pass one type of file off as another.
        if extension(name) != extension(path.name):
            raise FilesError("The file extension cannot be changed.")
        if any(p.strip() in _HIDDEN_TYPES for p in name.lower().split(".")[1:-1]):
            raise FilesError("That file name hides another file type.")
    elif len(parts) > 3 and place(parts[:-1]) != "final":
        if len(parts) == 4 and not admin:
            raise FilesError("Only an admin can rename this folder.", 403)
        if len(parts) > 4 and name not in STANDARD_SUBDIRS and not admin:
            raise FilesError(_folder_rule(parts[:-1], name) or "Choose another name.")
    target = path.with_name(name)
    if name == path.name:
        return {"rel": rel, "op": None}
    if target.exists() and not os.path.samefile(path, target):
        raise FilesError("There is already something with that name.", 409)
    with Op(conn, root, user, "Rename") as op:
        op.needs_admin = len(parts) == 3 or (path.is_dir() and len(parts) == 4)
        op.move(path, target)
        op.log(op.rel(target), "renamed", path.name)
    return {"rel": "/".join(parts[:-1] + (name,)), "op": op.id}


def _transfer_rule(source: Path, parts: Parts, dest: Parts) -> Optional[str]:
    """Why *source* may not go in *dest*, or None.  Keeps every case one shape."""
    where = place(dest)
    if where in {"root", "year", "month", "firm"}:
        return "Nothing can be put here. Open a case first."
    if source.is_file():
        return "Open a folder inside the case first." if where == "case" else None
    if where == "case":
        return None if len(parts) == 4 else "Only a whole case-type folder can go directly in a case."
    if where in {"type", "sub"}:
        return None if parts[-1] in STANDARD_SUBDIRS or (where == "type" and place(parts) == "sub") else \
            "Put it in one of the folders here, such as Research."
    return None if len(parts) > 4 or parts[3] in CASE_FOLDERS else \
        "A case-type folder cannot go inside another folder."


def _clash(target: Path, source_is_dir: bool, choice: str) -> str:
    """What to do about a taken name: '' if free, else both, version or skip."""
    if not os.path.lexists(target):
        return ""
    if choice == "version" and (source_is_dir or not target.is_file()):
        return "both"
    return choice


def loose(text: str) -> str:
    """*text* without what filing changes: spaces, underscores, capitals and signs like &."""
    return " ".join(re.sub(r"[^\w\s.-]", "", text).replace("_", " ").casefold().split()).strip(". ")


def _loose_file(name: str) -> Tuple[str, str]:
    stem, _, ext = name.rpartition(".")
    return loose(stem), ext.casefold()


def namesake(folder: Path, name: str) -> Optional[Path]:
    """The file in *folder* that *name* is another writing of.

    A browser adds (1) to a second download, so that is looked past as well.
    """
    if not folder.is_dir():
        return None
    there = {_loose_file(p.name): p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")}
    return there.get(_loose_file(name)) or there.get(_loose_file(re.sub(r"\s*\(\d+\)(?=\.\w+$)", "", name)))


def twin(folder: Path, tmp: Path) -> Optional[Path]:
    """A file in *folder* with exactly the contents of *tmp*, whatever its name."""
    if not folder.is_dir():
        return None
    size, mark = tmp.stat().st_size, None
    for p in sorted(folder.iterdir()):
        if p.is_file() and not p.is_symlink() and not p.name.startswith(".") and p.stat().st_size == size:
            mark = mark or _digest(tmp)
            if _digest(p) == mark:
                return p
    return None


def transfer(conn, root: Path, user, rels: Sequence[str], dest_rel: str, *,
             copy: bool = False, choice: str = "ask") -> Dict[str, Any]:
    """Move or copy *rels* into a folder.  Nothing is ever written over."""
    dest, dparts = destination(root, dest_rel)
    items = _items(root, rels)
    clashes, coming = [], set()
    for path, parts in items:
        why = _transfer_rule(path, parts, dparts)
        if why:
            raise FilesError(why)
        if dest == path or dest.is_relative_to(path):
            raise FilesError("A folder cannot go inside itself.")
        taken = os.path.lexists(dest / path.name) or path.name.lower() in coming
        coming.add(path.name.lower())
        if path.parent != dest and taken:
            clashes.append({"name": path.name, "dir": path.is_dir()})
    if clashes and choice == "ask":
        raise FilesError("Some names are already used there.", 409, conflicts=clashes)

    done: List[str] = []
    skipped = 0
    staged: Dict[Path, Path] = {}
    if copy:                        # the slow part, before anything is locked
        for path, _ in items:
            if path.parent == dest or _clash(dest / path.name, path.is_dir(), choice) != "skip":
                staged[path] = _copy_aside(root, path)
    try:
        with Op(conn, root, user, "Copy" if copy else "Move") as op:
            for path, parts in items:
                target = dest / path.name
                if path.parent == dest:
                    if not copy:
                        continue
                    act = "both"
                else:
                    act = _clash(target, path.is_dir(), choice)
                if act == "skip":
                    skipped += 1
                    continue
                if act == "both":
                    target = _free(target)
                elif act == "version":
                    op.archive(target)
                if copy:
                    op.add(staged[path], target)
                else:
                    op.move(path, target)
                op.log(op.rel(target), "copied here" if copy else "moved here", "/".join(parts[:-1]))
                done.append(op.rel(target))
    finally:
        for left in staged.values():
            discard(left)
    return {"done": done, "skipped": skipped, "op": op.id}


def delete(conn, root: Path, user, rels: Sequence[str]) -> Dict[str, Any]:
    if not rels:
        raise FilesError("Nothing is selected.")
    admin = user["role"] == "admin"
    found = []
    for rel in dict.fromkeys(rels):
        path, parts = _existing(root, rel)
        if not admin and len(parts) == 3:
            raise FilesError("Only an admin can delete a whole case.", 403)
        if not admin and len(parts) == 4 and path.name == "Note.json":
            raise FilesError("The case note stays with the case.", 403)
        found.append(path)
    found = [p for p in found if not any(p != o and p.is_relative_to(o) for o in found)]
    with Op(conn, root, user, "Delete") as op:
        for path in found:
            op.log(op.rel(path), "deleted")
            op.delete(path)
    return {"count": len(found), "op": op.id}


# ---- The bin -------------------------------------------------------------

def bin_list(conn, user) -> List[Dict[str, Any]]:
    mine = "" if user["role"] == "admin" else " WHERE deleted_by = ?"
    rows = conn.execute("SELECT b.*, u.email FROM bin_items b LEFT JOIN users u ON u.id = b.deleted_by"
                        + mine.replace("deleted_by", "b.deleted_by") + " ORDER BY b.deleted_at DESC, b.id DESC",
                        () if not mine else (user["id"],)).fetchall()
    return [{"token": r["token"], "name": r["name"], "kind": "dir" if r["is_dir"] else "file",
             "where": r["rel"].rpartition("/")[0], "files": r["files"], "size": r["size"],
             "by": who(r["deleted_by"], r["email"], user), "at": r["deleted_at"]} for r in rows]


def _bin_row(conn, user, token: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM bin_items WHERE token = ?", (token or "",)).fetchone()
    if row is None or (user["role"] != "admin" and row["deleted_by"] != user["id"]):
        raise FilesError("That is no longer in the bin.", 404)
    return row


def restore(conn, root: Path, user, tokens: Sequence[str], choice: str = "ask") -> Dict[str, Any]:
    rows = [_bin_row(conn, user, t) for t in dict.fromkeys(tokens)]
    if not rows:
        raise FilesError("Nothing is selected.")
    rows.sort(key=lambda r: r["rel"].count("/"))         # a case before the files deleted from it
    base = root.resolve()
    coming = {r["rel"] for r in rows if r["rel"].count("/") == 2}
    for r in rows:
        case = "/".join(r["rel"].split("/")[:3])
        if r["rel"] != case and case not in coming and not (base / case).is_dir():
            raise FilesError(f"“{r['name']}” was in a case that is no longer there. Restore the case first.", 409)
    clashes = [{"name": r["name"], "dir": bool(r["is_dir"])} for r in rows if (base / r["rel"]).exists()]
    if clashes and choice != "both":
        raise FilesError("Some names have been used again since.", 409, conflicts=clashes)
    done = []
    with Op(conn, root, user, "Restore") as op:
        for r in rows:
            dest = _free(base / r["rel"])
            if r["rel"].count("/") == 2:
                op.needs_admin = True
            op.restore(r["token"], dest)
            op.log(op.rel(dest), "restored")
            done.append(op.rel(dest))
    return {"done": done, "op": op.id}


def purge(conn, root: Path, user, tokens: Optional[Sequence[str]]) -> int:
    """Delete for good: the chosen items, or everything when *tokens* is None."""
    if user["role"] != "admin":
        raise FilesError("Only an admin can delete for good.", 403)
    if tokens is None:
        rows = conn.execute("SELECT * FROM bin_items").fetchall()
    else:
        rows = [_bin_row(conn, user, t) for t in dict.fromkeys(tokens)]
    base = root.resolve()
    for r in rows:
        if not _TOKEN.fullmatch(r["token"]):
            continue
        inside = f"{BIN}/{r['token']}/"
        old = conn.execute("SELECT token FROM file_versions WHERE substr(rel, 1, ?) = ?",
                           (len(inside), inside)).fetchall()
        with conn:
            for table in _FOLLOW[:-1]:          # a chat still says what it had linked
                conn.execute(f"DELETE FROM {table} WHERE substr(rel, 1, ?) = ?", (len(inside), inside))
            conn.execute("DELETE FROM bin_items WHERE id = ?", (r["id"],))
        for area, token in [(BIN, r["token"]), *((VERSIONS, v["token"]) for v in old)]:
            if _TOKEN.fullmatch(token):
                shutil.rmtree(base / area / token, ignore_errors=True)
    return len(rows)


# ---- Uploads -------------------------------------------------------------

def stage(root: Path) -> Path:
    """A fresh hidden path for a file on its way in, on the same disk."""
    area = root.resolve() / BIN / STAGING
    area.mkdir(parents=True, exist_ok=True)
    old = time.time() - 86400
    for left in area.iterdir():     # abandoned by a restart mid-upload
        with suppress(OSError):
            if left.lstat().st_mtime < old:
                discard(left)
    return area / secrets.token_hex(8)


def discard(path: Path) -> None:
    with suppress(OSError):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def _copy_aside(root: Path, source: Path) -> Path:
    out = stage(root)
    if source.is_file():
        shutil.copy2(source, out)
        return out
    out.mkdir()
    for folder, dirs, _ in os.walk(source):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(folder) / d).is_symlink()]
        for d in dirs:
            (out / (Path(folder) / d).relative_to(source)).mkdir()
    for item in tree(source):
        shutil.copy2(item, out / item.relative_to(source))
    return out


def upload_target(root: Path, rel: str, inner: str) -> Tuple[Path, str]:
    """Where a file dropped on folder *rel* goes; *inner* is its path in the drop."""
    folder, parts = destination(root, rel)
    where = place(parts)
    if where == "case" or where == "type":
        raise FilesError("Choose what this is for first.")
    pieces = [clean_name(p) for p in (inner or "").replace("\\", "/").split("/") if p.strip()]
    if not pieces or not all(pieces) or len(pieces) > 12:
        raise FilesError("That file has no usable name.")
    if len(pieces) > 1 and where != "final" and pieces[0] not in STANDARD_SUBDIRS:
        raise FilesError("Folders can only be added inside one of the standard folders.")
    return folder.joinpath(*pieces), "/".join(parts)


def upload_check(root: Path, rel: str, inners: Sequence[str]) -> Dict[str, Any]:
    """Before sending anything: which files are refused and which names are taken."""
    refused, clashes = [], []
    for inner in inners:
        target, _ = upload_target(root, rel, inner)
        why = name_problem(target.name)
        if why:
            refused.append({"name": inner, "why": why})
        elif target.exists():
            clashes.append({"name": inner, "dir": target.is_dir()})
    return {"refused": refused, "conflicts": clashes}


def intake(root: Path, save: Callable[[Path], Any], name: str) -> Path:
    """Write an incoming file aside and check it; the caller places or discards it."""
    why = name_problem(name)
    if why:
        raise FilesError(why, 415)
    tmp = stage(root)
    try:
        save(tmp)
        why = content_problem(tmp, name)
        if why:
            raise FilesError(why, 415)
    except BaseException:
        discard(tmp)
        raise
    return tmp


def receive(conn, root: Path, user, save: Callable[[Path], Any], target: Path, *, choice: str = "ask",
            extend: Optional[int] = None, kind: str = "Upload") -> Dict[str, Any]:
    """Store one file.  It is complete and checked before it can be seen."""
    if choice == "ask" and os.path.lexists(target):
        raise _taken(target)
    tmp = intake(root, save, target.name)
    try:
        same = twin(target.parent, tmp) if choice == "ask" else None
        if same:
            raise FilesError(f"This file is already here as “{same.name}”.", 409, twins=[same.name])
        with Op(conn, root, user, kind, extend=extend) as op:
            result = put(op, tmp, target, choice)
        return {**result, "op": op.id}
    finally:
        discard(tmp)


def _taken(target: Path) -> FilesError:
    return FilesError("There is already a file with that name.", 409,
                      conflicts=[{"name": target.name, "dir": target.is_dir()}])


def put(op: Op, tmp: Path, target: Path, choice: str) -> Dict[str, Any]:
    act = _clash(target, False, choice)
    if act == "ask":
        raise _taken(target)
    if act == "skip":
        return {"rel": None, "skipped": True}
    if act == "both":
        target = _free(target)
    elif act == "version":
        op.archive(target)
    op.add(tmp, target)
    op.log(op.rel(target), "added a new version" if act == "version" else "added")
    return {"rel": op.rel(target), "replaced": act == "version"}


# ---- Previous versions ---------------------------------------------------

def versions(conn, root: Path, user, rel: str) -> List[Dict[str, Any]]:
    path, parts = resolve(root, rel)
    if not path.is_file():
        raise FilesError("That file is no longer there.", 404)
    meta = conn.execute("SELECT m.*, u.email FROM file_meta m LEFT JOIN users u ON u.id = m.added_by"
                        " WHERE m.rel = ?", ("/".join(parts),)).fetchone()
    st = path.stat()
    out = [{"id": None, "size": st.st_size, "mtime": int(st.st_mtime),
            "at": meta["added_at"] if meta else None,
            "by": who(meta["added_by"], meta["email"], user) if meta else ""}]
    for r in conn.execute("SELECT v.*, u.email FROM file_versions v LEFT JOIN users u ON u.id = v.added_by"
                          " WHERE v.rel = ? ORDER BY v.id DESC", ("/".join(parts),)):
        out.append({"id": r["id"], "size": r["size"], "mtime": r["mtime"], "at": r["added_at"],
                    "by": who(r["added_by"], r["email"], user)})
    return out


def version_file(conn, root: Path, version_id: int) -> Tuple[Path, str]:
    row = conn.execute("SELECT * FROM file_versions WHERE id = ?", (version_id,)).fetchone()
    if row is None or row["rel"].startswith(BIN + "/") or not _TOKEN.fullmatch(row["token"]):
        raise FilesError("That version is no longer there.", 404)
    path = root.resolve() / VERSIONS / row["token"] / row["name"]
    if not path.is_file():
        raise FilesError("That version is no longer there.", 404)
    return path, row["name"]


def use_version(conn, root: Path, user, version_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM file_versions WHERE id = ?", (version_id,)).fetchone()
    if row is None or row["rel"].startswith(BIN + "/"):
        raise FilesError("That version is no longer there.", 404)
    path, _ = resolve(root, row["rel"])
    with Op(conn, root, user, "Previous version") as op:
        op.archive(path)
        op.make_current(version_id, path)
        op.log(row["rel"], "went back to an earlier version")
    return {"rel": row["rel"], "op": op.id}


# ---- Close names and merging ---------------------------------------------

def _key(name: str) -> str:
    text = re.sub(r"\(.*?\)", " ", name.lower()).replace("&", " and ")
    words = re.findall(r"[^\W_]+", text)
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words)


def close_names(name: str, others: Iterable[str]) -> List[str]:
    """Those of *others* that look like *name* spelt another way, nearest first."""
    want, scored = _key(name), []
    for other in others:
        if other == name or not want:
            continue
        score = difflib.SequenceMatcher(None, want, _key(other)).ratio()
        if score >= 0.88:
            scored.append((-score, other))
    return [other for _, other in sorted(scored)]


def close_folders(root: Path, rel: str, name: str) -> List[str]:
    """Folders in *rel* that seem to mean *name*, unless *name* itself is there."""
    folder, _ = resolve(root, rel)
    if not folder.is_dir():
        return []
    names = [p.name for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if name in names:
        return []
    fixed = set(STANDARD_SUBDIRS) | set(CASE_FOLDERS)
    return [n for n in close_names(name, names) if n not in fixed]


def merge_plan(root: Path, user, rel: str, name: str) -> Dict[str, Any]:
    """Every file that merging folder *rel* into its neighbour *name* would move."""
    if user["role"] != "admin":
        raise FilesError("Only an admin can merge folders.", 403)
    source, parts = _inside(root, rel)
    if not source.is_dir():
        raise FilesError("Only folders can be merged.")
    if not name or name != clean_name(name) or name in RESERVED:
        raise FilesError("Choose the folder to merge into.")
    target = source.with_name(name)
    if target == source:
        raise FilesError("Choose a different folder.")
    if target.exists() and not target.is_dir():
        raise FilesError("That is a file, not a folder.")
    rows, taken = [], set()
    for item in tree(source):
        inner = item.relative_to(source)
        to, act = target / inner, "move"
        if to.is_file() and to.stat().st_size == item.stat().st_size and _digest(to) == _digest(item):
            act = "same"
        else:
            while to.exists() or to in taken:
                act, to = "both", (_free(to) if to not in taken else _next(to))
            taken.add(to)
        rows.append({"from": inner.as_posix(), "to": to.relative_to(target).as_posix(), "act": act})
    stamp = hashlib.sha256(json.dumps([rel, name, rows, _print(source)]).encode()).hexdigest()
    return {"rows": rows, "exists": target.is_dir(), "stamp": stamp}


def _next(path: Path) -> Path:
    m = re.fullmatch(r"(.*) \((\d+)\)", path.stem)
    stem, n = (m[1], int(m[2]) + 1) if m else (path.stem, 1)
    return _free(path.with_name(f"{stem} ({n}){path.suffix}"))


def merge(conn, root: Path, user, rel: str, name: str, stamp: str) -> Dict[str, Any]:
    plan = merge_plan(root, user, rel, name)
    if plan["stamp"] != stamp:
        raise FilesError("Something changed in that folder. Look at the list again.", 409)
    source, parts = _inside(root, rel)
    target = source.with_name(name)
    with Op(conn, root, user, "Merge") as op:
        op.needs_admin = True
        if not plan["exists"]:
            op.move(source, target)
        else:
            for row in plan["rows"]:
                if row["act"] == "same":
                    continue
                op.move(source / row["from"], target / row["to"])
            op.delete(source)       # emptied, but for exact duplicates
        op.log(op.rel(target), "merged", source.name)
    return {"rel": "/".join(parts[:-1] + (name,)), "op": op.id, "others": same_name(root, parts)}


def same_name(root: Path, parts: Parts) -> List[Dict[str, str]]:
    """Other cases holding a folder of the same name in the same place."""
    if len(parts) != 4:
        return []
    out = []
    for case in cases(root):
        folder = case / parts[3]
        if folder.is_dir() and case.name != parts[2]:
            out.append({"rel": folder.relative_to(root.resolve()).as_posix(), "case": case.name})
    return out


# ---- Looking around ------------------------------------------------------

def cases(root: Path) -> Iterator[Path]:
    for year in sorted(root.resolve().iterdir()):
        if not _YEAR.fullmatch(year.name) or not year.is_dir() or year.is_symlink():
            continue
        for month in sorted(year.iterdir()):
            if month.is_dir() and not month.name.startswith(".") and not month.is_symlink():
                for case in sorted(month.iterdir(), key=lambda p: p.name.lower()):
                    if case.is_dir() and not case.name.startswith(".") and not case.is_symlink():
                        yield case


def who(uid: Optional[int], email: Optional[str], user: Any) -> str:
    if uid is None:
        return ""
    return "me" if uid == user["id"] else (email or "").split("@")[0]


def entry(path: Path, rel: str) -> Dict[str, Any]:
    try:
        st = path.stat()
        size, mtime = st.st_size, int(st.st_mtime)
    except OSError:
        size = mtime = 0
    if path.is_dir():
        return {"name": path.name, "rel": rel, "kind": "dir", "mtime": mtime, "size": None}
    return {"name": path.name, "rel": rel, "kind": "file", "mtime": mtime, "size": size,
            "shown": extension(path.name) in SHOWN_INLINE}


def annotate(conn, user, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add who added each item, its star and whether it has older versions."""
    rels = [i["rel"] for i in items]
    meta, stars, vers = {}, set(), {}
    for at in range(0, len(rels), 400):
        some = rels[at:at + 400]
        marks = ",".join("?" * len(some))
        for r in conn.execute("SELECT m.rel, m.added_by, m.added_at, u.email FROM file_meta m"
                              f" LEFT JOIN users u ON u.id = m.added_by WHERE m.rel IN ({marks})", some):
            meta[r["rel"]] = r
        stars |= {r["rel"] for r in conn.execute(
            f"SELECT rel FROM file_stars WHERE user_id = ? AND rel IN ({marks})", (user["id"], *some))}
        vers.update({r["rel"]: r["n"] for r in conn.execute(
            f"SELECT rel, COUNT(*) n FROM file_versions WHERE rel IN ({marks}) GROUP BY rel", some)})
    for i in items:
        m = meta.get(i["rel"])
        i["by"] = who(m["added_by"], m["email"], user) if m else ""
        i["added_at"] = m["added_at"] if m else None
        i["star"] = i["rel"] in stars
        i["versions"] = vers.get(i["rel"], 0)
    return items


def listing(conn, root: Path, user, rel: str) -> Dict[str, Any]:
    folder, parts = resolve(root, rel, firm=True)
    where = place(parts)
    dirs, files = [], []
    ghost = False
    if folder.is_dir():
        for item in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if item.name.startswith(".") or item.is_symlink():
                continue
            if not parts and not (item.is_dir() and _YEAR.fullmatch(item.name)):
                continue
            (dirs if item.is_dir() else files).append(entry(item, "/".join(parts + (item.name,))))
    else:
        destination(root, rel)      # raises unless it is a folder made on first use
        ghost = True
    have = {d["name"].lower() for d in dirs}
    offer = {"type": STANDARD_SUBDIRS, "sub": STANDARD_SUBDIRS, "case": CASE_FOLDERS[:3]}.get(where, ())
    annotate(conn, user, dirs + files)
    return {
        "path": "/".join(parts), "depth": len(parts), "place": where, "ghost": ghost,
        "crumbs": [{"name": FIRM_FOLDERS.get(p, p) if i == 0 else p, "rel": "/".join(parts[:i + 1])}
                   for i, p in enumerate(parts)],
        "dirs": dirs, "files": files,
        "ghosts": sorted(n for n in offer if n.lower() not in have),
    }


def _found(root: Path, path: Path) -> Dict[str, Any]:
    rel = path.relative_to(root.resolve()).as_posix()
    return {**entry(path, rel), "where": rel.rpartition("/")[0]}


def search(conn, root: Path, user, text: str, limit: int = 300) -> Dict[str, Any]:
    """Files, folders and cases whose own name, or case, has every word typed."""
    words = text.lower().split()
    if not words:
        return {"items": [], "more": False}
    hits: List[Tuple[int, Dict[str, Any]]] = []
    for case in cases(root):
        case_name = case.name.lower()
        if all(w in case_name for w in words):
            hits.append((0, _found(root, case)))
        for folder, dirs, names in os.walk(case):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in [*dirs, *sorted(names)]:
                low = name.lower()
                if name.startswith(".") or not any(w in low for w in words):
                    continue
                if all(w in low or w in case_name for w in words):
                    path = Path(folder) / name
                    if not path.is_symlink():
                        hits.append((1 if all(w in low for w in words) else 2, _found(root, path)))
    hits.sort(key=lambda h: (h[0], -h[1]["mtime"]))
    items = [h[1] for h in hits]
    return {"items": annotate(conn, user, items[:limit]), "more": len(items) > limit}


def recent(conn, root: Path, user, limit: int = 100, only: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The newest files of every case, or of the one case *only*."""
    added = {r["rel"]: r["at"] for r in conn.execute(
        "SELECT rel, CAST(strftime('%s', added_at) AS INTEGER) at FROM file_meta")}
    base = root.resolve()
    files = []
    for case in [only.resolve()] if only else cases(root):
        for item in tree(case):
            if item.parent == case and item.name == "Note.json":
                continue
            with suppress(OSError):
                rel = item.relative_to(base).as_posix()
                files.append((max(item.stat().st_mtime, added.get(rel) or 0), item))
    files.sort(key=lambda f: -f[0])
    return annotate(conn, user, [{**_found(root, p), "mtime": int(at)} for at, p in files[:limit]])


def starred(conn, root: Path, user) -> List[Dict[str, Any]]:
    out = []
    for r in conn.execute("SELECT rel FROM file_stars WHERE user_id = ? ORDER BY rel", (user["id"],)):
        with suppress(FilesError):
            path, _ = resolve(root, r["rel"])
            if path.exists():
                out.append(_found(root, path))
    return annotate(conn, user, out)


def set_star(conn, root: Path, user, rels: Sequence[str], on: bool) -> None:
    with conn:
        for rel in rels:
            path, parts = resolve(root, rel)
            if on and path.exists() and parts:
                conn.execute("INSERT OR IGNORE INTO file_stars (user_id, rel) VALUES (?, ?)",
                             (user["id"], "/".join(parts)))
            elif not on:
                conn.execute("DELETE FROM file_stars WHERE user_id = ? AND rel = ?",
                             (user["id"], "/".join(parts)))


def details(conn, root: Path, user, rel: str) -> Dict[str, Any]:
    path, parts = resolve(root, rel, firm=True)
    if not path.exists():
        raise FilesError("That is no longer there.", 404)
    rel = "/".join(parts)
    count, size = measure(path)
    info = annotate(conn, user, [entry(path, rel)])[0]
    log = conn.execute(
        "SELECT a.*, u.email FROM file_activity a LEFT JOIN users u ON u.id = a.user_id"
        " WHERE a.rel = ? OR (? AND substr(a.rel, 1, ?) = ?) ORDER BY a.id DESC LIMIT 30",
        (rel, int(path.is_dir()), len(rel) + 1, rel + "/")).fetchall()
    info.update(files=count, size=size, where="/".join(parts[:-1]), activity=[
        {"name": r["rel"].rpartition("/")[2], "action": r["action"], "detail": r["detail"],
         "by": who(r["user_id"], r["email"], user) or "someone", "at": r["at"]} for r in log])
    return info


def overview(conn, root: Path, user) -> Dict[str, Any]:
    base = root.resolve()
    disk = shutil.disk_usage(base)
    mine, args = ("", ()) if user["role"] == "admin" else (" WHERE deleted_by = ?", (user["id"],))
    row = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(size), 0) size FROM bin_items" + mine, args).fetchone()
    return {
        "years": sorted((p.name for p in base.iterdir() if p.is_dir() and _YEAR.fullmatch(p.name)), reverse=True),
        "firm": [{"rel": k, "name": v} for k, v in FIRM_FOLDERS.items() if (base / k).is_dir()],
        "used": sum(measure(c)[1] for c in cases(root)), "free": disk.free, "total": disk.total,
        "bin": {"count": row["n"], "size": row["size"]},
    }


# ---- Downloads -----------------------------------------------------------
_PACKED = frozenset({"pdf", "png", "jpg", "jpeg", "gif", "webp", "heic", "docx", "xlsx", "pptx", "odt",
                     "mp3", "aac", "m4a", "ogg", "opus", "flac", "mp4", "m4v", "mov", "webm", "mkv", "avi", "3gp"})


class _Pipe:
    """Collects what zipfile writes so it can be handed on in pieces."""

    def __init__(self) -> None:
        self.parts: List[bytes] = []

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out, self.parts = b"".join(self.parts), []
        return out


def zip_members(root: Path, rels: Sequence[str]) -> Tuple[str, List[Tuple[Path, str]]]:
    """(name for the archive, [(file, its path inside)]) for exactly *rels*."""
    chosen = []
    for rel in dict.fromkeys(rels):
        path, parts = resolve(root, rel, firm=True)
        if len(parts) < 3 and not is_firm(parts):
            raise FilesError("Choose a case, or something inside one.")
        if not path.exists():
            raise FilesError(f"“{path.name}” is no longer there.", 404)
        chosen.append(path)
    if not chosen:
        raise FilesError("Nothing is selected.")
    chosen = [p for p in chosen if not any(p != o and p.is_relative_to(o) for o in chosen)]
    members, used = [], set()
    for path in chosen:
        top = path.name             # two picks from different folders may share a name
        n = 1
        while top.lower() in used:
            top = f"{path.stem} ({n}){path.suffix}" if path.is_file() else f"{path.name} ({n})"
            n += 1
        used.add(top.lower())
        for item in tree(path):
            inner = item.relative_to(path).as_posix()
            members.append((item, top if inner == "." else f"{top}/{inner}"))
    if not members:
        raise FilesError("There are no files in it.")
    name = chosen[0].name if len(chosen) == 1 and chosen[0].is_dir() else chosen[0].parent.name
    return name, members


def zip_stream(members: Sequence[Tuple[Path, str]]) -> Iterator[bytes]:
    """The archive, piece by piece, so its size does not matter."""
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, "w", allowZip64=True) as zf:
        for path, name in members:
            try:
                src = path.open("rb")
            except OSError:
                continue            # deleted since the list was made
            with src:
                st = os.fstat(src.fileno())
                info = zipfile.ZipInfo(name, max(time.localtime(st.st_mtime)[:6], (1980, 1, 1, 0, 0, 0)))
                info.compress_type = zipfile.ZIP_STORED if extension(name) in _PACKED else zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                with zf.open(info, "w", force_zip64=st.st_size > 2**31 - 1) as out:
                    while block := src.read(256 * 1024):
                        out.write(block)
                        yield pipe.take()
            yield pipe.take()
    yield pipe.take()
