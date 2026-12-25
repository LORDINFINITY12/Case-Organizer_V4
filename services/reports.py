"""Office reports: one page to read before the next date.

It says what happened last, what the court ordered, whether that was done, and
what is coming up now.  The layout is the same for every court and every kind
of case; a part with nothing in it is left out.

A report is plain named text (see FIELDS).  draft() fills it from what is noted
about the case, and save() takes any of the fields and fills in the rest, so
the page on screen and a program that has no screen make it the same way:

    save(..., {"notes": "Press for early hearing."})
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional
from xml.sax.saxutils import escape

from services import court
from services import files as case_files
from services.court import Case, CourtError

FOLDER = "Office Reports"

# What a report is made of.  A list means rows with those columns.
FIELDS: Dict[str, Any] = {
    "court": "Court", "case_no": "Case number", "title": "Case name",
    "listed_on": "Next date, DD-MM-YYYY", "court_room": "Court number", "item_no": "Item number",
    "bench": "Judges, presiding judge first",
    "hearings": {"date": "Date", "happened": "What happened", "order": "What the court said"},
    "steps": {"what": "To be done", "who": "By whom", "due": "By when", "position": "Position"},
    "this_time": "What is to happen on the next date",
    "notes": "Our own notes",
    "parties": {"name": "Party", "notice": "Notice", "pf": "PF", "served": "Served",
                "appeared": "Appeared", "reply": "Reply", "rejoinder": "Rejoinder"},
    "applications": {"title": "Application", "number": "Number", "status": "Status"},
}
_LONG = {"order", "this_time", "notes", "happened"}
_MOST_ROWS = 60
_DISPOSED = re.compile(r"\b(allowed|granted|dismissed|rejected|disposed|withdrawn|infructuous)\b", re.I)


def fields() -> List[Dict[str, Any]]:
    """FIELDS in order, for a screen or a program: rows have "columns"."""
    return [{"name": k, "label": v} if isinstance(v, str) else
            {"name": k, "columns": [{"name": c, "label": label} for c, label in v.items()]} for k, v in FIELDS.items()]


def dmy(iso: Any) -> str:
    return "-".join(reversed(iso.split("-"))) if court.is_date(iso) else str(iso or "")


def _to_iso(text: Any) -> str:
    text = str(text or "").strip()
    if court.is_date(text):
        return text
    for form in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, form).date().isoformat()
        except ValueError:
            pass
    raise CourtError("Enter the next date as DD-MM-YYYY." if not text else f"“{text}” is not a date. Use DD-MM-YYYY.")


# ---- Filling it in --------------------------------------------------------

def draft(conn: sqlite3.Connection, case: Case, *, court_name: str = "", today: Optional[str] = None) -> Dict[str, Any]:
    """The report as the case stands now.  *court_name* is for a case with no
    court details yet."""
    today = today or date.today().isoformat()
    upcoming = court.next_hearings(conn, today, case)
    nxt = upcoming[0] if upcoming else None
    own = court.details(conn, case) or {}
    past = court.past_hearings(conn, case, nxt["event_date"] if nxt and nxt["event_date"] == today else _tomorrow(today))
    last = past[0]["event_date"] if past else ""

    told = past[:1]
    if past and not past[0]["order_text"]:          # an adjournment says little: add the last real order
        told += [h for h in past[1:] if h["order_text"]][:1]

    def position(step: Mapping[str, Any]) -> str:
        if step["done"]:
            return f"Done on {dmy(step['done_on'])}" if step["done_on"] else "Done"
        return "Not done" if step["due"] < today else "Pending"

    before = court.rows(conn, "reports", case)
    previous = json.loads(before[0]["data"]) if before else {}
    same_day = bool(before and nxt and before[0]["listed_on"] == nxt["event_date"])
    return {
        "court": own.get("court") or court_name, "case_no": own.get("case_no") or (
            f"Diary No. {own['diary_no']}" if own.get("diary_no") else ""),
        "title": case[2],
        "listed_on": dmy(nxt["event_date"]) if nxt else "",
        "court_room": (nxt or {}).get("court_room") or "", "item_no": (nxt or {}).get("item_no") or "",
        "bench": ", ".join(court.judges((nxt or {}).get("bench") or own.get("bench"))),
        "hearings": [_hearing(h) for h in told],
        "steps": [{"what": s["what"], "who": s["who"], "due": dmy(s["due"]), "position": position(s)}
                  for s in court.steps(conn, case)
                  if not s["done"] or not last or max(s["done_on"], s["due"]) >= last],
        "this_time": (same_day and previous.get("this_time")) or (nxt or {}).get("purpose") or "",
        "parties": [{"name": p["name"], **{k: dmy(p[k]) for k in court.STAGES}}
                    for p in court.rows(conn, "parties", case) if any(p[k] for k in court.STAGES)],
        "applications": [{"title": a["title"], "number": a["number"], "status": a["status"]}
                         for a in court.rows(conn, "applications", case)
                         if not a["main"] and not _DISPOSED.search(a["status"])],
        "notes": previous.get("notes", ""),         # ours, so they carry on until changed
    }


def _tomorrow(today: str) -> str:
    return date.fromordinal(date.fromisoformat(today).toordinal() + 1).isoformat()


def _hearing(h: Mapping[str, Any]) -> Dict[str, str]:
    return {"date": dmy(h["event_date"]), "happened": h["outcome"] or "", "order": h["order_text"] or ""}


def earlier(conn: sqlite3.Connection, case: Case) -> List[Dict[str, str]]:
    """Every past hearing, latest first, to choose further orders from."""
    return [_hearing(h) for h in court.past_hearings(conn, case, _tomorrow(date.today().isoformat()))]


def clean(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Only the known fields, as text; empty rows are dropped.  Raises CourtError."""
    def text(key: str, value: Any) -> str:
        if key not in _LONG:
            return court.tidy(value, 2000 if key == "bench" else 300)
        value = re.sub(r"[ \t\xa0]+", " ", str(value or "")).replace("\r", "").strip()
        if len(value) > 20000:
            raise CourtError("That is too long.")
        return re.sub(r"\n{3,}", "\n\n", value)

    out: Dict[str, Any] = {}
    for key, shape in FIELDS.items():
        value = raw.get(key)
        if isinstance(shape, str):
            out[key] = text(key, value if isinstance(value, (str, int)) else "")
            continue
        if value is not None and not (isinstance(value, list) and all(isinstance(r, dict) for r in value)):
            raise CourtError(f"“{key}” must be a list of rows.")
        found = [{k: text(k, r.get(k)) for k in shape} for r in (value or [])[:_MOST_ROWS]]
        out[key] = [r for r in found if any(r.values())]
    out["listed_on"] = dmy(_to_iso(out["listed_on"]))
    return out


