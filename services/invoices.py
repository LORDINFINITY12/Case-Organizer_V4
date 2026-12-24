"""Invoices: money, the rules for a valid one, and its PDF.

Everything here is free of Flask.  ``app.py`` owns the routes, the letterheads
and where files are written; this module owns what an invoice *is*.

Amounts are whole paise (int; cents for other currencies) everywhere.  They only become text at the edges,
through :func:`parse_money` and :func:`money`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

CURRENCY = "Indian Rupee (INR)"
MAX_PAISE = 10 ** 14        # one lakh crore rupees; anything above is a typo

# How money arrives and what each way leaves behind to trace it by, in the order
# it is printed.  ``bank`` is printed beside the mode: "RTGS (Indian Bank)".
_BANK = ("bank", "Bank")
_REF = ("reference", "Transaction Reference No.")
_UTR = ("utr", "UTR No.")
MODES: Dict[str, tuple] = {
    "RTGS": (_BANK, _REF, _UTR),
    "NEFT": (_BANK, _REF, _UTR),
    "IMPS": (_BANK, ("reference", "IMPS Reference No. (RRN)")),
    "UPI": (("reference", "UPI Transaction ID"), ("upi_id", "Paid from UPI ID")),
    "Cheque": (_BANK, ("reference", "Cheque No."), ("dated", "Cheque Date")),
    "Demand Draft": (_BANK, ("reference", "Draft No."), ("dated", "Draft Date")),
    "Card": (("card", "Card Ending In"), ("reference", "Approval Code"), ("rrn", "Reference No. (RRN)")),
    "Wire Transfer": (_BANK, ("reference", "SWIFT Reference No.")),
    "Cash": (),
}

SIGNATORY_FIELDS = ("name", "designation", "firm", "email")
CLIENT_FIELDS = ("name", "address", "phone", "email")


# ---- Money ---------------------------------------------------------------
def parse_money(value: Any) -> int:
    """'4,00,000.00' -> 40000000 paise.  Raises ValueError on anything odd."""
    text = re.sub(r"[,\s₹]", "", str(value if value is not None else ""))
    text = re.sub(r"^(INR|Rs\.?)", "", text, flags=re.I)
    if not text:
        return 0
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"“{str(value).strip()[:40]}” is not an amount.") from None
    if not amount.is_finite():
        raise ValueError("Enter a valid amount.")
    if amount < 0:
        raise ValueError("Amounts cannot be negative.")
    if amount * 100 > MAX_PAISE:
        raise ValueError("That amount is too large.")
    return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def currency_code(currency: str) -> str:
    """'Indian Rupee (INR)' -> 'INR'; anything without a code is used as typed."""
    found = re.search(r"\(([A-Za-z]{3})\)", currency) or re.fullmatch(r"\s*([A-Za-z]{3})\s*", currency)
    return found.group(1).upper() if found else currency.strip()


def money(paise: int, code: str = "INR") -> str:
    """Always two decimals.  Rupees 4,00,000.00; every other currency 400,000.00."""
    rupees, rest = divmod(int(paise), 100)
    if code != "INR":
        return f"{rupees:,}.{rest:02d}"
    digits = str(rupees)
    head, tail = digits[:-3], digits[-3:]
    while head:
        tail = f"{head[-2:]},{tail}"
        head = head[:-2]
    return f"{tail}.{rest:02d}"


# ---- Reading what the form sent ------------------------------------------
def _line(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _date(value: Any, what: str) -> datetime:
    raw = _line(value, 20)
    if not raw:
        raise ValueError(f"Enter the {what}.")
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise ValueError(f"The {what} is not a valid date.")


def clean_invoice(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the form's invoice.  Raises ValueError with a message to show."""
    def person(key: str, fields) -> Dict[str, str]:
        given = raw.get(key)
        given = given if isinstance(given, dict) else {}
        return {f: _line(given.get(f), 400 if f == "address" else 160) for f in fields}

    signatory = person("signatory", SIGNATORY_FIELDS)
    client = person("client", CLIENT_FIELDS)
    if not signatory["name"]:
        raise ValueError("Enter who the invoice is from.")
    if not client["name"]:
        raise ValueError("Enter the client's name.")

    items: List[Dict[str, str]] = []
    total = 0
    rows = raw.get("items")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        item, description = _line(row.get("item"), 200), str(row.get("description") or "").strip()[:2000]
        amount = parse_money(row.get("amount"))
        if not (item or description or amount):
            continue
        total += amount
        items.append({"sn": str(len(items) + 1), "item": item, "description": description,
                      "amount": f"{amount // 100}.{amount % 100:02d}"})
    if not items:
        raise ValueError("Add at least one item.")
    if not total:
        raise ValueError("Enter the amount.")
    if total > MAX_PAISE:
        raise ValueError("That amount is too large.")

    letterhead = raw.get("letterhead_id")
    return {
        "invoice_date": _date(raw.get("invoice_date"), "invoice date").strftime("%d-%m-%Y"),
        "signatory": signatory,
        "client": client,
        "client_name": client["name"],
        "items": items,
        "total": f"{total // 100}.{total % 100:02d}",
        "currency": _line(raw.get("currency"), 60) or CURRENCY,
        "payment": clean_payment(raw["payment"]) if isinstance(raw.get("payment"), dict) else None,
        "notes": str(raw.get("notes") or "").strip()[:2000],
        "letterhead_id": int(letterhead) if str(letterhead or "").isdigit() else None,
    }


