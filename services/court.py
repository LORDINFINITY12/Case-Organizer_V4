"""Court details of a case: one row for each filing, with the numbers a court
knows it by.

A case (a folder, addressed as year / month / name like everywhere else) can be
filed more than once: a bail application in the High Court, then an SLP.  Each
filing has its own court, numbers and bench.  A hearing points at the filing it
is in, so those are typed once; only the item number, the court room and a
bench that differs that day belong to the hearing itself.

Every function takes an open connection and leaves committing to the caller.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

Case = Tuple[str, str, str]                 # year, month, name

FIELDS = ("title", "court", "diary_no", "case_no", "cnr", "bench")
HEARING_FIELDS = ("item_no", "court_room", "bench")
_NUMBERS = ("diary_no", "case_no", "cnr")
_LONGEST = 300
_CASE = "case_year = ? AND case_month = ? AND case_name = ?"


class CourtError(ValueError):
    """Something the person can put right; the message is shown to them."""


def _tidy(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > _LONGEST:
        raise CourtError("That is too long.")
    return text


def _squash(value: Any) -> str:
    return re.sub(r"[\W_]", "", str(value or "")).lower()


def tidy_filing(data: Mapping[str, Any]) -> Dict[str, str]:
    """The filing's own fields out of *data*, cleaned.  Raises CourtError."""
    out = {k: _tidy(data[k]) for k in FIELDS if k in data}
    if out.get("cnr"):
        out["cnr"] = re.sub(r"[\s\-/]", "", out["cnr"]).upper()
        if not re.fullmatch(r"[A-Z0-9]{16}", out["cnr"]):
            raise CourtError("A CNR number has 16 letters and digits.")
    return out


def tidy_hearing(data: Mapping[str, Any]) -> Dict[str, Optional[str]]:
    return {k: _tidy(data[k]) or None for k in HEARING_FIELDS if k in data}


def label(filing: Mapping[str, Any]) -> str:
    """What to call a filing when there is room for one name only."""
    return next((filing[k] for k in ("title", "case_no", "diary_no", "court", "cnr") if filing[k]), "Filing")


def _as_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["label"] = label(d)
    return d


# ---- Filings --------------------------------------------------------------

def filings(conn: sqlite3.Connection, case: Case) -> List[Dict[str, Any]]:
    """The newest first: that is the one being fought."""
    return [_as_dict(r) for r in conn.execute(
        f"SELECT * FROM case_filings WHERE {_CASE} ORDER BY id DESC", case)]


def get(conn: sqlite3.Connection, filing_id: Any) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM case_filings WHERE id = ?", (filing_id,)).fetchone()
    return _as_dict(row) if row else None


