"""Messages between the people of the office.

A chat is *direct* (two people), a *group*, or *notices*: what the calendar
reminds one person of, which nobody can answer.  Only its members can read a
chat, admins included.  Someone added to a group reads it from then on.

A message can carry links to a case, a hearing or a file.  They follow what
they point to when it is renamed or moved (see services/files.py).  Files
sent in the chat itself are in services/chat_files.py.  A message can answer
another, and can be made a to-do: a deadline of a case, in the calendar.

Every change to a message takes the next number of one counter, ``rev``, so a
screen asks for "everything after 812" and misses nothing.

Every function takes an open connection and leaves committing to the caller.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from services import calendar_events as cal
from services import chat_files, files
from services.court import is_date, tidy
from services.db import SYSTEM_USER_EMAIL

LONGEST = 10_000                # characters in one message
MOST_LINKS = 10
PAGE = 60                       # messages loaded at a time
NOTICES = "Case Organizer"      # who the calendar's reminders come from
GONE = "Former User"
_NAME = "COALESCE(NULLIF(u.display_name, ''), u.email)"
_MINE = "JOIN chat_members me ON me.chat_id = m.chat_id AND me.user_id = :me AND m.id > me.from_id"
_NEW = "m.id > me.read_id AND m.kind = 'text' AND m.deleted = 0 AND m.user_id IS NOT :me"


class ChatError(ValueError):
    """Something the person can put right; the message is shown to them."""

    def __init__(self, msg: str, status: int = 400) -> None:
        super().__init__(msg)
        self.status = status


# ---- People ----------------------------------------------------------------

def people(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Everyone who can be written to."""
    return [dict(r) for r in conn.execute(
        f"SELECT u.id, {_NAME} name, u.email, u.role FROM users u WHERE u.is_active = 1 AND u.email != ?"
        " ORDER BY name COLLATE NOCASE", (SYSTEM_USER_EMAIL,))]


def name_of(conn: sqlite3.Connection, user_id: Optional[int]) -> str:
    row = conn.execute(f"SELECT {_NAME} name FROM users u WHERE u.id = ?", (user_id,)).fetchone()
    return row["name"] if row else GONE


# ---- Chats -----------------------------------------------------------------

def _member(conn: sqlite3.Connection, chat_id: Any, me: Mapping[str, Any]) -> sqlite3.Row:
    row = conn.execute("SELECT c.*, m.read_id, m.from_id FROM chats c JOIN chat_members m ON m.chat_id = c.id"
                       " WHERE c.id = ? AND m.user_id = ?", (chat_id, me["id"])).fetchone()
    if row is None:
        raise ChatError("That chat is not there.", 404)
    return row


def _direct(conn: sqlite3.Connection, a: int, b: int) -> int:
    """The chat of two people, made the first time one writes to the other."""
    key = f"{min(a, b)}:{max(a, b)}"
    conn.execute("INSERT OR IGNORE INTO chats (kind, pair) VALUES ('direct', ?)", (key,))
    chat_id = conn.execute("SELECT id FROM chats WHERE pair = ?", (key,)).fetchone()["id"]
    conn.executemany("INSERT OR IGNORE INTO chat_members (chat_id, user_id) VALUES (?, ?)", [(chat_id, a), (chat_id, b)])
    return chat_id


