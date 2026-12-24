"""Court details: the numbers of each filing, and hearings that carry them."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from services import court

CSRF = {"X-CSRF-Token": "test-csrf-token"}
CASE = {"year": "2026", "month": "Jun", "case": "Alpha v. Beta"}
KEY = tuple(CASE.values())
OTHER = {"year": "2025", "month": "Oct", "case": "Gamma v. Delta"}
SLP = {"title": "Anticipatory Bail", "court": "Supreme Court of India", "diary_no": "12345/2026",
       "case_no": "SLP (Crl.) 678/2026", "cnr": "SCIN010123452026", "bench": "Justice A, Justice B"}
SOON = (date.today() + timedelta(days=3)).isoformat()
LATER = (date.today() + timedelta(days=30)).isoformat()
PAST = (date.today() - timedelta(days=30)).isoformat()


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    import app as app_module

    root = tmp_path / "fs"
    for case in (CASE, OTHER):
        (root / "/".join(case.values()) / "Anticipatory Bail/Pleadings").mkdir(parents=True)
    (root / "/".join(KEY) / "Anticipatory Bail/Pleadings/petition.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (root / "/".join(KEY) / "Note.json").write_text(json.dumps({
        "Our Party": "Petitioner", "Case Category": "Criminal",
        "Court of Origin": {"Court/Forum": "Delhi High Court"},
        "Current Court/Forum": {"Court/Forum": "Supreme Court of India"}}))
    monkeypatch.setattr(app_module, "FS_ROOT", root)
    return root


@pytest.fixture
def admin(app, test_admin):
    return _login(app.test_client(), test_admin)


@pytest.fixture
def staff(client, test_user):
    return _login(client, test_user)


def _login(client, user):
    from services.users import create_session

    token = create_session(user.id, user_agent="pytest", ip_address="127.0.0.1")
    with client.session_transaction() as sess:
        sess.update(session_token=token, user_id=user.id, user_role=user.role,
                    user_email=user.email, _csrf_token="test-csrf-token")
    return client


def call(client, method, url, expect=200, **body):
    kw = {"query_string": body} if method == "get" else {"json": body, "headers": CSRF}
    r = getattr(client, method)(url, **kw)
    assert r.status_code == expect, r.get_data(as_text=True)
    return r.get_json()


def add(client, status=200, case=CASE, **fields):
    out = call(client, "post", "/api/case/filings", status, **case, **fields)
    return out["filing"] if status == 200 else out["msg"]


def hearing(client, on=SOON, status=200, case=CASE, **fields):
    out = call(client, "post", "/api/calendar/events", status, event_type="hearing", event_date=on, title="Hearing",
               case_year=case["year"], case_month=case["month"], case_name=case["case"], **fields)
    return out["event"] if status == 200 else out["msg"]


def page(client, case=CASE):
    return call(client, "get", "/api/case", **case)


class TestFilings:
    def test_a_filing_keeps_everything_typed(self, staff):
        f = add(staff, **SLP)
        assert {k: f[k] for k in SLP} == SLP and f["label"] == "Anticipatory Bail"

    def test_the_newest_filing_is_first(self, staff):
        add(staff, title="Bail Application", court="Delhi High Court")
        add(staff, **SLP)
        assert [f["title"] for f in page(staff)["filings"]] == ["Anticipatory Bail", "Bail Application"]

    def test_one_box_is_enough_and_none_is_refused(self, staff):
        assert add(staff, diary_no="99/2026")["label"] == "99/2026"
        assert "at least one" in add(staff, 400)
        assert "at least one" in add(staff, 400, title="   ")

    @pytest.mark.parametrize("typed", ["scin010123452026", "SCIN01-012345-2026", " SCIN01 012345 2026 "])
    def test_a_cnr_is_the_same_however_it_is_typed(self, staff, typed):
        assert add(staff, cnr=typed)["cnr"] == "SCIN010123452026"

    @pytest.mark.parametrize("typed", ["123", "SCIN0101234520261", "SCIN01012345202?"])
    def test_a_wrong_cnr_is_refused(self, staff, typed):
        assert "16" in add(staff, 400, cnr=typed)

    def test_a_cnr_belongs_to_one_filing(self, staff):
        f = add(staff, **SLP)
        assert "Anticipatory Bail" in add(staff, 400, cnr=SLP["cnr"])
        assert "Alpha v. Beta" in add(staff, 400, case=OTHER, cnr=SLP["cnr"])
        call(staff, "put", f"/api/case/filings/{f['id']}", cnr=SLP["cnr"], bench="Justice D")

    def test_changing_one_box_leaves_the_others(self, staff):
        f = add(staff, **SLP)
        new = call(staff, "put", f"/api/case/filings/{f['id']}", case_no="Crl.A. 1/2027")["filing"]
        assert {k: new[k] for k in SLP} == {**SLP, "case_no": "Crl.A. 1/2027"}
        assert "at least one" in call(staff, "put", f"/api/case/filings/{f['id']}", 400, **dict.fromkeys(SLP, ""))["msg"]

    def test_deleting_can_be_undone_with_its_hearings(self, staff):
        f = add(staff, **SLP)
        h = hearing(staff, item_no="14")
        undo = call(staff, "delete", f"/api/case/filings/{f['id']}")["undo"]
        assert page(staff)["filings"] == [] and page(staff)["hearings"][0]["court"] is None
        call(staff, "post", "/api/case/filings/restore", undo=undo)
        call(staff, "post", "/api/case/filings/restore", undo=undo)     # twice does no harm
        after = page(staff)
        assert [x["id"] for x in after["filings"]] == [f["id"]]
        assert after["hearings"][0]["id"] == h["id"] and after["hearings"][0]["court"]["cnr"] == SLP["cnr"]

    @pytest.mark.parametrize("undo", [None, {}, {"filing": {}, "hearings": []}, {"filing": {"id": "x"}, "hearings": [1]},
                                      {"filing": {"id": 5, "case_year": "2026", "case_month": "Jun",
                                                  "case_name": "Alpha v. Beta", "id) --": 1}, "hearings": []}])
    def test_a_made_up_undo_is_refused(self, staff, undo):
        call(staff, "post", "/api/case/filings/restore", 400, undo=undo)

    def test_a_case_that_is_not_there(self, staff):
        assert "not found" in add(staff, 400, case={**CASE, "case": "Nobody v. Noone"}, title="x")
        call(staff, "get", "/api/case", 404, **{**CASE, "case": "Nobody v. Noone"})
        call(staff, "get", "/api/case", 400, **{**CASE, "case": "../../etc"})

    def test_interns_and_strangers_stay_out(self, app, staff, test_user, db):
        f = add(staff, **SLP)
        stranger = app.test_client()
        assert stranger.get("/api/case", query_string=CASE).status_code in (302, 401)
        db.execute("UPDATE users SET role = 'intern' WHERE id = ?", (test_user.id,))
        db.commit()
        with staff.session_transaction() as sess:
            sess["user_role"] = "intern"
        assert staff.get("/api/case", query_string=CASE).status_code == 403
        assert staff.get("/api/hearings/next").status_code == 403
        assert staff.put(f"/api/case/filings/{f['id']}", json={"title": "x"}, headers=CSRF).status_code == 403


class TestHearings:
    def test_a_hearing_carries_the_details_of_its_filing(self, staff):
        add(staff, **SLP)
        h = hearing(staff, item_no=" 14 ", court_room="3")
        assert (h["item_no"], h["court_room"]) == ("14", "3")
        assert h["court"]["case_no"] == SLP["case_no"] and h["court"]["bench"] == SLP["bench"]

    def test_with_two_filings_nothing_is_guessed(self, staff):
        a, b = add(staff, title="Bail Application"), add(staff, **SLP)
        assert hearing(staff)["court"] is None
        assert hearing(staff, filing_id=a["id"])["court"]["id"] == a["id"]
        assert hearing(staff, filing_id=b["id"])["court"]["id"] == b["id"]

    def test_a_different_bench_is_for_that_day_only(self, staff):
        add(staff, **SLP)
        h = hearing(staff, bench="Justice Z")
        assert h["court"]["bench"] == "Justice Z"
        assert page(staff)["filings"][0]["bench"] == SLP["bench"]
        out = call(staff, "put", f"/api/calendar/events/{h['id']}", bench="")
        assert out["event"]["court"]["bench"] == SLP["bench"]

    def test_the_filing_of_another_case_is_refused(self, staff):
        f = add(staff, case=OTHER, title="Suit")
        assert "not part of this case" in hearing(staff, status=400, filing_id=f["id"])
        h = hearing(staff)
        call(staff, "put", f"/api/calendar/events/{h['id']}", 400, filing_id=f["id"])

    def test_correcting_a_number_corrects_every_hearing(self, staff):
        f = add(staff, **SLP)
        hearing(staff), hearing(staff, LATER)
        call(staff, "put", f"/api/case/filings/{f['id']}", case_no="SLP (Crl.) 679/2026")
        assert {h["court"]["case_no"] for h in page(staff)["hearings"]} == {"SLP (Crl.) 679/2026"}

    def test_hearings_already_in_the_calendar_get_the_first_filing(self, staff):
        old, soon = hearing(staff, PAST), hearing(staff)
        call(staff, "put", f"/api/calendar/events/{old['id']}", status="done")
        add(staff, **SLP)
        add(staff, title="Second")
        by_id = {h["id"]: h["court"] for h in page(staff)["hearings"]}
        assert by_id[soon["id"]]["title"] == "Anticipatory Bail" and by_id[old["id"]] is None

    def test_the_next_date_stays_in_the_same_filing_without_the_old_item(self, staff):
        add(staff, title="Bail Application")
        f = add(staff, **SLP)
        h = hearing(staff, filing_id=f["id"], item_no="14")
        out = call(staff, "post", "/api/calendar/record-appearance", case_year="2026", case_month="Jun",
                   case_name="Alpha v. Beta", appearance_date=SOON, hearing_event_id=h["id"], next_date=LATER,
                   participants=[{"display_name": "Someone"}])
        after = {x["id"]: x for x in page(staff)["hearings"]}[out["next_hearing_id"]]
        assert after["court"]["id"] == f["id"] and after["item_no"] is None

    def test_adjourning_stays_in_the_same_filing(self, staff):
        add(staff, title="Bail Application")
        f = add(staff, **SLP)
        h = hearing(staff, filing_id=f["id"])
        call(staff, "put", f"/api/calendar/events/{h['id']}", status="adjourned", adjourned_to=LATER)
        assert page(staff)["next_hearing"]["event_date"] == LATER
        assert page(staff)["next_hearing"]["court"]["id"] == f["id"]

    def test_the_calendar_shows_them_too(self, staff):
        add(staff, **SLP)
        hearing(staff, item_no="14")
        year, month, _ = SOON.split("-")
        found = call(staff, "get", "/api/calendar/events", year=int(year), month=int(month))["events"]
        assert any(e["item_no"] == "14" and e["court"]["diary_no"] == SLP["diary_no"] for e in found)
        assert "SLP (Crl.) 678/2026" in json.dumps(call(staff, "get", "/api/calendar/day", date=SOON))

    def test_undoing_a_deleted_hearing_ignores_made_up_columns(self, staff):
        f = add(staff, **SLP)
        h = hearing(staff, item_no="14")
        undo = call(staff, "delete", f"/api/calendar/events/{h['id']}")["undo"]
        undo["event"]["id) VALUES (1); --"] = "x"
        call(staff, "delete", f"/api/case/filings/{f['id']}")
        event = call(staff, "post", "/api/calendar/events/restore", undo=undo)["event"]
        assert event["item_no"] == "14" and event["court"] is None


class TestNext:
    def test_soonest_first_then_by_item(self, staff):
        hearing(staff, LATER), hearing(staff, SOON, item_no="22"), hearing(staff, SOON, item_no="9", case=OTHER)
        hearing(staff, PAST)
        out = call(staff, "get", "/api/hearings/next")
        assert [(h["event_date"], h["item_no"]) for h in out["hearings"]] == [(SOON, "9"), (SOON, "22"), (LATER, None)]
        assert call(staff, "get", "/api/hearings/next", limit=1)["total"] == 3

    def test_a_hearing_today_counts_and_a_finished_one_does_not(self, staff):
        h = hearing(staff, date.today().isoformat())
        assert call(staff, "get", "/api/hearings/next")["total"] == 1
        call(staff, "put", f"/api/calendar/events/{h['id']}", status="done")
        assert call(staff, "get", "/api/hearings/next")["total"] == 0

    def test_a_case_whose_folder_is_gone_is_left_out(self, staff, root):
        hearing(staff)
        (root / "/".join(KEY)).rename(root / "elsewhere")
        assert call(staff, "get", "/api/hearings/next")["total"] == 0


class TestPage:
    def test_it_brings_the_case_together(self, staff):
        add(staff, **SLP)
        hearing(staff, PAST), hearing(staff, LATER), hearing(staff, SOON)
        p = page(staff)
        assert (p["category"], p["our_party"], p["court"]) == ("Criminal", "Petitioner", "Supreme Court of India")
        assert [h["event_date"] for h in p["hearings"]] == [LATER, SOON, PAST]
        assert p["next_hearing"]["event_date"] == SOON
        assert [f["name"] for f in p["files"]] == ["petition.pdf"]

    @pytest.mark.parametrize("note", ["not json", "[]", '{"Court of Origin": "Delhi"}', None])
    def test_a_note_edited_by_hand_does_not_break_it(self, staff, root, note):
        path = root / "/".join(KEY) / "Note.json"
        path.unlink() if note is None else path.write_text(note)
        assert page(staff)["court"] == ""


class TestSearch:
    @pytest.mark.parametrize("typed", ["678/2026", "SLP (Crl.) 678/2026", "slp crl 678/2026", "slp 678", "12345/2026",
                                       "SCIN010123452026", "scin01 012345 2026"])
    def test_a_case_is_found_by_any_of_its_numbers(self, staff, typed):
        add(staff, **SLP)
        add(staff, case=OTHER, title="Suit", case_no="CS 1/2025")
        for url, key in (("/search", "results"), ("/api/cases/search", "cases")):
            assert [c["case"] for c in call(staff, "get", url, q=typed)[key]] == ["Alpha v. Beta"], url

    @pytest.mark.parametrize("typed", ["78", "slp", "slp 67", "2027", "999/2026"])
    def test_what_does_not_match(self, staff, typed):
        add(staff, **SLP)
        assert call(staff, "get", "/search", q=typed)["results"] == []

    def test_names_still_work_and_the_number_is_told(self, staff):
        add(staff, **SLP)
        assert call(staff, "get", "/search", q="alpha")["results"][0]["number"] == ""
        assert call(staff, "get", "/search", q="678/2026")["results"][0]["number"] == SLP["case_no"]


class TestFollowing:
    def test_renaming_a_case_keeps_them(self, admin):
        add(admin, **SLP)
        hearing(admin)
        call(admin, "post", "/api/rename-case", **CASE, new_name="Alpha v. Beta & Ors")
        p = page(admin, {**CASE, "case": "Alpha v. Beta & Ors"})
        assert p["filings"][0]["cnr"] == SLP["cnr"] and p["next_hearing"]["court"]["cnr"] == SLP["cnr"]

    def test_the_bin_keeps_them_and_undo_and_redo_work(self, admin, db):
        f = add(admin, **SLP)
        hearing(admin, item_no="14")
        count = lambda: db.execute("SELECT COUNT(*) FROM case_filings").fetchone()[0]
        op = call(admin, "post", "/api/files/delete", rels=["/".join(KEY)])["op"]
        assert count() == 0
        call(admin, "post", "/api/files/undo", op=op)
        p = page(admin)
        assert p["filings"][0]["id"] == f["id"] and p["next_hearing"]["court"]["id"] == f["id"]
        call(admin, "post", "/api/files/undo", op=op, redo=True)
        assert count() == 0
        item = call(admin, "get", "/api/files/bin")["items"][0]
        call(admin, "post", "/api/files/restore", tokens=[item["token"]])
        p = page(admin)
        assert p["filings"][0]["cnr"] == SLP["cnr"] and p["next_hearing"]["item_no"] == "14"


def test_a_database_from_4_12_is_brought_up(tmp_path):
    import sqlite3

    from services import db as D

    conn = sqlite3.connect(tmp_path / "old.db")
    conn.row_factory = sqlite3.Row
    newest, D._SCHEMA_VERSION = D._SCHEMA_VERSION, 13
    keep, D._migrate_to_v14 = D._migrate_to_v14, lambda c: None
    try:
        D._ensure_schema(conn)
        conn.execute("UPDATE app_meta SET value = '13' WHERE key = 'schema_version'")
        conn.execute("INSERT INTO case_events (event_type, case_year, case_month, case_name, event_date)"
                     " VALUES ('hearing', '2026', 'Jun', 'Alpha v. Beta', ?)", (SOON,))
    finally:
        D._SCHEMA_VERSION, D._migrate_to_v14 = newest, keep
    assert "filing_id" not in {r["name"] for r in conn.execute("PRAGMA table_info(case_events)")}
    D._ensure_schema(conn)
    assert court.add(conn, KEY, SLP) == 1
    assert court.next_hearings(conn, SOON)[0]["court"]["case_no"] == SLP["case_no"]


class TestPages:
    def test_a_case_has_a_page(self, staff):
        r = staff.get("/case", query_string=CASE)
        assert r.status_code == 200 and b"Alpha v. Beta" in r.data

    @pytest.mark.parametrize("case", [{**CASE, "case": "Nobody v. None"}, {**CASE, "year": ".."}, {}])
    def test_a_case_that_is_not_there_goes_home(self, staff, case):
        r = staff.get("/case", query_string=case)
        assert r.status_code == 302 and r.headers["Location"] == "/"

    def test_an_intern_has_no_case_page(self, staff, test_user, db):
        db.execute("UPDATE users SET role = 'intern' WHERE id = ?", (test_user.id,))
        db.commit()
        with staff.session_transaction() as sess:
            sess["user_role"] = "intern"
        r = staff.get("/case", query_string=CASE)
        assert r.status_code in (302, 403) and b"case-page" not in r.data

    def test_a_name_cannot_carry_markup(self, staff, root):
        name = "A' onload=1 & B v. C"
        (root / "2026/Jun" / name).mkdir()
        r = staff.get("/case", query_string={**CASE, "case": name})
        assert r.status_code == 200 and b'data-case="A&#39; onload=1 &amp; B v. C"' in r.data


def test_the_digest_says_where_a_hearing_is(staff, db):
    from services.digest import build_digest_body, build_digest_pdf, collect_digest_data

    add(staff, **SLP)
    hearing(staff, on=date.today().isoformat(), item_no="14", court_room="3", purpose="Arguments")
    data = collect_digest_data(db, date.today())
    assert "Arguments, Item 14, SLP (Crl.) 678/2026, Supreme Court of India, Room 3" in build_digest_body(data, date.today())
    assert build_digest_pdf(data, date.today())[:4] == b"%PDF"