# ---- Keeping it -----------------------------------------------------------

def save(conn: sqlite3.Connection, root: Path, user: Any, case: Case, given: Mapping[str, Any], *,
         font: str = "Times-Roman", court_name: str = "") -> Dict[str, Any]:
    """Make the report for one date.  Fields that are not *given* come from the
    case.  Doing it again for the same date keeps the older PDF as a version."""
    data = clean({**draft(conn, case, court_name=court_name), **given})
    listed = _to_iso(data["listed_on"])
    pdf = report_pdf(data, font)
    name = f"Office Report {data['listed_on']} - {case[2][:150].rstrip()}.pdf"
    target = root.resolve().joinpath(*case, FOLDER, name)
    done = case_files.receive(conn, root, user, lambda tmp: Path(tmp).write_bytes(pdf), target,
                              choice="version", kind="Office Report")
    old = next((r for r in court.rows(conn, "reports", case) if r["listed_on"] == listed), None)
    row = court.save(conn, "reports", case, {"listed_on": listed, "file": name,
                                             "data": json.dumps(data, ensure_ascii=False)}, old and old["id"])
    conn.commit()
    return {"id": row["id"], "rel": done["rel"], "name": name, "report": data}


def listing(conn: sqlite3.Connection, root: Path, case: Case) -> List[Dict[str, Any]]:
    """The PDFs in the case's Office Reports folder, the latest date first.
    One that was renamed is still shown, but can no longer be typed on."""
    folder = root.resolve().joinpath(*case, FOLDER)
    ours = {r["file"]: r for r in court.rows(conn, "reports", case)}
    out = []
    for path in folder.glob("*.pdf") if folder.is_dir() else ():
        row = ours.get(path.name)
        out.append({"name": path.name, "rel": "/".join((*case, FOLDER, path.name)), "mtime": int(path.stat().st_mtime),
                    "id": row and row["id"], "listed_on": row["listed_on"] if row else ""})
    return sorted(out, key=lambda r: (r["listed_on"], r["mtime"]), reverse=True)