def clean_payment(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the payment.  Only the amount and the mode are compulsory."""
    mode = _line(raw.get("mode"), 40)
    if mode not in MODES:
        raise ValueError("Choose the mode of payment.")
    amount = parse_money(raw.get("amount"))
    if not amount:
        raise ValueError("Enter the amount received.")
    paid_on, paid_time = "", _line(raw.get("paid_time"), 5)
    if _line(raw.get("paid_on"), 20):
        day = _date(raw["paid_on"], "date of payment")
        if day > datetime.now() + timedelta(days=1):
            raise ValueError("The date of payment is in the future.")
        paid_on = day.strftime("%Y-%m-%d")
    if paid_time:
        try:
            datetime.strptime(paid_time, "%H:%M")
        except ValueError:
            raise ValueError("The time of payment is not valid.") from None
    out = {"mode": mode, "amount": f"{amount // 100}.{amount % 100:02d}", "paid_on": paid_on, "paid_time": paid_time}
    for key, label in MODES[mode]:
        value = _line(raw.get(key), 80)
        if key == "dated" and value:
            value = _date(value, label.lower()).strftime("%Y-%m-%d")
        if key == "card":
            value = re.sub(r"\D", "", value)[-4:]       # never more of a card number than this
        out[key] = value
    return out


# ---- Reading what is stored ----------------------------------------------
def load_payload(row: sqlite3.Row) -> Dict[str, Any]:
    """The stored invoice, with people filled in for invoices made before 4.11.

    Those kept the parties only as printed lines, the name being the first.
    """
    try:
        data = json.loads(row["payload_json"] or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["invoice_number"] = row["invoice_number"]
    if not isinstance(data.get("signatory"), dict):
        lines = [str(x) for x in data.get("issuer_lines") or []]
        data["signatory"] = {"name": lines[0] if lines else "", "designation": "",
                             "firm": ", ".join(lines[1:]), "email": ""}
    if not isinstance(data.get("client"), dict):
        lines = [str(x) for x in data.get("recipient_lines") or []]
        data["client"] = {"name": lines[0] if lines else str(data.get("client_name") or ""),
                          "address": ", ".join(lines[1:]), "phone": "", "email": ""}
    data["items"] = [i for i in data.get("items") or [] if isinstance(i, dict)]
    data["currency"] = data.get("currency") or CURRENCY
    if not isinstance(data.get("payment"), dict) or data["payment"].get("mode") not in MODES:
        data["payment"] = None
    return data


def total_of(data: Dict[str, Any]) -> int:
    try:
        return parse_money(data.get("total"))
    except ValueError:
        return 0


def rename_case(conn: sqlite3.Connection, year: str, month: str, old: str, new: str) -> None:
    conn.execute("UPDATE invoices SET case_name = ? WHERE case_year = ? AND case_month = ? AND case_name = ?",
                 (new, year, month, old))


def payment_rows(data: Dict[str, Any]) -> list:
    """(label, value) for the payment table; blanks are left out when printed."""
    p, code = data["payment"], currency_code(data["currency"])
    when = "-".join(reversed(p["paid_on"].split("-"))) if p.get("paid_on") else ""
    if p.get("paid_time"):
        hour, minute = (int(x) for x in p["paid_time"].split(":"))
        when = " at ".join(x for x in (when, f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}") if x)
    mode = f"{p['mode']} ({p['bank']})" if p.get("bank") else p["mode"]
    rows = [("Currency", data["currency"]), ("Amount Received", f"{code} {money(parse_money(p['amount']), code)}"),
            ("Date and Time" if p.get("paid_time") else "Date", when), ("Mode of Payment", mode)]
    for key, label in MODES[p["mode"]]:
        value = p.get(key) or ""
        if key == "dated":
            value = "-".join(reversed(value.split("-")))
        if key != "bank":
            rows.append((label, value))
    return rows


# ---- PDFs ----------------------------------------------------------------
_DARK, _LIGHT, _RULE = "#1f2937", "#f3f4f6", "#d1d5db"
_SIDE_MM = 19.1             # the Moderate side margin; lines up with the letterhead's rules


def _build(make_story, title: str, top_mm: float, bottom_mm: float) -> BytesIO:
    """Lay the story out centred between the header and the footer.

    First pass finds where the content ends.  If it runs just over the page the
    gaps are tightened; if it fits on one page, half the space left over goes
    above it.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import Flowable, SimpleDocTemplate

    class _End(Flowable):
        page, y = 1, 0.0

        def wrap(self, *_):
            return 0, 0

        def draw(self):
            self.page = self.canv.getPageNumber()
            self.y = self.canv.absolutePosition(0, 0)[1]

    def run(gap: float, extra_top: float = 0.0):
        buf, end = BytesIO(), _End()
        SimpleDocTemplate(
            buf, pagesize=A4, title=title,
            leftMargin=_SIDE_MM * mm - 6, rightMargin=_SIDE_MM * mm - 6,   # 6 pt: the frame's own padding
            topMargin=top_mm * mm - 6 + extra_top, bottomMargin=bottom_mm * mm - 6,
        ).build(make_story(gap) + [end])
        buf.seek(0)
        return buf, end

    gap = 1.0
    buf, end = run(gap)
    if end.page > 1:
        tight, tight_end = run(0.55)
        if tight_end.page == 1:
            gap, buf, end = 0.55, tight, tight_end
    if end.page == 1:
        spare = end.y - bottom_mm * mm
        if spare > 1:
            buf, end = run(gap, spare / 2 - 0.5)
    return buf


class _Look:
    """The styles and tables of the invoice."""

    def __init__(self) -> None:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        self.colors, self.mm = colors, mm
        self.width = A4[0] - 2 * _SIDE_MM * mm
        base = ParagraphStyle("b", fontName="Helvetica", fontSize=10, leading=13.5)
        self.left = base
        self.right = ParagraphStyle("r", parent=base, alignment=2)
        self.centre = ParagraphStyle("c", parent=base, alignment=1)
        self.head = ParagraphStyle("h", parent=base, textColor=colors.white, alignment=1)
        self.bar = ParagraphStyle("hb", parent=base, textColor=colors.white, fontName="Helvetica-Bold")
        self.title = ParagraphStyle("t", parent=base, fontName="Helvetica-Bold", fontSize=22, leading=26)

    def p(self, text: Any, style=None, bold: bool = False):
        from reportlab.platypus import Paragraph
        # The PDF's built-in font has no rupee sign.
        body = escape(str(text or "").replace("₹", "INR ")).replace("\n", "<br/>")
        return Paragraph(f"<b>{body}</b>" if body and bold else body, style or self.left)

    def table(self, rows, widths, fills, **kw):
        """A ruled table with a dark first row; *fills* are further backgrounds."""
        from reportlab.platypus import Table
        c = self.colors
        t = Table(rows, colWidths=[self.width * w for w in widths], **kw)
        t.setStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, c.HexColor(_RULE)),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("BACKGROUND", (0, 0), (-1, 0), c.HexColor(_DARK)),
        ] + [("BACKGROUND", a, b, c.HexColor(shade)) for a, b, shade in fills])
        return t

    def opening(self, title: str, meta, left, right, gap: float) -> list:
        """Title, number and date on the right, then the two parties."""
        from reportlab.platypus import Paragraph, Spacer, Table
        meta_html = "<br/><br/>".join(f"<font size=9><b>{escape(k)}</b></font><br/>{escape(v)}" for k, v in meta)

        def party(heading, lines, style):
            return Paragraph("<br/>".join([f"<b>{escape(heading)}</b>"] + [escape(x) for x in lines if x]), style)

        parties = Table([[party(*left, self.left), party(*right, self.right)]],
                        colWidths=[self.width * 0.48, self.width * 0.52],
                        style=[("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])
        return [Paragraph(escape(title), self.title), Paragraph(meta_html, self.right),
                Spacer(1, 16 * gap), parties, Spacer(1, 18 * gap)]

    def details(self, heading: str, rows):
        """Dark bar, then label | value rows with the labels on light grey."""
        data = [[self.p(heading, self.bar), ""]] + [[self.p(k), self.p(v)] for k, v in rows if v]
        t = self.table(data, (0.36, 0.64), [((0, 1), (0, -1), _LIGHT)])
        t.setStyle([("SPAN", (0, 0), (-1, 0))])
        return t

    def signature(self, who: Dict[str, str], gap: float) -> list:
        from reportlab.platypus import Spacer, Table
        under = ", ".join(x for x in (who.get("designation"), who.get("firm")) if x)
        cell = [self.p(who.get("name"), self.right, bold=True)] + ([self.p(under, self.right)] if under else [])
        block = Table([["", cell]], colWidths=[self.width * 0.55, self.width * 0.45],
                      style=[("LINEABOVE", (1, 0), (1, 0), 0.75, self.colors.black),
                             ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])
        return [Spacer(1, 16 * self.mm * max(gap, 0.8)), block]


def _issuer_lines(who: Dict[str, str]) -> List[str]:
    return [who.get(f, "") for f in SIGNATORY_FIELDS]


def _client_lines(who: Dict[str, str]) -> List[str]:
    return [who.get(f, "") for f in CLIENT_FIELDS]


def invoice_pdf(data: Dict[str, Any], top_mm: float, bottom_mm: float) -> BytesIO:
    """The invoice on plain paper; *top_mm* / *bottom_mm* keep the letterhead clear."""
    from reportlab.platypus import KeepTogether, Spacer

    look = _Look()
    code = currency_code(data["currency"])

    def story(gap: float) -> list:
        out = look.opening("INVOICE", (("Invoice #", data["invoice_number"]), ("Date", data.get("invoice_date") or "")),
                           ("From", [data["signatory"].get(f, "") for f in SIGNATORY_FIELDS]),
                           ("To", [data["client"].get(f, "") for f in CLIENT_FIELDS]), gap)

        rows = [[look.p(h, look.head) for h in ("S/N", "Item", "Description", f"Amount ({code})")]]
        for n, item in enumerate(data["items"], start=1):
            try:
                amount = money(parse_money(item.get("amount")), code)
            except ValueError:
                amount = str(item.get("amount") or "")
            rows.append([look.p(n, look.centre), look.p(item.get("item")), look.p(item.get("description")),
                         look.p(amount, look.right)])
        rows.append(["", "", look.p("Total", look.right, bold=True),
                     look.p(money(total_of(data), code), look.right, bold=True)])
        out.append(look.table(rows, (0.1, 0.26, 0.41, 0.23), [((0, -1), (-1, -1), _LIGHT)],
                              repeatRows=1, splitInRow=1))

        if data.get("payment"):
            out.append(KeepTogether([Spacer(1, 16 * gap),
                                     look.details("Payment / Transaction Details", payment_rows(data))]))
        if data.get("notes"):
            out += [Spacer(1, 16 * gap), look.table([[look.p("Notes", look.bar)], [look.p(data["notes"])]], (1,), [],
                                                    splitInRow=1)]
        out.append(KeepTogether(look.signature(data["signatory"], gap)))
        return out

    return _build(story, f"Invoice {data['invoice_number']}", top_mm, bottom_mm)