def _notices(conn: sqlite3.Connection, user_id: int) -> int:
    conn.execute("INSERT OR IGNORE INTO chats (kind, pair) VALUES ('notices', ?)", (f"notices:{user_id}",))
    chat_id = conn.execute("SELECT id FROM chats WHERE pair = ?", (f"notices:{user_id}",)).fetchone()["id"]
    conn.execute("INSERT OR IGNORE INTO chat_members (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
    return chat_id


def chats(conn: sqlite3.Connection, me: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """This person's chats, the latest first."""
    members: Dict[int, List[Dict[str, Any]]] = {}
    for r in conn.execute(
            f"SELECT m.chat_id, u.id, {_NAME} name, u.is_active, m.read_id FROM chat_members m JOIN users u ON u.id = m.user_id"
            " WHERE m.chat_id IN (SELECT chat_id FROM chat_members WHERE user_id = ?) ORDER BY name COLLATE NOCASE", (me["id"],)):
        members.setdefault(r["chat_id"], []).append(
            {"id": r["id"], "name": r["name"], "active": bool(r["is_active"]), "read": r["read_id"]})
    found = []
    for c in conn.execute(
            "SELECT c.*, me.from_id, me.read_id,"
            f" (SELECT COUNT(*) FROM chat_messages m WHERE m.chat_id = c.id AND m.id > me.from_id AND {_NEW}) unread,"
            " (SELECT MAX(m.id) FROM chat_messages m WHERE m.chat_id = c.id AND m.id > me.from_id) last_id"
            " FROM chats c JOIN chat_members me ON me.chat_id = c.id AND me.user_id = :me", {"me": me["id"]}).fetchall():
        others = [p for p in members[c["id"]] if p["id"] != me["id"]]
        last = conn.execute(f"SELECT m.*, {_NAME} name FROM chat_messages m LEFT JOIN users u ON u.id = m.user_id"
                            " WHERE m.id = ?", (c["last_id"],)).fetchone()
        if c["kind"] == "direct":
            name = others[0]["name"] if others else c["name"] or GONE
        else:
            name = c["name"] or NOTICES
        found.append({
            "id": c["id"], "kind": c["kind"], "name": name, "people": others, "unread": c["unread"], "read": c["read_id"],
            "can_write": any(p["active"] for p in others) if c["kind"] == "direct" else c["kind"] == "group",
            "last": last and {
                "id": last["id"], "at": last["created_at"], "mine": last["user_id"] == me["id"], "kind": last["kind"],
                "by": last["name"] or last["by_name"] or GONE,
                "text": "Message deleted" if last["deleted"] else last["body"][:120] or _linked(conn, last["id"])},
            "since": c["created_at"],
        })
    return sorted(found, key=lambda c: (c["last"] or {}).get("at") or c["since"], reverse=True)


def _linked(conn: sqlite3.Connection, message_id: int) -> str:
    """What a message without words is called."""
    row = conn.execute("SELECT label FROM chat_links WHERE message_id = ? ORDER BY id", (message_id,)).fetchone()
    if row:
        return row["label"]
    return "".join({"voice": "Voice message", "picture": "Photo", "once": "Photo"}.get(f["kind"], f["name"])
                   for f in chat_files.of(conn, [message_id]).get(message_id, [])[:1])


def _group_people(conn: sqlite3.Connection, given: Any) -> List[int]:
    if not isinstance(given, list) or not all(type(i) is int for i in given):
        raise ChatError("Choose who is in the group.")
    known = {p["id"] for p in people(conn)}
    if not set(given) <= known:
        raise ChatError("One of them no longer has an account.")
    return list(dict.fromkeys(given))


def _group_name(value: Any) -> str:
    name = tidy(value, 80)
    if not name:
        raise ChatError("Give the group a name.")
    return name


def _staff(me: Mapping[str, Any]) -> None:
    if me["role"] == "intern":
        raise ChatError("Interns cannot make or change groups.", 403)


def new_group(conn: sqlite3.Connection, me: Mapping[str, Any], name: Any, who: Any) -> int:
    _staff(me)
    name, ids = _group_name(name), [i for i in _group_people(conn, who) if i != me["id"]]
    if not ids:
        raise ChatError("Choose who is in the group.")
    chat_id = conn.execute("INSERT INTO chats (kind, name, created_by) VALUES ('group', ?, ?)", (name, me["id"])).lastrowid
    conn.executemany("INSERT INTO chat_members (chat_id, user_id) VALUES (?, ?)", [(chat_id, i) for i in (me["id"], *ids)])
    _note(conn, chat_id, me, "made the group")
    return chat_id


def edit_group(conn: sqlite3.Connection, me: Mapping[str, Any], chat_id: int, name: Any, who: Any) -> None:
    """Rename a group and set who is in it.  Its own member always stays."""
    _staff(me)
    chat = _member(conn, chat_id, me)
    if chat["kind"] != "group":
        raise ChatError("That is not a group.")
    name = _group_name(name)
    now = {r["user_id"] for r in conn.execute("SELECT user_id FROM chat_members WHERE chat_id = ?", (chat_id,))}
    active = {p["id"] for p in people(conn)}
    wanted = {*_group_people(conn, who), me["id"], *(now - active)}         # a closed account is not on the list to tick
    if name != chat["name"]:
        conn.execute("UPDATE chats SET name = ? WHERE id = ?", (name, chat_id))
        _note(conn, chat_id, me, f"named the group “{name}”")
    for gone in sorted(now - wanted):
        _note(conn, chat_id, me, f"removed {name_of(conn, gone)}")
        conn.execute("DELETE FROM chat_members WHERE chat_id = ? AND user_id = ?", (chat_id, gone))
    for new in sorted(wanted - now):
        here = conn.execute("SELECT COALESCE(MAX(id), 0) n FROM chat_messages").fetchone()["n"]
        conn.execute("INSERT INTO chat_members (chat_id, user_id, from_id, read_id) VALUES (?, ?, ?, ?)", (chat_id, new, here, here))
        _note(conn, chat_id, me, f"added {name_of(conn, new)}")


def leave(conn: sqlite3.Connection, me: Mapping[str, Any], chat_id: int) -> None:
    if _member(conn, chat_id, me)["kind"] != "group":
        raise ChatError("Only a group can be left.")
    _note(conn, chat_id, me, "left the group")
    conn.execute("DELETE FROM chat_members WHERE chat_id = ? AND user_id = ?", (chat_id, me["id"]))
    _tidy_away(conn)


def _tidy_away(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM chats WHERE id NOT IN (SELECT chat_id FROM chat_members)")


def before_user_deleted(conn: sqlite3.Connection, user_id: int) -> None:
    """Others keep what they were told, under the name it was said by."""
    name = name_of(conn, user_id)
    conn.execute("UPDATE chat_messages SET by_name = ? WHERE user_id = ?", (name, user_id))
    conn.execute("UPDATE chats SET name = ? WHERE kind = 'direct' AND id IN"
                 " (SELECT chat_id FROM chat_members WHERE user_id = ?)", (name, user_id))
    conn.execute("DELETE FROM chat_members WHERE user_id = ?", (user_id,))
    _tidy_away(conn)


# ---- Messages --------------------------------------------------------------

def rev(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT value FROM app_meta WHERE key = 'chat_rev'").fetchone()["value"])


def _next_rev(conn: sqlite3.Connection) -> int:
    conn.execute("UPDATE app_meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'chat_rev'")
    return rev(conn)


def _add(conn: sqlite3.Connection, chat_id: int, user_id: Optional[int], body: str, *, kind: str = "text", by: str = "") -> int:
    n = _next_rev(conn)             # first: it takes the write lock, so numbers and ids go up together
    return conn.execute("INSERT INTO chat_messages (chat_id, user_id, by_name, kind, body, rev) VALUES (?, ?, ?, ?, ?, ?)",
                        (chat_id, user_id, by, kind, body, n)).lastrowid


def _note(conn: sqlite3.Connection, chat_id: int, me: Mapping[str, Any], text: str) -> None:
    """A line about the group itself: "Asha Verma added Ravi Kumar"."""
    _add(conn, chat_id, me["id"], text, kind="note")


def _body(value: Any) -> str:
    if value is not None and not isinstance(value, str):
        raise ChatError("A message is plain text.")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", (value or "").replace("\r\n", "\n").replace("\r", "\n"))
    text = text.encode("utf-8", "ignore").decode("utf-8").strip()
    if len(text) > LONGEST:
        raise ChatError(f"That is too long for one message. The most is {LONGEST:,} letters.")
    return text


def send(conn: sqlite3.Connection, me: Mapping[str, Any], *, chat_id: Any = None, to: Any = None,
         body: Any = "", links: Sequence[Mapping[str, Any]] = (), sent: Any = None, reply_to: Any = None,
         once: Any = False) -> Dict[str, Any]:
    """Write in a chat, or to a person.  *links* have been checked by the caller:
    each has "kind", "rel", "label", and "event_id" for a hearing.  *sent* are
    files taken in by chat_files.receive(); *reply_to* is a message of this chat;
    with *once* the photos can be viewed one time."""
    text, sent = _body(body), sent or []
    if not isinstance(sent, list) or len(sent) > chat_files.MOST or not all(type(i) is int for i in sent):
        raise ChatError(f"A message can have up to {chat_files.MOST} files.")
    if type(once) is not bool:
        raise ChatError("Say whether the photos can be viewed once.")
    if not text and not links and not sent:
        raise ChatError("Write a message first.")
    if (chat_id is None) == (to is None) or (to is None and type(chat_id) is not int):
        raise ChatError("Choose who to write to.")
    if to is not None:
        if to == me["id"]:
            raise ChatError("You cannot write to yourself.")
        if type(to) is not int or to not in {p["id"] for p in people(conn)}:
            raise ChatError("That person does not have an account here.", 404)
        chat_id = _direct(conn, me["id"], to)
    else:
        chat = _member(conn, chat_id, me)
        if chat["kind"] == "notices":
            raise ChatError("Reminders cannot be answered.")
        if chat["kind"] == "direct" and not conn.execute(
                "SELECT 1 FROM chat_members m JOIN users u ON u.id = m.user_id WHERE m.chat_id = ? AND u.id != ? AND u.is_active = 1",
                (chat_id, me["id"])).fetchone():
            raise ChatError("This person no longer has an account.")
    if reply_to is not None and (type(reply_to) is not int or _seen(conn, me, reply_to)["chat_id"] != chat_id):
        raise ChatError("That message is not in this chat.")
    message_id = _add(conn, chat_id, me["id"], text)
    if reply_to is not None:
        conn.execute("UPDATE chat_messages SET reply_to = ? WHERE id = ?", (reply_to, message_id))
    _link(conn, message_id, links)
    chat_files.attach(conn, me, message_id, sent, once)
    mark_read(conn, me, chat_id, message_id)
    return {"chat": chat_id, "message": _shown(conn, me, "m.id = :id", {"id": message_id})[0]}


def notify(conn: sqlite3.Connection, user_id: int, body: str, links: Sequence[Mapping[str, Any]] = ()) -> int:
    """A reminder, in the person's own notices."""
    message_id = _add(conn, _notices(conn, user_id), None, _body(body), by=NOTICES)
    _link(conn, message_id, links)
    return message_id


def check_links(conn: sqlite3.Connection, root: Path, me: Mapping[str, Any], given: Any) -> List[Dict[str, Any]]:
    """What someone wants to link, if it is there and they may open it."""
    if given in (None, []):
        return []
    if not isinstance(given, list) or len(given) > MOST_LINKS or not all(isinstance(k, dict) for k in given):
        raise ChatError(f"A message can have up to {MOST_LINKS} links.")
    if me["role"] == "intern":
        raise ChatError("Interns cannot link cases or files.", 403)
    found = []
    for k in given:
        kind = k.get("kind")
        if kind == "hearing":
            event = _hearing(conn, k.get("event_id") if type(k.get("event_id")) is int else None)
            if event is None:
                raise ChatError("That hearing is no longer there.", 404)
            found.append({"kind": kind, "rel": event["rel"], "event_id": event["id"], "label": event["case_name"]})
            continue
        if kind not in {"case", "file"} or not isinstance(k.get("rel"), str):
            raise ChatError("Link a case, a hearing or a file.")
        path, parts = files.resolve(root, k["rel"])
        if kind == "case" and (len(parts) != 3 or not path.is_dir()):
            raise ChatError("That case is no longer there.", 404)
        if kind == "file" and (len(parts) < 4 or not path.is_file()):
            raise ChatError("That file is no longer there.", 404)
        found.append({"kind": kind, "rel": "/".join(parts), "label": path.name})
    return found


def _hearing(conn: sqlite3.Connection, event_id: Optional[int]) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT id, title, event_type, event_date, item_no, court_room, case_year, case_month, case_name FROM case_events"
                       " WHERE id = ?", (event_id,)).fetchone()
    if row is None or not all((row["case_year"], row["case_month"], row["case_name"])):
        return None
    return {**dict(row), "rel": "/".join((row["case_year"], row["case_month"], row["case_name"]))}


def with_links(conn: sqlite3.Connection, root: Path, found: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add to each link what it is called now, or that it is "gone"."""
    for k in (k for m in found for k in m["links"]):
        event = None
        if k["kind"] == "hearing":
            event = _hearing(conn, k["event_id"])
            k["rel"] = event["rel"] if event else ""
        try:
            path, parts = files.resolve(root, k["rel"])
            there = len(parts) > 2 and (path.is_file() if k["kind"] == "file" else path.is_dir())
        except files.FilesError:                # in the bin, or never was
            there = False
        k["gone"] = not there
        if there:
            k.update(label=parts[-1] if k["kind"] == "file" else parts[2], year=parts[0], month=parts[1], case=parts[2])
        if event:
            k.update({f: event[f] for f in ("event_date", "event_type", "title", "item_no", "court_room")})
    return found


def _link(conn: sqlite3.Connection, message_id: int, links: Iterable[Mapping[str, Any]]) -> None:
    conn.executemany("INSERT INTO chat_links (message_id, kind, rel, event_id, label) VALUES (?, ?, ?, ?, ?)",
                     [(message_id, k["kind"], k["rel"], k.get("event_id"), k["label"]) for k in links])


def _seen(conn: sqlite3.Connection, me: Mapping[str, Any], message_id: int) -> sqlite3.Row:
    """A message this person can read, that is still there."""
    row = conn.execute("SELECT m.*, c.kind chat_kind FROM chat_messages m JOIN chats c ON c.id = m.chat_id"
                       " JOIN chat_members me ON me.chat_id = m.chat_id AND me.user_id = ? AND m.id > me.from_id"
                       " WHERE m.id = ? AND m.kind = 'text' AND m.deleted = 0", (me["id"], message_id)).fetchone()
    if row is None:
        raise ChatError("That message is no longer there.", 404)
    return row


def edit(conn: sqlite3.Connection, me: Mapping[str, Any], message_id: int, body: Any) -> Dict[str, Any]:
    row = _seen(conn, me, message_id)
    if row["user_id"] != me["id"]:
        raise ChatError("You can only change your own messages.", 403)
    text = _body(body)
    if not text and not _linked(conn, message_id):
        raise ChatError("Write a message first.")
    if text != row["body"]:
        conn.execute("UPDATE chat_messages SET body = ?, edited = 1, rev = ? WHERE id = ?", (text, _next_rev(conn), message_id))
        _tell_answers(conn, message_id)
    return _shown(conn, me, "m.id = :id", {"id": message_id})[0]


def _tell_answers(conn: sqlite3.Connection, message_id: int) -> None:
    """What answers a message shows it, so it changes with it."""
    if conn.execute("SELECT 1 FROM chat_messages WHERE reply_to = ?", (message_id,)).fetchone():
        conn.execute("UPDATE chat_messages SET rev = ? WHERE reply_to = ?", (_next_rev(conn), message_id))


def delete(conn: sqlite3.Connection, me: Mapping[str, Any], message_id: int) -> List[str]:
    """The text and files go for good; that something was there stays to be seen.
    A reminder is the person's own to delete.  A to-do made from it stays in the
    calendar.  Returns the files to erase once this is saved."""
    row = _seen(conn, me, message_id)
    if row["user_id"] != me["id"] and row["chat_kind"] != "notices":
        raise ChatError("You can only delete your own messages.", 403)
    conn.execute("DELETE FROM chat_links WHERE message_id = ?", (message_id,))
    conn.execute("DELETE FROM user_messages WHERE id = ?", (row["mail_id"],))
    conn.execute("UPDATE chat_messages SET body = '', deleted = 1, reply_to = NULL, todo_id = NULL, rev = ? WHERE id = ?",
                 (_next_rev(conn), message_id))
    _tell_answers(conn, message_id)
    return chat_files.take_out(conn, message_id)


def open_once(conn: sqlite3.Connection, root: Any, me: Mapping[str, Any], file_id: int) -> tuple:
    """A photo to be viewed once; its sender sees that it was."""
    found = chat_files.open_once(conn, root, me, file_id)
    conn.execute("UPDATE chat_messages SET rev = ? WHERE id = (SELECT message_id FROM chat_files WHERE id = ?)", (_next_rev(conn), file_id))
    return found


# ---- To-dos ----------------------------------------------------------------

def make_todo(conn: sqlite3.Connection, me: Mapping[str, Any], message_id: int, case: Sequence[str], what: Any, who: Any, due: Any) -> int:
    """Put what a message asks for in the calendar, as a deadline of *case*
    (checked by the caller).  *who* is a user's number, or None."""
    if me["role"] == "intern":
        raise ChatError("Interns cannot make to-dos.", 403)
    row = _seen(conn, me, message_id)
    if _todo(conn, row["todo_id"]):
        raise ChatError("This message is already a to-do.", 409)
    what, person = tidy(what), None
    if not what:
        raise ChatError("Write what has to be done.")
    if not isinstance(due, str) or not is_date(due):
        raise ChatError("Enter the date it has to be done by.")
    if due < date.today().isoformat():
        raise ChatError("That date has passed.")
    if who is not None:
        person = next((p for p in people(conn) if p["id"] == who and type(who) is int), None)
        if person is None:
            raise ChatError("That person does not have an account here.")
    event_id = cal.create_event(
        conn, event_type="deadline", case_year=case[0], case_month=case[1], case_name=case[2], event_date=due, title=what,
        by_whom=person["name"] if person else None, created_by=me["id"],
        assignee_ids=[person["id"]] if person and person["role"] != "intern" else [])      # as in the calendar
    conn.execute("UPDATE chat_messages SET todo_id = ?, rev = ? WHERE id = ?", (event_id, _next_rev(conn), message_id))
    return event_id


def tick_todo(conn: sqlite3.Connection, me: Mapping[str, Any], message_id: int, done: Any) -> None:
    if me["role"] == "intern":
        raise ChatError("Interns cannot change the calendar.", 403)
    if type(done) is not bool:
        raise ChatError("Say whether it is done.")
    row = _seen(conn, me, message_id)
    if not _todo(conn, row["todo_id"]):
        raise ChatError("That to-do is no longer there.", 404)
    if done:
        cal.mark_complete(conn, row["todo_id"], date.today().isoformat())
    else:
        cal.update_event(conn, row["todo_id"], {"status": "pending"})
    conn.execute("UPDATE chat_messages SET rev = ? WHERE id = ?", (_next_rev(conn), message_id))


def _todo(conn: sqlite3.Connection, event_id: Optional[int]) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT id, title what, by_whom who, event_date due, status = 'done' done, case_year year, case_month month,"
                       " case_name \"case\" FROM case_events WHERE id = ? AND status != 'cancelled'", (event_id,)).fetchone()
    return {**dict(row), "done": bool(row["done"])} if row else None


def mark_read(conn: sqlite3.Connection, me: Mapping[str, Any], chat_id: int, upto: int) -> None:
    conn.execute("UPDATE chat_members SET read_id = MAX(read_id, MIN(?, (SELECT COALESCE(MAX(id), 0) FROM chat_messages"
                 " WHERE chat_id = ?))) WHERE chat_id = ? AND user_id = ?", (upto, chat_id, chat_id, me["id"]))


def unread(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute(f"SELECT COUNT(*) n FROM chat_messages m {_MINE} WHERE {_NEW}", {"me": user_id}).fetchone()["n"]


def _shown(conn: sqlite3.Connection, me: Mapping[str, Any], where: str, given: Mapping[str, Any], limit: int = 500) -> List[Dict[str, Any]]:
    """Messages this person may read, the latest *limit*, oldest first."""
    rows = conn.execute(
        f"SELECT m.*, {_NAME} name FROM chat_messages m {_MINE} LEFT JOIN users u ON u.id = m.user_id"
        f" WHERE {where} ORDER BY m.id DESC LIMIT :limit", {**given, "me": me["id"], "limit": limit}).fetchall()[::-1]
    links: Dict[int, List[Dict[str, Any]]] = {}
    marks = ",".join("?" * len(rows))
    for k in conn.execute(f"SELECT * FROM chat_links WHERE message_id IN ({marks}) ORDER BY id", [r["id"] for r in rows]):
        links.setdefault(k["message_id"], []).append({"kind": k["kind"], "rel": k["rel"], "event_id": k["event_id"], "label": k["label"]})
    sent = chat_files.of(conn, [r["id"] for r in rows], me)
    return [{"id": r["id"], "chat": r["chat_id"], "kind": r["kind"], "body": r["body"], "at": r["created_at"],
             "by": r["name"] or r["by_name"] or GONE, "by_id": r["user_id"], "mine": r["user_id"] == me["id"],
             "edited": bool(r["edited"]), "deleted": bool(r["deleted"]), "links": links.get(r["id"], []),
             "files": sent.get(r["id"], []), "reply": _quoted(conn, me, r), "todo": _todo(conn, r["todo_id"])} for r in rows]


def _quoted(conn: sqlite3.Connection, me: Mapping[str, Any], message: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The message this one answers, as far as this person may read it."""
    if not message["reply_to"]:
        return None
    r = conn.execute(f"SELECT m.*, {_NAME} name FROM chat_messages m {_MINE} LEFT JOIN users u ON u.id = m.user_id WHERE m.id = :id",
                     {"me": me["id"], "id": message["reply_to"]}).fetchone()
    if r is None:                       # from before they were in the group
        return {"id": None, "by": "", "text": "An earlier message"}
    return {"id": r["id"], "by": "You" if r["user_id"] == me["id"] else r["name"] or r["by_name"] or GONE,
            "text": "Message deleted" if r["deleted"] else r["body"][:200] or _linked(conn, r["id"])}


def messages(conn: sqlite3.Connection, me: Mapping[str, Any], chat_id: int, *, before: Optional[int] = None,
             around: Optional[int] = None) -> Dict[str, Any]:
    """A page of a chat: the latest, those before one, or everything from a little before *around*."""
    _member(conn, chat_id, me)
    where, given = "m.chat_id = :chat", {"chat": chat_id}
    if around:
        first = conn.execute(f"SELECT MIN(id) n FROM (SELECT m.id FROM chat_messages m {_MINE} WHERE m.chat_id = :chat AND m.id <= :id"
                             " ORDER BY m.id DESC LIMIT 20)", {"me": me["id"], "chat": chat_id, "id": around}).fetchone()["n"]
        found = _shown(conn, me, f"{where} AND m.id >= :first", {**given, "first": first or 0}, 5000)
    else:
        if before:
            where, given = f"{where} AND m.id < :before", {**given, "before": before}
        found = _shown(conn, me, where, given, PAGE)
    more = bool(found) and bool(conn.execute(f"SELECT 1 FROM chat_messages m {_MINE} WHERE m.chat_id = :chat AND m.id < :id LIMIT 1",
                                             {"me": me["id"], "chat": chat_id, "id": found[0]["id"]}).fetchone())
    return {"messages": found, "more": more}


def changes(conn: sqlite3.Connection, me: Mapping[str, Any], chat_id: int, since: int) -> List[Dict[str, Any]]:
    return _shown(conn, me, "m.chat_id = :chat AND m.rev > :since", {"chat": chat_id, "since": since})


def search(conn: sqlite3.Connection, me: Mapping[str, Any], text: str, limit: int = 50) -> List[Dict[str, Any]]:
    """The latest messages with every word typed, in the text or in what is linked."""
    words = tidy(text, 200).split()
    if not words:
        return []
    where, given = ["m.kind = 'text'", "m.deleted = 0"], {}
    for i, word in enumerate(words):
        given[f"w{i}"] = "%" + re.sub(r"([\\%_])", r"\\\1", word) + "%"
        where.append(f"(m.body LIKE :w{i} ESCAPE '\\' OR EXISTS (SELECT 1 FROM chat_links k"
                     f" WHERE k.message_id = m.id AND k.label || ' ' || k.rel LIKE :w{i} ESCAPE '\\')"
                     f" OR EXISTS (SELECT 1 FROM chat_files f WHERE f.message_id = m.id AND f.once = 0 AND f.name LIKE :w{i} ESCAPE '\\'))")
    return _shown(conn, me, " AND ".join(where), given, limit)[::-1]


def to_email(conn: sqlite3.Connection, chat_id: int, message_id: int, here: Iterable[int]) -> List[str]:
    """Who is told by email: members who are not *here*, once until they have read the chat."""
    told = conn.execute(
        "SELECT m.user_id, u.email FROM chat_members m JOIN users u ON u.id = m.user_id WHERE m.chat_id = ? AND u.is_active = 1"
        " AND m.read_id < ? AND m.emailed_id <= m.read_id", (chat_id, message_id)).fetchall()
    here = set(here)
    told = [r for r in told if r["user_id"] not in here]
    conn.executemany("UPDATE chat_members SET emailed_id = ? WHERE chat_id = ? AND user_id = ?",
                     [(message_id, chat_id, r["user_id"]) for r in told])
    return [r["email"] for r in told]


def of_mail(conn: sqlite3.Connection, me: Mapping[str, Any], mail_id: int) -> Optional[Dict[str, int]]:
    """Where an old mail is now, for the links in emails already sent."""
    row = conn.execute(f"SELECT m.id, m.chat_id chat FROM chat_messages m {_MINE} WHERE m.mail_id = :id",
                       {"me": me["id"], "id": mail_id}).fetchone()
    return dict(row) if row else None


# ---- The upgrade from Mail (schema 15) ---------------------------------------

def bring_in_mail(conn: sqlite3.Connection) -> None:
    """Every old mail, in the chat of the two people it was between.  The old
    table is left as it was."""
    system = conn.execute("SELECT id FROM users WHERE email = ?", (SYSTEM_USER_EMAIL,)).fetchone()
    system = system["id"] if system else None
    waiting: Dict[Any, int] = {}
    seen: Dict[Any, int] = {}
    for m in conn.execute("SELECT * FROM user_messages WHERE id NOT IN"
                          " (SELECT mail_id FROM chat_messages WHERE mail_id IS NOT NULL) ORDER BY created_at, id").fetchall():
        a, b = m["sender_id"], m["recipient_id"]
        if a == b or b == system:
            continue
        chat_id = _notices(conn, b) if a == system else _direct(conn, a, b)
        text = "\n\n".join(t for t in ((m["subject"] or "").strip(), m["body"].strip()) if t)
        new = _add(conn, chat_id, None if a == system else a, text, by=NOTICES if a == system else "")
        conn.execute("UPDATE chat_messages SET created_at = ?, mail_id = ? WHERE id = ?", (m["created_at"], m["id"], new))
        seen[chat_id, a] = seen[chat_id, b] = new
        if not m["is_read"]:
            waiting.setdefault((chat_id, b), new)
    for (chat_id, user_id), last in seen.items():
        read = waiting.get((chat_id, user_id), last + 1) - 1
        conn.execute("UPDATE chat_members SET read_id = ?, emailed_id = ? WHERE chat_id = ? AND user_id = ?",
                     (read, read, chat_id, user_id))