# ---- On paper -------------------------------------------------------------

def report_pdf(data: Mapping[str, Any], font: str = "Times-Roman") -> bytes:
    """*data* from clean(), on A4 in *font* (a registered family)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table

    side = 25.4 * mm
    width = A4[0] - 2 * side
    base = ParagraphStyle("b", fontName=font, fontSize=12, leading=15, spaceAfter=4)
    mid = ParagraphStyle("m", parent=base, alignment=1, spaceAfter=2)
    head = ParagraphStyle("h", parent=base, spaceBefore=9, spaceAfter=3)
    order = ParagraphStyle("o", parent=base, leftIndent=36, rightIndent=24, alignment=4, spaceAfter=2)
    cell = ParagraphStyle("c", parent=base, fontSize=10.5, leading=12.5, spaceAfter=0)

    def html(text: str) -> str:
        return escape(text.replace("₹", "Rs. ")).replace("\n", "<br/>")

    def p(text: str, style=base, tag: str = "") -> Any:
        return Paragraph(f"<{tag}>{html(text)}</{tag}>" if tag else html(text), style)

    def grid(key: str, widths: Dict[str, float]) -> Any:
        """A ruled table without the columns nobody has filled."""
        found = data[key]
        use = [k for k in FIELDS[key] if any(r[k] for r in found)]
        total = sum(widths[k] for k in use)
        t = Table([[p(FIELDS[key][k], cell, "b") for k in use]] + [[p(r[k] or "-", cell) for k in use] for r in found],
                  colWidths=[width * widths[k] / total for k in use], repeatRows=1, splitInRow=1, hAlign="LEFT")
        t.setStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5)])
        return t

    # the date on the left; the court and, under it, the item on the right
    right = ParagraphStyle("r", parent=base, alignment=2, spaceAfter=0)
    where = [f"{label} {data[k]}" for label, k in (("Court", "court_room"), ("Item", "item_no")) if data[k]]
    top = Table([[p(data["listed_on"], base, "b"), p("\n".join(where), right, "b")]], colWidths=[width / 2] * 2)
    top.setStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                  ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                  ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])
    story: List[Any] = [top, Spacer(1, 6)]
    if data["court"]:
        story.append(p(data["court"].upper(), mid, "b"))
    if data["case_no"]:
        story.append(p(data["case_no"], mid, "b"))
    story += [p(data["title"], mid), Spacer(1, 6), Paragraph("<b><u>OFFICE REPORT</u></b>", mid), Spacer(1, 6)]
    if data["bench"]:
        story.append(Paragraph(f"<b>Bench:</b> {html(data['bench'])}", base))

    number = 0

    def part(title: str) -> None:
        nonlocal number
        number += 1
        story.append(CondPageBreak(90))             # a heading is not left alone; a long table still runs on
        story.append(p(f"{number}. {title}", head, "b"))

    if data["hearings"]:
        part("Last Date")
        for h in data["hearings"]:
            line = ": ".join(x for x in (h["date"], h["happened"]) if x)
            if line:
                story.append(Paragraph(html(line), ParagraphStyle("l", parent=base, keepWithNext=int(bool(h["order"])))))
            story += [p(x, order, "i") for x in h["order"].split("\n") if x.strip()]
    if data["steps"]:
        part("To Be Done")
        story.append(grid("steps", {"what": 40, "who": 20, "due": 17, "position": 23}))
    if data["this_time"]:
        part("This Time")
        story.append(p(data["this_time"]))
    if data["notes"]:
        part("Our Notes")
        story.append(p(data["notes"]))
    if data["parties"]:
        part("Notice and Replies")
        story.append(grid("parties", {"name": 25, **dict.fromkeys(court.STAGES, 15)}))
    if data["applications"]:
        part("Pending Applications")
        story.append(grid("applications", {"title": 45, "number": 28, "status": 27}))

    def foot(canvas, doc) -> None:
        canvas.setFont(font, 9)
        canvas.drawString(side, 14 * mm, f"Prepared on {date.today():%d-%m-%Y}")
        canvas.drawRightString(A4[0] - side, 14 * mm, f"Page {doc.page}")

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=f"Office Report {data['listed_on']} - {data['title']}", leftMargin=side - 6, rightMargin=side - 6,
                      topMargin=17 * mm, bottomMargin=22 * mm).build(story, onFirstPage=foot, onLaterPages=foot)
    return buf.getvalue()
