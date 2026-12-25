"""What is known about a case in court.

One case (a folder, addressed as year / month / name like everywhere else) is
in one court: an appeal is a fresh case, linked to the one before it.  So a
case has one row of court details, and lists of parties, applications, earlier
cases and office reports.  Its hearings, and what has to be done by when, are
calendar events and stay in the calendar.

Everything is plain text by name, so a screen, a script or an assistant can
read and write it the same way.

Every function takes an open connection and leaves committing to the caller.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Tuple

Case = Tuple[str, str, str]                 # year, month, name


class Kind(NamedTuple):
    table: str
    fields: Tuple[str, ...]
    needs: str = ""                         # the box that cannot be empty
    missing: str = "Fill in at least one box."


# How far each party has come.  A date once done, otherwise a word or two.
STAGES = ("notice", "pf", "served", "appeared", "reply", "rejoinder")
KINDS: Dict[str, Kind] = {
    "court": Kind("case_court", ("court", "case_no", "diary_no", "cnr", "bench")),
    "parties": Kind("case_parties", ("name", "note", *STAGES), "name", "Enter the party's name."),
    "applications": Kind("case_applications", ("title", "number", "status", "filed_by", "filed_on", "main"), "title",
                         "Enter what the application is for."),
    "links": Kind("case_links", ("court", "case_no", "result", "decided_on", "link_year", "link_month", "link_name")),
    "reports": Kind("case_reports", ("listed_on", "file", "data")),
}
COURT_FIELDS = KINDS["court"].fields
HEARING_FIELDS = ("item_no", "court_room", "bench")
MOST_JUDGES = 13
_NUMBERS = ("diary_no", "case_no", "cnr")
_LONGEST = 300
_CASE = "case_year = ? AND case_month = ? AND case_name = ?"


class CourtError(ValueError):
    """Something the person can put right; the message is shown to them."""


def tidy(value: Any, longest: int = _LONGEST) -> str:
    if isinstance(value, (dict, list)):
        raise CourtError("Each box takes plain text.")
    text = str(value or "").encode("utf-8", "ignore").decode("utf-8")       # half an emoji cannot be saved
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > longest:
        raise CourtError("That is too long.")
    return text


def _squash(value: Any) -> str:
    return re.sub(r"[\W_]", "", str(value or "")).lower()


def judges(bench: Any) -> List[str]:
    """The names on a bench, presiding judge first: a list, one to a line or by commas."""
    if isinstance(bench, list):
        bench = "\n".join(tidy(n) for n in bench)
    elif isinstance(bench, dict):
        raise CourtError("Each box takes plain text.")
    names = [re.sub(r"\s+", " ", n).strip() for n in re.split(r"[\n,;]", str(bench or ""))]
    return [n for n in names if n]


def tidy_bench(value: Any) -> str:
    names = judges(value)
    if len(names) > MOST_JUDGES:
        raise CourtError(f"A bench has at most {MOST_JUDGES} judges.")
    if any(len(n) > 120 for n in names):
        raise CourtError("Put each judge on a new line.")
    return "\n".join(names)


def is_date(text: Any) -> bool:
    try:
        return date.fromisoformat(str(text)).isoformat() == text
    except ValueError:
        return False


def _tidy_fields(kind: str, data: Mapping[str, Any]) -> Dict[str, str]:
    """The fields of *kind* that are in *data*, cleaned.  Raises CourtError."""
    out = {}
    for k in KINDS[kind].fields:
        if k not in data:
            continue
        if k == "bench":
            out[k] = tidy_bench(data[k])
        elif k == "data":
            out[k] = str(data[k] or "")
        elif k == "main":
            out[k] = "1" if data[k] in (True, 1, "1") else ""
        else:
            out[k] = tidy(data[k])
    if out.get("cnr"):
        out["cnr"] = re.sub(r"[\s\-/]", "", out["cnr"]).upper()
        if not re.fullmatch(r"[A-Z0-9]{16}", out["cnr"]):
            raise CourtError("A CNR number has 16 letters and digits.")
    if any(out.get(k) and not is_date(out[k]) for k in ("decided_on", "filed_on")):
        raise CourtError("The date is not a real date.")
    return out


def tidy_hearing(data: Mapping[str, Any]) -> Dict[str, Optional[str]]:
    return {k: (tidy_bench if k == "bench" else tidy)(data[k]) or None for k in HEARING_FIELDS if k in data}


# ---- Rows: the same four steps for every kind -----------------------------

def rows(conn: sqlite3.Connection, kind: str, case: Case) -> List[Dict[str, Any]]:
    order = {"applications": "main DESC, id", "links": "decided_on = '', decided_on, id",
             "reports": "listed_on DESC, id DESC"}.get(kind, "id")
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM {KINDS[kind].table} WHERE {_CASE} ORDER BY {order}", tuple(case))]


def get(conn: sqlite3.Connection, kind: str, row_id: Any) -> Optional[Dict[str, Any]]:
    row = conn.execute(f"SELECT * FROM {KINDS[kind].table} WHERE id = ?", (row_id,)).fetchone()
    return dict(row) if row else None


def details(conn: sqlite3.Connection, case: Case) -> Optional[Dict[str, Any]]:
    """The court details of a case, or None."""
    found = rows(conn, "court", case)
    return found[0] if found else None


def save(conn: sqlite3.Connection, kind: str, case: Case, data: Mapping[str, Any],
         row_id: Optional[int] = None) -> Dict[str, Any]:
    """Add a row, or change the boxes of *row_id* that are in *data*."""
    k = KINDS[kind]
    old = details(conn, case) if kind == "court" else get(conn, kind, row_id) if row_id else None
    if row_id and (old is None or _case_of(old) != tuple(case)):
        raise CourtError("That is no longer there.")
    values = {f: (old or {}).get(f, "") for f in k.fields} | _tidy_fields(kind, data)
    if k.needs and not values[k.needs]:
        raise CourtError(k.missing)
    if kind != "court" and not any(values.values()):
        raise CourtError(k.missing)
    if kind == "court":
        _refuse_twin(conn, case, values)
    if values.get("main"):                  # there is one main application
        conn.execute(f"UPDATE {k.table} SET main = '' WHERE {_CASE}", tuple(case))
    if old:
        conn.execute(f"UPDATE {k.table} SET {', '.join(f + ' = ?' for f in k.fields)},"
                     " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (*values.values(), old["id"]))
        return get(conn, kind, old["id"])
    new = conn.execute(
        f"INSERT INTO {k.table} (case_year, case_month, case_name, {', '.join(k.fields)})"
        f" VALUES (?, ?, ?, {', '.join('?' * len(k.fields))})", (*case, *values.values())).lastrowid
    return get(conn, kind, new)


def _case_of(row: Mapping[str, Any]) -> Case:
    return row["case_year"], row["case_month"], row["case_name"]


def _refuse_twin(conn: sqlite3.Connection, case: Case, values: Mapping[str, str]) -> None:
    """One CNR belongs to one case in the whole country."""
    row = values["cnr"] and conn.execute(
        f"SELECT * FROM case_court WHERE cnr = ? AND NOT ({_CASE})", (values["cnr"], *case)).fetchone()
    if row:
        raise CourtError(f"That CNR number is already on “{row['case_name']}”.")


def remove(conn: sqlite3.Connection, kind: str, row_id: int) -> Optional[Dict[str, Any]]:
    """Take a row out and return it, so that restore() can put it back."""
    row = get(conn, kind, row_id)
    if row:
        conn.execute(f"DELETE FROM {KINDS[kind].table} WHERE id = ?", (row_id,))
    return row


def restore(conn: sqlite3.Connection, kind: str, row: Any) -> None:
    """Undo remove().  The row has been to the browser and back, so it is
    checked like anything typed in."""
    try:
        row_id, case = int(row["id"]), tuple(str(row[k]) for k in ("case_year", "case_month", "case_name"))
        values = _tidy_fields(kind, row)
    except (TypeError, KeyError, ValueError) as exc:
        raise exc if isinstance(exc, CourtError) else CourtError("Nothing to restore.") from None
    if not any(values.values()):
        raise CourtError("Nothing to restore.")
    if get(conn, kind, row_id) is None:
        if values.get("main") and any(r["main"] for r in rows(conn, kind, case)):
            values["main"] = ""
        put_back(conn, {kind: [{**values, "id": row_id}]}, case)


# ---- Following the case: rename, bin and back -----------------------------

def rename_case(conn: sqlite3.Connection, year: str, month: str, old: str, new: str) -> None:
    for k in KINDS.values():
        conn.execute(f"UPDATE {k.table} SET case_name = ? WHERE {_CASE}", (new, year, month, old))
    conn.execute("UPDATE case_links SET link_name = ? WHERE link_year = ? AND link_month = ? AND link_name = ?",
                 (new, year, month, old))


def take_out(conn: sqlite3.Connection, case: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
    """Everything noted about a case that is going to the bin."""
    case = tuple(case)
    out = {kind: rows(conn, kind, case) for kind in KINDS}
    for k in KINDS.values():
        conn.execute(f"DELETE FROM {k.table} WHERE {_CASE}", case)
    return {kind: found for kind, found in out.items() if found}


def put_back(conn: sqlite3.Connection, saved: Mapping[str, Iterable[Mapping[str, Any]]], case: Iterable[str]) -> None:
    year, month, name = case
    for kind, found in saved.items():
        table = KINDS[kind].table
        known = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for row in found:
            row = {k: v for k, v in row.items() if k in known}
            row.update(case_year=year, case_month=month, case_name=name)
            conn.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(row)})"
                         f" VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


# ---- The chain of cases ---------------------------------------------------

def chain(conn: sqlite3.Connection, case: Case) -> List[Dict[str, Any]]:
    """The courts this matter has been through, oldest first, and the cases
    that followed this one.  A case of ours lends its own court and number."""
    def entry(row, link: Case, later: bool) -> Dict[str, Any]:
        own = details(conn, link) if all(link) else None
        out = {k: row[k] for k in ("id", "result", "decided_on")}
        out.update(link_year=link[0], link_month=link[1], link_name=link[2], later=later,
                   court=("" if later else row["court"]) or (own or {}).get("court", ""),
                   case_no=("" if later else row["case_no"]) or (own or {}).get("case_no", ""))
        return out

    before = [entry(r, (r["link_year"], r["link_month"], r["link_name"]), False) for r in rows(conn, "links", case)]
    after = [{**entry(r, _case_of(r), True), "result": "", "decided_on": ""} for r in conn.execute(
        "SELECT * FROM case_links WHERE link_year = ? AND link_month = ? AND link_name = ? ORDER BY id", tuple(case))]
    return before + after


# ---- Hearings and what has to be done -------------------------------------

def for_hearing(conn: sqlite3.Connection, event: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The court details a hearing carries, with that day's bench if it was different."""
    if event["event_type"] != "hearing":
        return None
    row = details(conn, _case_of(event))
    if row is None and not event["bench"]:
        return None
    out = {k: (row or {}).get(k, "") for k in COURT_FIELDS}
    out["bench"] = event["bench"] or out["bench"]
    out["judges"] = judges(out["bench"])
    return out


