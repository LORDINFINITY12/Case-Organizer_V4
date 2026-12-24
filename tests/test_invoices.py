"""Invoices: money, the payment details, and what is kept on disk."""

from __future__ import annotations

import io
import json

import pytest

pytest.importorskip("reportlab")
pytest.importorskip("pypdf")

from services import invoices as inv
from tests.test_intern import _login_as

CSRF = {"X-CSRF-Token": "test-csrf-token"}
RTGS = {"mode": "RTGS", "bank": "Indian Bank", "amount": "4,00,000", "paid_on": "2026-11-24",
        "paid_time": "14:59", "reference": "504821799", "utr": "IDIBR52026112405822573"}


def _form(**over):
    return {
        "invoice_number": "01137", "invoice_date": "2026-11-24",
        "signatory": {"name": "A. Advocate", "designation": "Founding Partner", "firm": "M/s Firm", "email": "a@x.test"},
        "client": {"name": "Client <One>", "address": "1 Road", "phone": "99", "email": ""},
        "items": [{"item": "Fees", "description": "Drafting & filing", "amount": "8,00,000"}],
        "notes": "", "letterhead_id": None, **over,
    }


def _text(pdf):
    from pypdf import PdfReader
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


@pytest.fixture()
def fs(app, tmp_path, monkeypatch):
    import app as app_module
    root = tmp_path / "store"
    (root / "2026" / "Nov" / "A v. B & Ors.").mkdir(parents=True)
    monkeypatch.setattr(app_module, "FS_ROOT", root)
    return root


@pytest.fixture()
def admin_client(client, test_admin):
    return _login_as(client, test_admin)


CASE = {"case_year": "2026", "case_month": "Nov", "case_name": "A v. B & Ors."}


def _create(client, **over):
    r = client.post("/invoice/save", json=_form(**over), headers=CSRF)
    assert r.status_code == 200, r.get_data(as_text=True)
    return int(r.headers["X-Invoice-Id"]), r.get_data()


def _get(client, iid):
    return next(i for i in client.get("/api/invoices").get_json()["invoices"] if i["id"] == iid)


class TestMoney:
    @pytest.mark.parametrize("paise, text", [
        (0, "0.00"), (99900, "999.00"), (100000, "1,000.00"), (40000000, "4,00,000.00"),
        (1234567890, "1,23,45,678.90"), (100000000000, "1,00,00,00,000.00")])
    def test_indian_grouping(self, paise, text):
        assert inv.money(paise) == text
        assert inv.parse_money(text) == paise

    @pytest.mark.parametrize("bad", ["abc", "-5", "NaN", "Infinity", "1e30"])
    def test_refuses_what_is_not_an_amount(self, bad):
        with pytest.raises(ValueError):
            inv.parse_money(bad)

    def test_other_currencies_keep_their_own_grouping(self):
        assert inv.money(40000000, "USD") == "400,000.00"
        assert [inv.currency_code(c) for c in ("Indian Rupee (INR)", "usd", "Euro")] == ["INR", "USD", "Euro"]


