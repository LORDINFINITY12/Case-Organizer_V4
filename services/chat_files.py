"""Files, photos and voice messages sent in the chat.

They are kept in one hidden folder of the store, under a random name and with
no file type, so nothing there can be guessed, listed or opened by any other
page: services/files.py refuses the folder by name.  What a file was called,
who sent it and in which message is only in the database.

A file is checked like every other upload (its type, and that the contents are
really of that type) and is kept exactly as it was sent, since a photo can be
evidence.  It can be opened by whoever can read the message it is in, asked
again every time.  When the message is deleted the file is gone from the disk.

A photo can be sent to be viewed once.  Nobody can fetch it like other files,
not even its sender: it is handed out by open_once(), one time to each person,
and leaves the disk when everybody has seen it, or after ONCE_DAYS.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from services import files
from services.files import FilesError

LARGEST = 50 * 1024 * 1024          # one file; bigger ones belong in the case, and are linked
MOST = 10                           # files in one message
ONCE_DAYS = 14                      # an unopened photo to be viewed once is kept this long
_WAITING = 30                       # sent up by one person and not yet in a message
_PICTURES = frozenset({"png", "jpg", "jpeg", "gif", "webp"})
_SOUNDS = frozenset({"mp3", "aac", "wav", "ogg", "opus", "flac", "m4a"})
_FILMS = frozenset({"mp4", "m4v", "mov", "webm"})
_swept = 0.0


def place(root: Path, token: str = "") -> Path:
    return root.resolve() / files.CHAT / token


def _picture_size(path: Path) -> tuple:
    """(width, height) as it is looked at, so the page keeps room for it."""
    from PIL import Image

    try:
        with Image.open(path, formats=files.PICTURES) as im:
            w, h = im.size
            return (h, w) if im.getexif().get(274, 1) >= 5 else (w, h)       # held sideways
    except Exception:               # damaged, or too large to be a photo: shown as a plain file
        return None, None


def receive(conn: sqlite3.Connection, root: Path, me: Mapping[str, Any], save: Callable[[Path], Any], name: str,
            seconds: Optional[float] = None) -> Dict[str, Any]:
    """Take in one file.  Only its sender can see it until it is in a message."""
    sweep(conn, root)
    if conn.execute("SELECT COUNT(*) n FROM chat_files WHERE user_id = ? AND message_id IS NULL", (me["id"],)).fetchone()["n"] >= _WAITING:
        raise FilesError("Send the files you have already added first.", 429)
    name = files.clean_name(name)
    tmp = files.intake(root, save, name)
    try:
        size = tmp.stat().st_size
        if size > LARGEST:
            raise FilesError(too_big(), 413)
        ext = files.extension(name)
        w, h = _picture_size(tmp) if ext in _PICTURES else (None, None)
        token = secrets.token_hex(16)
        place(root).mkdir(mode=0o700, exist_ok=True)
        os.replace(tmp, place(root, token))
        try:
            with suppress(OSError):
                place(root, token).chmod(0o600)
            row_id = conn.execute(
                "INSERT INTO chat_files (token, user_id, name, size, width, height, seconds) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (token, me["id"], name, size, w, h, seconds)).lastrowid
        except BaseException:
            files.discard(place(root, token))
            raise
    finally:
        files.discard(tmp)
    return shown(conn.execute("SELECT * FROM chat_files WHERE id = ?", (row_id,)).fetchone())


def too_big() -> str:
    return (f"That is over {LARGEST // (1024 * 1024)} MB. Put it in the case on the Files page, and link it here.")


def shown(row: Mapping[str, Any]) -> Dict[str, Any]:
    if row["once"]:                     # not even its name or shape is told
        return {"id": row["id"], "name": "Photo", "kind": "once"}
    ext = files.extension(row["name"])
    kind = ("voice" if row["seconds"] is not None else "picture" if ext in _PICTURES and row["width"]
            else "sound" if ext in _SOUNDS else "film" if ext in _FILMS else "file")
    return {"id": row["id"], "name": row["name"], "size": row["size"], "kind": kind,
            "width": row["width"], "height": row["height"], "seconds": row["seconds"]}


def attach(conn: sqlite3.Connection, me: Mapping[str, Any], message_id: int, ids: Sequence[int], once: bool = False) -> None:
    """Put the files in the message; with *once*, its photos can be viewed once."""
    for nth, i in enumerate(ids):
        if not conn.execute("UPDATE chat_files SET message_id = ?, place = ? WHERE id = ? AND user_id = ? AND message_id IS NULL",
                            (message_id, nth, i, me["id"])).rowcount:
            raise FilesError("One of the files is no longer there. Add it again.", 404)
    if once and not conn.execute("UPDATE chat_files SET once = 1 WHERE message_id = ? AND width IS NOT NULL", (message_id,)).rowcount:
        raise FilesError("Only photos can be sent to be viewed once.")


def of(conn: sqlite3.Connection, message_ids: Sequence[int], me: Optional[Mapping[str, Any]] = None) -> Dict[int, List[Dict[str, Any]]]:
    """The files of these messages, as *me* sees them."""
    found: Dict[int, List[Dict[str, Any]]] = {}
    marks = ",".join("?" * len(message_ids))
    for r in conn.execute(f"SELECT * FROM chat_files WHERE message_id IN ({marks}) ORDER BY place, id", list(message_ids)):
        f = shown(r)
        if r["once"] and me:
            f.update(_seen_by(conn, r, me))
        found.setdefault(r["message_id"], []).append(f)
    return found


# Those a photo was sent to: in the chat since before it, and still there.
_SENT_TO = ("SELECT me.user_id FROM chat_files f JOIN chat_messages m ON m.id = f.message_id JOIN chat_members me ON me.chat_id = m.chat_id"
            " JOIN users u ON u.id = me.user_id AND u.is_active = 1"
            " WHERE f.id = ? AND me.user_id IS NOT m.user_id AND me.from_id < m.id")


def _seen_by(conn: sqlite3.Connection, row: Mapping[str, Any], me: Mapping[str, Any]) -> Dict[str, Any]:
    seen = {r["user_id"] for r in conn.execute("SELECT user_id FROM chat_opened WHERE file_id = ?", (row["id"],))}
    if row["user_id"] != me["id"]:
        return {"opened": me["id"] in seen, "gone": bool(row["gone"])}
    to = {r["user_id"] for r in conn.execute(_SENT_TO, (row["id"],))} | seen
    return {"seen": len(seen), "to": len(to), "gone": bool(row["gone"])}


def open_once(conn: sqlite3.Connection, root: Path, me: Mapping[str, Any], file_id: int) -> tuple:
    """(the photo, its name, what to erase once this is saved).  The one time this person gets it."""
    row = conn.execute(
        "SELECT f.* FROM chat_files f JOIN chat_messages m ON m.id = f.message_id AND m.deleted = 0"
        " JOIN chat_members me ON me.chat_id = m.chat_id AND me.user_id = ? AND me.from_id < m.id WHERE f.id = ? AND f.once = 1",
        (me["id"], file_id)).fetchone()
    if row is None or row["user_id"] == me["id"]:
        raise FilesError("That photo is not there.", 404)
    try:                                # said first: of two at the same moment, one gets it
        conn.execute("INSERT INTO chat_opened (file_id, user_id) VALUES (?, ?)", (file_id, me["id"]))
    except sqlite3.IntegrityError:
        raise FilesError("You have already viewed this photo.", 410) from None
    try:
        data = place(root, row["token"]).read_bytes()
    except OSError:
        raise FilesError("This photo is no longer there.", 410) from None
    left = conn.execute(f"SELECT 1 FROM ({_SENT_TO}) WHERE user_id NOT IN (SELECT user_id FROM chat_opened WHERE file_id = ?)",
                        (file_id, file_id)).fetchone()
    if left:
        return data, row["name"], []
    conn.execute("UPDATE chat_files SET gone = 1 WHERE id = ?", (file_id,))
    return data, row["name"], [row["token"]]


def find(conn: sqlite3.Connection, me: Mapping[str, Any], file_id: int) -> sqlite3.Row:
    """The file, if this person can read the message it is in.  Not one to be viewed once."""
    row = conn.execute(
        "SELECT f.* FROM chat_files f LEFT JOIN chat_messages m ON m.id = f.message_id"
        " LEFT JOIN chat_members me ON me.chat_id = m.chat_id AND me.user_id = :me WHERE f.id = :id AND f.once = 0 AND"
        " ((f.message_id IS NULL AND f.user_id = :me) OR (m.deleted = 0 AND m.id > me.from_id))",
        {"me": me["id"], "id": file_id}).fetchone()
    if row is None:
        raise FilesError("That file is not there.", 404)
    return row


def take_out(conn: sqlite3.Connection, message_id: int) -> List[str]:
    """Forget the files of a message; the caller erases them once that is saved."""
    tokens = [r["token"] for r in conn.execute("SELECT token FROM chat_files WHERE message_id = ?", (message_id,))]
    conn.execute("DELETE FROM chat_files WHERE message_id = ?", (message_id,))
    return tokens


def drop(conn: sqlite3.Connection, me: Mapping[str, Any], file_id: int) -> List[str]:
    """Taken out again before the message was sent."""
    row = conn.execute("SELECT token FROM chat_files WHERE id = ? AND user_id = ? AND message_id IS NULL", (file_id, me["id"])).fetchone()
    if row is None:
        raise FilesError("That file is not there.", 404)
    conn.execute("DELETE FROM chat_files WHERE id = ?", (file_id,))
    return [row["token"]]


def erase(root: Path, tokens: Iterable[str]) -> None:
    for token in tokens:
        files.discard(place(root, token))
        for small in place(root).glob(f"{token}_w*.png"):       # its small picture
            files.discard(small)


def sweep(conn: sqlite3.Connection, root: Path, *, now: bool = False) -> None:
    """Once an hour, or *now*: files never sent, those no message has any more,
    and photos to be viewed once that nobody opened in time."""
    global _swept
    if not now and time.monotonic() - _swept < 3600 and _swept:
        return
    _swept = time.monotonic()
    conn.execute("DELETE FROM chat_files WHERE message_id IS NULL AND created_at < datetime('now', '-1 day')")
    conn.execute("UPDATE chat_files SET gone = 1 WHERE once = 1 AND created_at < datetime('now', ?)", (f"-{ONCE_DAYS} day",))
    conn.commit()
    area = place(root)
    if not area.is_dir():
        return
    kept = {r["token"] for r in conn.execute("SELECT token FROM chat_files WHERE gone = 0")}
    for path in list(area.iterdir()):
        with suppress(OSError):         # one coming in this minute is not in the database yet
            if path.name.split("_")[0] not in kept and path.stat().st_mtime < time.time() - 60:
                files.discard(path)