def add(conn: sqlite3.Connection, case: Case, data: Mapping[str, Any], user_id: Optional[int] = None) -> int:
    values = {k: "" for k in FIELDS} | tidy_filing(data)
    if not any(values.values()):
        raise CourtError("Fill in at least one box.")
    _refuse_twin(conn, case, values)
    first = not filings(conn, case)
    new = int(conn.execute(
        f"INSERT INTO case_filings (case_year, case_month, case_name, {', '.join(FIELDS)}, created_by)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (*case, *(values[k] for k in FIELDS), user_id)).lastrowid)
    if first:       # hearings already in the calendar can only be about this one
        conn.execute(f"UPDATE case_events SET filing_id = ? WHERE {_CASE} AND event_type = 'hearing'"
                     " AND status = 'pending' AND filing_id IS NULL", (new, *case))
    return new


def update(conn: sqlite3.Connection, filing_id: int, data: Mapping[str, Any]) -> None:
    old = get(conn, filing_id)
    if old is None:
        raise CourtError("That filing is no longer there.")
    values = {k: old[k] for k in FIELDS} | tidy_filing(data)
    if not any(values.values()):
        raise CourtError("Fill in at least one box.")
    _refuse_twin(conn, (old["case_year"], old["case_month"], old["case_name"]), values, filing_id)
    conn.execute(f"UPDATE case_filings SET {', '.join(k + ' = ?' for k in FIELDS)},"
                 " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (*(values[k] for k in FIELDS), filing_id))


def _refuse_twin(conn: sqlite3.Connection, case: Case, values: Mapping[str, str], but: Optional[int] = None) -> None:
    """One CNR belongs to one filing in the whole country."""
    if not values["cnr"]:
        return
    row = conn.execute("SELECT * FROM case_filings WHERE cnr = ? AND id IS NOT ?", (values["cnr"], but)).fetchone()
    if row:
        here = tuple(row[k] for k in ("case_year", "case_month", "case_name")) == tuple(case)
        raise CourtError("That CNR number is already on "
                         + (f"“{label(row)}” in this case." if here else f"“{row['case_name']}”."))


def remove(conn: sqlite3.Connection, filing_id: int) -> Optional[Dict[str, Any]]:
    """Take a filing out and return what restore() needs.  Its hearings stay."""
    row = conn.execute("SELECT * FROM case_filings WHERE id = ?", (filing_id,)).fetchone()
    if row is None:
        return None
    hearings = [r["id"] for r in conn.execute("SELECT id FROM case_events WHERE filing_id = ?", (filing_id,))]
    conn.execute("DELETE FROM case_filings WHERE id = ?", (filing_id,))
    return {"filing": dict(row), "hearings": hearings}


def restore(conn: sqlite3.Connection, undo: Any) -> int:
    """Put back what remove() took out.  It has been to the browser and back,
    so it is checked like anything typed in."""
    try:
        row, hearings = dict(undo["filing"]), [int(i) for i in undo["hearings"]]
        filing_id, case = int(row["id"]), tuple(str(row[k]) for k in ("case_year", "case_month", "case_name"))
    except (TypeError, KeyError, ValueError):
        raise CourtError("Nothing to restore.") from None
    if get(conn, filing_id) is None:
        values = {k: "" for k in FIELDS} | tidy_filing(row)
        if not any(values.values()):
            raise CourtError("Nothing to restore.")
        _refuse_twin(conn, case, values)
        put_back(conn, [{**row, **values, "id": filing_id}], case)
    for event_id in hearings:
        conn.execute(f"UPDATE case_events SET filing_id = ? WHERE id = ? AND filing_id IS NULL AND {_CASE}",
                     (filing_id, event_id, *case))
    return filing_id


# ---- Following the case: rename, bin and back -----------------------------

def rename_case(conn: sqlite3.Connection, year: str, month: str, old: str, new: str) -> None:
    conn.execute(f"UPDATE case_filings SET case_name = ? WHERE {_CASE}", (new, year, month, old))


def take_out(conn: sqlite3.Connection, case: Iterable[str]) -> List[Dict[str, Any]]:
    """Every filing of a case that is going to the bin."""
    case = tuple(case)
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM case_filings WHERE {_CASE} ORDER BY id", case)]
    conn.execute(f"DELETE FROM case_filings WHERE {_CASE}", case)
    return rows


def put_back(conn: sqlite3.Connection, rows: Iterable[Mapping[str, Any]], case: Iterable[str]) -> None:
    year, month, name = case
    users = {r["id"] for r in conn.execute("SELECT id FROM users")}
    known = {r["name"] for r in conn.execute("PRAGMA table_info(case_filings)")}
    for row in rows:
        row = {k: v for k, v in row.items() if k in known}
        row.update(case_year=year, case_month=month, case_name=name)
        if row.get("created_by") not in users:
            row["created_by"] = None
        conn.execute(f"INSERT OR IGNORE INTO case_filings ({', '.join(row)})"
                     f" VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


# ---- Hearings -------------------------------------------------------------

def for_hearing(conn: sqlite3.Connection, event: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The filing a hearing is in, with that day's bench if it was different."""
    if not event["filing_id"]:
        return None
    filing = get(conn, event["filing_id"])
    if filing is None:
        return None
    out = {k: filing[k] for k in ("id", "label", *FIELDS)}
    out["bench"] = event["bench"] or filing["bench"]
    return out


def check_filing(conn: sqlite3.Connection, filing_id: Any, case: Case) -> Optional[int]:
    """The id if it is a filing of this case; None for none.  Raises CourtError."""
    if filing_id in (None, "", 0, "0"):
        return None
    try:
        filing = get(conn, int(filing_id))
    except (TypeError, ValueError):
        filing = None
    if filing is None or (filing["case_year"], filing["case_month"], filing["case_name"]) != tuple(case):
        raise CourtError("That filing is not part of this case.")
    return filing["id"]


def only_filing(conn: sqlite3.Connection, case: Case) -> Optional[int]:
    """With one filing there is nothing to choose."""
    rows = filings(conn, case)
    return rows[0]["id"] if len(rows) == 1 else None


def next_hearings(conn: sqlite3.Connection, today: str, case: Optional[Case] = None) -> List[Dict[str, Any]]:
    """Hearings from *today* on, soonest first, each with its filing."""
    where, args = ("", ()) if case is None else (f" AND {_CASE}", tuple(case))
    rows = conn.execute(
        "SELECT * FROM case_events WHERE event_type = 'hearing' AND status = 'pending' AND event_date >= ?" + where
        + " ORDER BY event_date, COALESCE(start_time, ''), CAST(item_no AS INTEGER), id", (today, *args)).fetchall()
    return [{**dict(r), "court": for_hearing(conn, r)} for r in rows]


# ---- Finding a case by its numbers ----------------------------------------

def find(conn: sqlite3.Connection, text: str) -> List[Dict[str, Any]]:
    """Filings with a number like *text*, however it is spaced or punctuated.

    A number has to be in it: words alone are left to the search by name.
    """
    words = [w for w in (_squash(w) for w in re.split(r"[\s/]+", text or "")) if w]
    if not any(c.isdigit() for w in words for c in w) or len("".join(words)) < 3:
        return []
    whole, found = "".join(words), []
    for row in conn.execute("SELECT * FROM case_filings ORDER BY id DESC"):
        for k in _NUMBERS:
            parts = {_squash(p) for p in re.split(r"[\s/]+", row[k])}
            if whole in _squash(row[k]) or (len(words) > 1 and all(
                    w in parts if w.isdigit() else w in _squash(row[k]) for w in words)):
                found.append({**_as_dict(row), "matched": k})
                break
    return found