class TestCreate:
    def test_without_payment(self, auth_client, fs):
        iid, pdf = _create(auth_client, **CASE)
        text = _text(pdf)
        assert "Client <One>" in text and "Drafting & filing" in text
        assert "8,00,000.00" in text and "Payment / Transaction" not in text
        assert "Founding Partner, M/s Firm" in text
        assert (fs / "Invoices" / "Invoice_01137.pdf").read_bytes() == pdf
        assert (fs / "2026/Nov/A v. B & Ors./Invoices/Invoice_01137.pdf").read_bytes() == pdf
        assert _get(auth_client, iid)["payment"] is None

    def test_payment_table_in_the_agreed_order(self, auth_client, fs):
        _, pdf = _create(auth_client, payment=RTGS, notes="50% advance")
        text = _text(pdf)
        parts = ["Total", "Payment / Transaction Details", "Currency", "Indian Rupee (INR)", "Amount Received",
                 "INR 4,00,000.00", "Date and Time", "24-11-2026 at 2:59 PM", "Mode of Payment", "RTGS (Indian Bank)",
                 "Transaction Reference No.", "504821799", "UTR No.", "IDIBR52026112405822573", "Notes",
                 "50% advance", "Founding Partner, M/s Firm"]
        places = [text.index(p) for p in parts[:-1]] + [text.rindex(parts[-1])]
        assert places == sorted(places)
        for gone in ("Payment Status", "Balance", "Due"):
            assert gone not in text

    def test_cash_needs_only_the_amount(self, auth_client, fs):
        _, pdf = _create(auth_client, payment={"mode": "Cash", "amount": "5000", "paid_on": "", "utr": "stray"})
        text = _text(pdf)
        assert "INR 5,000.00" in text and "Cash" in text
        for gone in ("UTR", "stray", "Date and Time", "Reference"):
            assert gone not in text

    def test_other_currency(self, auth_client, fs):
        _, pdf = _create(auth_client, currency="US Dollar (USD)", payment={"mode": "Wire Transfer", "amount": "8,00,000"})
        text = _text(pdf)
        assert "Amount (USD)" in text and "USD 800,000.00" in text and "INR" not in text

    def test_card_keeps_only_the_last_four_digits(self, auth_client, fs):
        iid, _ = _create(auth_client, payment={"mode": "Card", "amount": "1", "card": "4111 1111 1111 1234"})
        assert _get(auth_client, iid)["payment"]["card"] == "1234"

    @pytest.mark.parametrize("mode", list(inv.MODES))
    def test_every_mode_prints_its_own_details(self, auth_client, fs, mode):
        given = {k: ("2026-11-20" if k == "dated" else "1234") for k, _ in inv.MODES[mode]}
        _, pdf = _create(auth_client, payment={"mode": mode, "amount": "1", **given})
        text = _text(pdf)
        for key, label in inv.MODES[mode]:
            assert (f"{mode} (1234)" if key == "bank" else label) in text

    def test_number_cannot_be_used_twice(self, auth_client, fs):
        _create(auth_client)
        r = auth_client.post("/invoice/save", json=_form(), headers=CSRF)
        assert r.status_code == 409
        assert len(list((fs / "Invoices").iterdir())) == 1

    def test_next_number_follows(self, auth_client, fs):
        _create(auth_client)
        assert auth_client.get("/api/invoices/next-number").get_json()["invoice_number"] == "01138"
        assert _get(auth_client, _create(auth_client, invoice_number="")[0])["number"] == "01138"

    @pytest.mark.parametrize("change, says", [
        ({"items": []}, "at least one item"),
        ({"items": [{"item": "x", "amount": ""}]}, "Enter the amount"),
        ({"items": [{"item": "x", "amount": "12k"}]}, "not an amount"),
        ({"client": {"name": " "}}, "client's name"),
        ({"signatory": {}}, "who the invoice is from"),
        ({"invoice_date": "31-02-2026"}, "not a valid date"),
        ({"case_year": "..", "case_month": "..", "case_name": "etc"}, "Invalid case"),
        ({"case_year": "2026", "case_month": "Nov", "case_name": "Nobody"}, "not found"),
        ({"payment": dict(RTGS, amount="")}, "amount received"),
        ({"payment": dict(RTGS, mode="Barter")}, "mode of payment"),
        ({"payment": dict(RTGS, paid_on="2999-01-01")}, "in the future"),
    ])
    def test_refusals_leave_nothing_behind(self, auth_client, fs, change, says):
        r = auth_client.post("/invoice/save", json=_form(**change), headers=CSRF)
        assert r.status_code == 400 and says in r.get_json()["msg"]
        assert auth_client.get("/api/invoices").get_json()["invoices"] == []
        assert not list(fs.rglob("*.pdf"))

    def test_disk_failure_leaves_nothing_behind(self, auth_client, fs, monkeypatch):
        import app as app_module
        def fail(*_a, **_k):
            raise app_module.InvoiceStorageError("disk full")
        monkeypatch.setattr(app_module, "_save_invoice_file", fail)
        r = auth_client.post("/invoice/save", json=_form(payment=RTGS), headers=CSRF)
        assert r.status_code == 500
        assert auth_client.get("/api/invoices").get_json()["invoices"] == []
        assert not list(fs.rglob("*.pdf"))