def next_hearings(conn: sqlite3.Connection, today: str, case: Optional[Case] = None) -> List[Dict[str, Any]]:
    """Hearings from *today* on, soonest first, each with its court details."""
    where, args = ("", ()) if case is None else (f" AND {_CASE}", tuple(case))
    found = conn.execute(
        "SELECT * FROM case_events WHERE event_type = 'hearing' AND status = 'pending' AND event_date >= ?" + where
        + " ORDER BY event_date, COALESCE(start_time, ''), CAST(item_no AS INTEGER), id", (today, *args)).fetchall()
    return [{**dict(r), "court": for_hearing(conn, r)} for r in found]


def past_hearings(conn: sqlite3.Connection, case: Case, before: str) -> List[Dict[str, Any]]:
    """What has been heard before the day *before*, the latest first."""
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM case_events WHERE {_CASE} AND event_type = 'hearing' AND status != 'cancelled'"
        " AND event_date < ? ORDER BY event_date DESC, id DESC", (*case, before))]


def steps(conn: sqlite3.Connection, case: Case) -> List[Dict[str, Any]]:
    """What has to be done, by whom and by when: the case's deadlines, filings
    and tasks in the calendar."""
    return [{"id": r["id"], "what": r["title"] or r["purpose"] or "", "who": r["by_whom"] or "", "due": r["event_date"],
             "type": r["event_type"], "done": r["status"] == "done", "done_on": (r["filed_on"] or r["completed_at"] or "")[:10], "hearing": r["related_event_id"]}
            for r in conn.execute(
                f"SELECT * FROM case_events WHERE {_CASE} AND event_type IN ('deadline', 'filing', 'task')"
                " AND status IN ('pending', 'done') AND recur_freq IS NULL ORDER BY event_date, id", tuple(case))]