class TestChanges:
    def _edit(self, client, iid, **over):
        return client.post(f"/api/invoices/{iid}", headers=CSRF, json=_form(**over))

    def test_payment_added_later_replaces_the_same_file(self, auth_client, fs):
        iid, _ = _create(auth_client, **CASE)
        assert self._edit(auth_client, iid, invoice_number="999", payment=RTGS, **CASE).status_code == 200
        assert _get(auth_client, iid)["number"] == "01137"
        for folder in (fs / "Invoices", fs / "2026/Nov/A v. B & Ors./Invoices"):
            assert [p.name for p in folder.iterdir()] == ["Invoice_01137.pdf"]
            assert "504821799" in _text((folder / "Invoice_01137.pdf").read_bytes())

    def test_moved_to_no_case_takes_its_copy_away(self, auth_client, fs):
        iid, _ = _create(auth_client, **CASE)
        self._edit(auth_client, iid)
        assert _get(auth_client, iid)["case_name"] == ""
        assert not (fs / "2026/Nov/A v. B & Ors./Invoices/Invoice_01137.pdf").exists()

    def test_file_changed_by_hand_is_not_overwritten(self, auth_client, fs):
        iid, _ = _create(auth_client)
        path = fs / "Invoices" / "Invoice_01137.pdf"
        path.write_bytes(b"%PDF edited by hand")
        self._edit(auth_client, iid, payment=RTGS)
        assert path.read_bytes() == b"%PDF edited by hand"
        assert len(list((fs / "Invoices").glob("Invoice_01137*"))) == 2
        assert "504821799" in _text(auth_client.get(f"/api/invoices/{iid}/pdf").get_data())

    def test_missing_file_is_drawn_again(self, auth_client, fs):
        iid, _ = _create(auth_client, payment=RTGS)
        (fs / "Invoices" / "Invoice_01137.pdf").unlink()
        assert "504821799" in _text(auth_client.get(f"/api/invoices/{iid}/pdf").get_data())

    def test_unknown_invoice(self, auth_client, fs):
        assert self._edit(auth_client, 99).status_code == 404
        assert auth_client.get("/api/invoices/99/pdf").status_code == 404

    def test_renaming_the_case_keeps_the_link(self, admin_client, fs):
        # The name as the folder listing gives it: Windows drops a final dot.
        folder = next((fs / "2026/Nov").iterdir())
        iid, _ = _create(admin_client, **{**CASE, "case_name": folder.name})
        r = admin_client.post("/api/rename-case", headers=CSRF, json={
            "path": str(folder), "new_name": "A v. C"})
        assert r.status_code == 200
        assert _get(admin_client, iid)["case_name"] == "A v. C"

    def test_people_are_offered_again(self, auth_client, fs):
        _create(auth_client)
        data = auth_client.get("/api/invoices").get_json()
        assert [p["name"] for p in data["signatories"]] == ["A. Advocate"]
        assert [p["name"] for p in data["clients"]] == ["Client <One>"]


def test_invoice_made_before_4_11_still_opens_and_edits(auth_client, db, fs):
    (fs / "Invoices").mkdir(exist_ok=True)
    original = fs / "Invoices" / "Invoice_00136.pdf"
    original.write_bytes(b"%PDF original")
    payload = {"invoice_date": "10-06-2026", "issuer_lines": ["Adv", "Delhi"], "recipient_lines": ["Old Client", "Pune"],
               "items": [{"sn": "1", "item": "Fees", "description": "", "amount": "1000.00"}], "total": "1000.00"}
    db.execute("INSERT INTO invoices(invoice_number, file_path, payload_json) VALUES('00136', 'Invoices/Invoice_00136.pdf', ?)",
               (json.dumps(payload),))
    db.commit()
    data = auth_client.get("/api/invoices").get_json()
    row = data["invoices"][0]
    assert row["older"] and row["client"]["name"] == "Old Client" and data["clients"] == []
    assert auth_client.get(f"/api/invoices/{row['id']}/pdf").get_data() == b"%PDF original"
    assert auth_client.post(f"/api/invoices/{row['id']}", headers=CSRF, json=_form(payment=RTGS)).status_code == 200
    assert original.read_bytes() == b"%PDF original"


class TestLayout:
    @pytest.mark.parametrize("rows, pages", [(1, 1), (60, None)])
    def test_centred_between_header_and_footer(self, app, rows, pages):
        from pypdf import PdfReader
        data = inv.clean_invoice(_form(items=[{"item": f"Item {n}", "amount": "10"} for n in range(rows)]))
        data["invoice_number"] = "1"
        reader = PdfReader(inv.invoice_pdf(data, 48, 25))
        ys = []
        reader.pages[0].extract_text(visitor_text=lambda t, cm, tm, f, s: ys.append(tm[5] * cm[3] + cm[5]) if t.strip() else None)
        if pages == 1:
            assert len(reader.pages) == 1
            above, below = 841.89 - 48 * 72 / 25.4 - (max(ys) + 20), min(ys) - 25 * 72 / 25.4
            assert abs(above - below) < 14
        else:
            assert len(reader.pages) > 1


def test_interns_are_kept_out(client, db):
    from services.users import create_user, get_user_by_id
    _login_as(client, get_user_by_id(create_user("intern@example.com", "InternPass123!", role="intern")))
    assert client.get("/api/invoices").status_code == 403
    assert client.get("/api/invoices/1/pdf").status_code == 403
    assert client.post("/api/invoices/1", json=_form(), headers=CSRF).status_code == 403