# ---- Finding a case -------------------------------------------------------

def find(conn: sqlite3.Connection, text: str) -> Dict[Case, str]:
    """{case: the number that matched}, however the number is spaced or punctuated.

    A number has to be in it: words alone are left to the search by name.
    """
    words = [w for w in (_squash(w) for w in re.split(r"[\s/]+", text or "")) if w]
    if not any(c.isdigit() for w in words for c in w) or len("".join(words)) < 3:
        return {}
    whole, found = "".join(words), {}
    numbers = [(r, r[k]) for r in conn.execute("SELECT * FROM case_court") for k in _NUMBERS]
    numbers += [(r, r["number"]) for r in conn.execute("SELECT * FROM case_applications")]
    for row, number in numbers:
        parts = {_squash(p) for p in re.split(r"[\s/]+", number)}
        if number and (whole in _squash(number) or (len(words) > 1 and all(
                w in parts if w.isdigit() else w in _squash(number) for w in words))):
            found.setdefault(_case_of(row), number)
    return found


def words(conn: sqlite3.Connection) -> Dict[Case, List[str]]:
    """Everything noted about each case, box by box, to search in."""
    out: Dict[Case, List[str]] = {}
    for kind in ("court", "parties", "applications", "links"):
        for row in conn.execute(f"SELECT * FROM {KINDS[kind].table}"):
            use = ("name", "note") if kind == "parties" else KINDS[kind].fields
            out.setdefault(_case_of(row), []).extend(re.sub(r"\s+", " ", row[k]) for k in use if row[k])
    return out
