"""A case in court: its details, hearings, parties, applications, and the office report."""

from __future__ import annotations

import io
import json
from datetime import date, timedelta

import pytest

from services import court, reports

CSRF = {"X-CSRF-Token": "test-csrf-token"}
CASE = {"year": "2026", "month": "Jun", "case": "Alpha v. Beta"}
KEY = tuple(CASE.values())
OTHER = {"year": "2025", "month": "Oct", "case": "Gamma v. Delta"}
SLP = {"court": "Supreme Court of India", "diary_no": "12345/2026", "case_no": "SLP (Crl.) 678/2026",
       "cnr": "SCIN010123452026", "bench": "Justice A\nJustice B"}
TODAY = date.today().isoformat()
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


def note(client, kind="court", expect=200, case=CASE, **fields):
    out = call(client, "post", f"/api/case/{kind}", expect, **case, **fields)
    return out["row"] if expect == 200 else out["msg"]


def hearing(client, on=SOON, status=200, case=CASE, **fields):
    out = call(client, "post", "/api/calendar/events", status, event_type="hearing", event_date=on, title="Hearing",
               case_year=case["year"], case_month=case["month"], case_name=case["case"], **fields)
    return out["event"] if status == 200 else out["msg"]


def after(client, event, status=200, **fields):
    return call(client, "post", f"/api/case/hearing/{event['id']}/after", status, **fields)


def page(client, case=CASE):
    return call(client, "get", "/api/case", **case)


def make_intern(client, user, db):
    db.execute("UPDATE users SET role = 'intern' WHERE id = ?", (user.id,))
    db.commit()
    with client.session_transaction() as sess:
        sess["user_role"] = "intern"


class TestDetails:
    def test_a_case_keeps_one_set(self, staff, db):
        note(staff, **SLP)
        note(staff, case_no="Crl.A. 1/2027")
        got = page(staff)["court"]
        assert {k: got[k] for k in SLP} == {**SLP, "case_no": "Crl.A. 1/2027"}
        assert got["judges"] == ["Justice A", "Justice B"]
        assert db.execute("SELECT COUNT(*) FROM case_court").fetchone()[0] == 1

    def test_until_then_the_court_is_the_one_it_was_created_with(self, staff):
        assert page(staff)["court"]["court"] == "Supreme Court of India"

    @pytest.mark.parametrize("typed", ["scin010123452026", "SCIN01-012345-2026", " SCIN01 012345 2026 "])
    def test_a_cnr_is_the_same_however_it_is_typed(self, staff, typed):
        assert note(staff, cnr=typed)["cnr"] == "SCIN010123452026"

    @pytest.mark.parametrize("typed", ["123", "SCIN0101234520261", "SCIN01012345202?"])
    def test_a_wrong_cnr_is_refused(self, staff, typed):
        assert "16" in note(staff, expect=400, cnr=typed)

    def test_a_cnr_belongs_to_one_case(self, staff):
        note(staff, **SLP)
        assert "Alpha v. Beta" in note(staff, expect=400, case=OTHER, cnr=SLP["cnr"])
        note(staff, cnr=SLP["cnr"], bench="Justice D")

    def test_a_bench_is_one_to_thirteen(self, staff):
        names = [f"Justice Number {n}" for n in range(1, 14)]
        assert note(staff, bench="\n".join(names) + "\n\n")["bench"].split("\n") == names
        assert "13" in note(staff, expect=400, bench="\n".join(names + ["One More"]))
        assert note(staff, bench="A B,  C  D")["bench"] == "A B\nC D"

    def test_a_case_that_is_not_there(self, staff):
        assert "not found" in note(staff, expect=404, case={**CASE, "case": "Nobody v. Noone"}, court="x")
        call(staff, "get", "/api/case", 404, **{**CASE, "case": "Nobody v. Noone"})
        call(staff, "get", "/api/case", 400, **{**CASE, "case": "../../etc"})

    @pytest.mark.parametrize("kind", ["reports", "users", "court; --"])
    def test_only_the_known_lists(self, staff, kind):
        assert staff.post(f"/api/case/{kind}", json=CASE, headers=CSRF).status_code == 404

    def test_interns_and_strangers_stay_out(self, app, staff, test_user, db):
        h = hearing(staff)
        assert app.test_client().get("/api/case", query_string=CASE).status_code in (302, 401)
        make_intern(staff, test_user, db)
        for url in ("/api/case", "/api/hearings/next", "/api/report"):
            assert staff.get(url, query_string=CASE).status_code == 403, url
        for url in ("/api/case/court", "/api/report", f"/api/case/hearing/{h['id']}/after"):
            assert staff.post(url, json={**CASE, "court": "x"}, headers=CSRF).status_code == 403, url


class TestLists:
    def test_a_party_moves_one_step_at_a_time(self, staff):
        p = note(staff, "parties", name="State of Delhi", notice="2026-06-01")
        note(staff, "parties", id=p["id"], served="Unserved")
        got = page(staff)["parties"]
        assert len(got) == 1 and (got[0]["notice"], got[0]["served"], got[0]["reply"]) == ("2026-06-01", "Unserved", "")
        assert "name" in note(staff, "parties", 400, id=p["id"], name=" ")

    def test_there_is_one_main_application_and_it_is_first(self, staff):
        note(staff, "applications", title="Exemption", number="I.A. 1/2026")
        note(staff, "applications", title="Bail", main=True)
        note(staff, "applications", title="Special Leave", main=True)
        assert [(a["title"], a["main"]) for a in page(staff)["applications"]] == [
            ("Special Leave", "1"), ("Exemption", ""), ("Bail", "")]

    def test_dates_are_real(self, staff):
        assert "real date" in note(staff, "applications", 400, title="x", filed_on="2026-02-31")
        assert "real date" in note(staff, "links", 400, court="x", decided_on="soon")

    def test_deleting_can_be_undone(self, staff):
        a = note(staff, "applications", title="Bail", main=True)
        undo = call(staff, "delete", f"/api/case/applications/{a['id']}")["undo"]
        assert page(staff)["applications"] == []
        note(staff, "applications", title="Other", main=True)
        call(staff, "post", "/api/case/applications/restore", undo=undo)
        call(staff, "post", "/api/case/applications/restore", undo=undo)        # twice does no harm
        assert [(x["title"], x["main"]) for x in page(staff)["applications"]] == [("Other", "1"), ("Bail", "")]
        call(staff, "delete", "/api/case/applications/999", 404)

    @pytest.mark.parametrize("undo", [None, {}, [], {"id": "x"}, {"id": 5, "case_year": "2026", "case_month": "Jun",
                                                                 "case_name": "Alpha v. Beta", "id) --": 1}])
    def test_a_made_up_undo_is_refused(self, staff, undo):
        call(staff, "post", "/api/case/parties/restore", 400, undo=undo)

    def test_the_row_of_another_case_is_left_alone(self, staff):
        p = note(staff, "parties", case=OTHER, name="Someone")
        note(staff, "parties", 404, id=p["id"], name="Changed")
        assert page(staff, OTHER)["parties"][0]["name"] == "Someone"


class TestEarlierCases:
    def test_a_case_of_ours_lends_its_details_and_shows_what_followed(self, staff):
        note(staff, case=OTHER, court="Delhi High Court", case_no="BAIL APPLN. 90/2025")
        note(staff, "links", court="Sessions Court, Saket", case_no="512/2025", result="Dismissed", decided_on="2025-08-04")
        note(staff, "links", link_year="2025", link_month="Oct", link_name="Gamma v. Delta", decided_on="2025-12-02")
        first, second = page(staff)["links"]
        assert (first["court"], first["ours"]) == ("Sessions Court, Saket", False)
        assert (second["court"], second["case_no"], second["ours"]) == ("Delhi High Court", "BAIL APPLN. 90/2025", True)
        followed, = page(staff, OTHER)["links"]
        assert followed["later"] and followed["link_name"] == "Alpha v. Beta" and followed["ours"]

    def test_only_a_real_other_case(self, staff):
        note(staff, "links", 404, link_year="2025", link_month="Oct", link_name="Nobody v. Noone")
        assert "itself" in note(staff, "links", 400, link_year="2026", link_month="Jun", link_name="Alpha v. Beta")

    def test_it_follows_a_rename(self, admin):
        note(admin, "links", link_year="2025", link_month="Oct", link_name="Gamma v. Delta")
        call(admin, "post", "/api/rename-case", **OTHER, new_name="Gamma v. Epsilon")
        assert page(admin)["links"][0]["link_name"] == "Gamma v. Epsilon" and page(admin)["links"][0]["ours"]


class TestHearings:
    def test_a_hearing_carries_the_details_of_its_case(self, staff):
        note(staff, **SLP)
        h = hearing(staff, item_no=" 14 ", court_room="3")
        assert (h["item_no"], h["court_room"]) == ("14", "3")
        assert h["court"]["case_no"] == SLP["case_no"] and h["court"]["judges"] == ["Justice A", "Justice B"]
        assert hearing(staff, case=OTHER)["court"] is None

    def test_a_different_bench_is_for_that_day_only(self, staff):
        note(staff, **SLP)
        h = hearing(staff, bench="Justice Z")
        assert h["court"]["judges"] == ["Justice Z"] and page(staff)["court"]["judges"] == ["Justice A", "Justice B"]
        out = call(staff, "put", f"/api/calendar/events/{h['id']}", bench="")
        assert out["event"]["court"]["bench"] == SLP["bench"]

    def test_the_calendar_shows_them_too(self, staff):
        note(staff, **SLP)
        hearing(staff, item_no="14")
        assert "SLP (Crl.) 678/2026" in json.dumps(call(staff, "get", "/api/calendar/day", date=SOON))

    def test_undoing_a_deleted_hearing_ignores_made_up_columns(self, staff):
        h = hearing(staff, item_no="14")
        undo = call(staff, "delete", f"/api/calendar/events/{h['id']}")["undo"]
        undo["event"]["id) VALUES (1); --"] = "x"
        assert call(staff, "post", "/api/calendar/events/restore", undo=undo)["event"]["item_no"] == "14"


class TestAfterTheHearing:
    def test_everything_is_noted_at_once(self, staff):
        h = hearing(staff, PAST, item_no="31")
        out = after(staff, h, outcome="Notice issued", order_text="1. Issue notice.\n2. Stay.", next_date=LATER,
                    next_purpose="Arguments", steps=[{"what": "File process fee", "who": "Us", "due": SOON},
                                                     {"what": "File reply", "who": "Respondent 1"}, {"what": " "}])
        p = page(staff)
        assert p["next_hearing"]["id"] == out["next_hearing_id"] and p["next_hearing"]["purpose"] == "Arguments"
        assert p["next_hearing"]["item_no"] is None
        old = p["hearings"][-1]
        assert (old["outcome"], old["order_text"], old["status"]) == ("Notice issued", "1. Issue notice.\n2. Stay.", "adjourned")
        assert [(s["what"], s["who"], s["due"]) for s in p["steps"]] == [
            ("File process fee", "Us", SOON), ("File reply", "Respondent 1", LATER)]

    def test_correcting_it_does_not_make_a_second_next_date(self, staff):
        h = hearing(staff, PAST)
        first = after(staff, h, outcome="Notice", next_date=SOON)["next_hearing_id"]
        assert after(staff, h, outcome="Notice issued", next_date=LATER)["next_hearing_id"] == first
        assert [x["event_date"] for x in page(staff)["hearings"]] == [LATER, PAST]
        assert after(staff, h, outcome="Notice issued")["next_hearing_id"] == first
        assert page(staff)["hearings"][-1]["status"] == "adjourned"

    def test_a_date_already_in_the_calendar_is_used(self, staff):
        h, there = hearing(staff, PAST), hearing(staff, SOON, item_no="9")
        assert after(staff, h, next_date=SOON)["next_hearing_id"] == there["id"]
        assert len(page(staff)["hearings"]) == 2

    def test_correcting_an_old_hearing_leaves_the_later_ones(self, staff):
        first = hearing(staff, "2026-01-05")
        second = {"id": after(staff, first, outcome="Adjourned", next_date=PAST)["next_hearing_id"]}
        after(staff, second, outcome="Notice", next_date=SOON)
        assert after(staff, first, outcome="Adjourned by the court", next_date=PAST)["next_hearing_id"] == second["id"]
        found = page(staff)["hearings"]
        assert [x["event_date"] for x in found] == [SOON, PAST, "2026-01-05"]
        assert (found[1]["outcome"], found[1]["status"], found[2]["outcome"]) == ("Notice", "adjourned", "Adjourned by the court")

    def test_what_has_to_be_done_can_be_corrected(self, staff):
        h, other = hearing(staff, PAST), hearing(staff, SOON)
        after(staff, h, steps=[{"what": "File proces fee", "who": "Us", "due": SOON}])
        step = page(staff)["steps"][0]
        after(staff, h, steps=[{"id": step["id"], "what": "File process fee", "who": "Clerk", "due": LATER}])
        found = page(staff)["steps"]
        assert [(s["id"], s["what"], s["who"], s["due"]) for s in found] == [(step["id"], "File process fee", "Clerk", LATER)]
        after(staff, other, 404, steps=[{"id": step["id"], "what": "Not its own", "due": LATER}])
        assert "File process fee" in after(staff, h, 400, steps=[{"id": step["id"], "what": ""}])["msg"]
        assert page(staff)["steps"] == found

    def test_the_order_follows_a_corrected_date(self, staff, root):
        h = hearing(staff, "2026-06-12")
        staff.post(f"/api/case/hearing/{h['id']}/order", headers=CSRF,
                   data={"file": (io.BytesIO(b"%PDF-1.4\n%%EOF\n"), "o.pdf")})
        call(staff, "put", f"/api/calendar/events/{h['id']}", event_date="2026-06-11")
        rel = page(staff)["hearings"][0]["order_rel"]
        assert rel.endswith("Order dated 11-06-2026 - Alpha v. Beta.pdf") and (root / rel).is_file()

    def test_undoing_a_deletion_ties_everything_together_again(self, staff):
        h = hearing(staff, PAST)
        following = after(staff, h, outcome="Notice", next_date=SOON, steps=[{"what": "File reply"}])["next_hearing_id"]
        before = page(staff)
        gone = lambda i: call(staff, "delete", f"/api/calendar/events/{i}")["undo"]
        back = lambda undo: call(staff, "post", "/api/calendar/events/restore", undo=undo)
        for i in (h["id"], following):
            back(gone(i))
            assert [(x["id"], x["related_event_id"]) for x in page(staff)["hearings"]] == [(following, None), (h["id"], following)]
            assert page(staff)["steps"] == before["steps"]
        first, second = gone(h["id"]), gone(following)      # both, and back in the wrong order
        back(first), back(second)
        assert len(page(staff)["hearings"]) == 2

    def test_a_decided_case_has_no_next_date(self, staff):
        after(staff, hearing(staff, PAST), outcome="Allowed")
        assert page(staff)["hearings"][0]["status"] == "done" and page(staff)["next_hearing"] is None

    def test_what_is_refused(self, staff):
        h = hearing(staff, PAST)
        assert "after this hearing" in after(staff, h, 400, next_date=PAST)["msg"]
        assert "File reply" in after(staff, h, 400, steps=[{"what": "File reply"}])["msg"]
        after(staff, h, 400, next_date="2026-02-31")
        after(staff, {"id": 999}, 404)
        assert page(staff)["steps"] == []

    def test_the_order_is_kept_and_read(self, staff, root):
        from reportlab.pdfgen import canvas

        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        c.drawString(72, 700, "Issue notice, returnable in four weeks.")
        c.save()
        h = hearing(staff, "2026-06-12")
        send = lambda data, name="order.pdf": staff.post(
            f"/api/case/hearing/{h['id']}/order", data={"file": (io.BytesIO(data), name)}, headers=CSRF)
        r = send(buf.getvalue()).get_json()
        assert r["text"] == "Issue notice, returnable in four weeks."
        assert r["rel"] == "2026/Jun/Alpha v. Beta/Judgments & Orders/Order dated 12-06-2026 - Alpha v. Beta.pdf"
        assert (root / r["rel"]).is_file() and page(staff)["hearings"][0]["order_rel"] == r["rel"]
        assert send(b"hello", "order.txt").status_code == 400 and send(b"hello").status_code == 400

    def test_the_order_goes_where_the_orders_are(self, staff, root):
        (root / "/".join(KEY) / "Anticipatory Bail/Judgments & Orders").mkdir()
        h = hearing(staff, PAST)
        r = staff.post(f"/api/case/hearing/{h['id']}/order", headers=CSRF,
                       data={"file": (io.BytesIO(b"%PDF-1.4\n%%EOF\n"), "o.pdf")}).get_json()
        assert "Anticipatory Bail/Judgments & Orders" in r["rel"] and r["text"] == ""


class TestNext:
    def test_soonest_first_then_by_item(self, staff):
        hearing(staff, LATER), hearing(staff, SOON, item_no="22"), hearing(staff, SOON, item_no="9", case=OTHER)
        hearing(staff, PAST)
        out = call(staff, "get", "/api/hearings/next")
        assert [(h["event_date"], h["item_no"]) for h in out["hearings"]] == [(SOON, "9"), (SOON, "22"), (LATER, None)]
        assert call(staff, "get", "/api/hearings/next", limit=1)["total"] == 3

    def test_a_hearing_today_counts_and_a_finished_one_does_not(self, staff):
        h = hearing(staff, TODAY)
        assert call(staff, "get", "/api/hearings/next")["total"] == 1
        after(staff, h, outcome="Heard")
        assert call(staff, "get", "/api/hearings/next")["total"] == 0

    def test_a_case_whose_folder_is_gone_is_left_out(self, staff, root):
        hearing(staff)
        (root / "/".join(KEY)).rename(root / "elsewhere")
        assert call(staff, "get", "/api/hearings/next")["total"] == 0


class TestPage:
    def test_it_brings_the_case_together(self, staff):
        hearing(staff, PAST), hearing(staff, LATER), hearing(staff, SOON)
        p = page(staff)
        assert (p["category"], p["our_party"], p["brief"]) == ("Criminal", "Petitioner", None)
        assert [h["event_date"] for h in p["hearings"]] == [LATER, SOON, PAST]
        assert p["next_hearing"]["event_date"] == SOON
        assert [f["name"] for f in p["files"]] == ["petition.pdf"]

    @pytest.mark.parametrize("text", ["not json", "[]", '{"Court of Origin": "Delhi"}', None])
    def test_a_note_edited_by_hand_does_not_break_it(self, staff, root, text):
        path = root / "/".join(KEY) / "Note.json"
        path.unlink() if text is None else path.write_text(text)
        assert page(staff)["court"]["court"] == ""


class TestSearch:
    @staticmethod
    def names(client, q, url="/search", **more):
        return [c["case"] for c in call(client, "get", url, q=q, **more)["results" if url == "/search" else "cases"]]

    @pytest.mark.parametrize("typed", ["678/2026", "SLP (Crl.) 678/2026", "slp crl 678/2026", "slp 678", "12345/2026",
                                       "SCIN010123452026", "scin01 012345 2026"])
    def test_a_case_is_found_by_any_of_its_numbers(self, staff, typed):
        note(staff, **SLP)
        note(staff, case=OTHER, case_no="CS 1/2025")
        for url in ("/search", "/api/cases/search"):
            assert self.names(staff, typed, url) == ["Alpha v. Beta"], url

    @pytest.mark.parametrize("typed", ["slp 67x", "2027", "999/2026", "alpha delta"])
    def test_what_does_not_match(self, staff, typed):
        note(staff, **SLP)
        assert self.names(staff, typed) == []

    @pytest.mark.parametrize("typed", ["beta alpha", "ALPHA", "supreme alpha", "ravi", "exemption beta", "justice b", "alpha petition"])
    def test_words_in_any_order_from_anywhere(self, staff, typed):
        note(staff, **SLP)
        note(staff, "parties", name="Ravi Kumar")
        note(staff, "applications", title="Exemption from Surrender")
        (hit,) = [r for r in call(staff, "get", "/search", q=typed)["results"] if r["case"] == "Alpha v. Beta"]
        assert set(hit) >= {"rel", "path", "year", "month", "found"}

    def test_it_says_what_matched_and_puts_names_first(self, staff):
        note(staff, **SLP)
        note(staff, "parties", case=OTHER, name="Alpha Industries")
        got = call(staff, "get", "/search", q="alpha")["results"]
        assert [(r["case"], r["found"]) for r in got] == [("Alpha v. Beta", ""), ("Gamma v. Delta", "Alpha Industries")]
        assert call(staff, "get", "/search", q="678/2026")["results"][0]["found"] == SLP["case_no"]
        assert {r["found"] for r in call(staff, "get", "/search", q="petition")["results"]} == {"petition.pdf"}

    def test_the_other_boxes_still_narrow_it(self, staff):
        assert self.names(staff, "", year="2025") == ["Gamma v. Delta"]
        assert self.names(staff, "", party="gam") == ["Gamma v. Delta"]
        assert len(self.names(staff, "")) == 2


class TestFollowing:
    def test_renaming_a_case_keeps_everything(self, admin):
        note(admin, **SLP), note(admin, "parties", name="Ravi"), hearing(admin)
        call(admin, "post", "/api/rename-case", **CASE, new_name="Alpha v. Beta & Ors")
        p = page(admin, {**CASE, "case": "Alpha v. Beta & Ors"})
        assert p["court"]["cnr"] == SLP["cnr"] and p["next_hearing"]["court"]["cnr"] == SLP["cnr"]
        assert p["parties"][0]["name"] == "Ravi"

    def test_the_bin_keeps_everything_and_undo_and_redo_work(self, admin, db):
        note(admin, **SLP), note(admin, "parties", name="Ravi"), hearing(admin, item_no="14")
        call(admin, "post", "/api/report", **CASE, report={"notes": "Ours"})
        count = lambda: [db.execute(f"SELECT COUNT(*) FROM {k.table}").fetchone()[0] for k in court.KINDS.values()]
        op = call(admin, "post", "/api/files/delete", rels=["/".join(KEY)])["op"]
        assert not any(count())
        call(admin, "post", "/api/files/undo", op=op)
        assert page(admin)["reports"][0]["id"] and count() == [1, 1, 0, 0, 1]
        call(admin, "post", "/api/files/undo", op=op, redo=True)
        assert not any(count())
        call(admin, "post", "/api/files/restore", tokens=[call(admin, "get", "/api/files/bin")["items"][0]["token"]])
        p = page(admin)
        assert p["court"]["cnr"] == SLP["cnr"] and p["next_hearing"]["item_no"] == "14" and p["parties"]


def words_in(pdf):
    from pdfminer.high_level import extract_text

    return " ".join(extract_text(io.BytesIO(pdf)).split())


class TestReport:
    @pytest.fixture
    def known(self, staff):
        note(staff, **SLP)
        note(staff, "parties", name="State of Delhi", notice=PAST, served=SOON)
        note(staff, "parties", name="Never Noticed")
        note(staff, "applications", title="Bail", main=True)
        note(staff, "applications", title="Exemption", number="I.A. 1/2026", status="Allowed")
        note(staff, "applications", title="Documents", number="I.A. 2/2026", status="Pending")
        after(staff, hearing(staff, PAST), outcome="Notice issued", order_text="Issue notice.\nNo coercive steps.",
              next_date=SOON, next_purpose="Arguments", steps=[{"what": "File process fee", "who": "Us", "due": TODAY}])
        return staff

    def report(self, client, **more):
        return call(client, "get", "/api/report", **CASE, **more)["report"]

    def test_it_fills_itself_in(self, known):
        r = self.report(known)
        assert (r["court"], r["listed_on"], r["this_time"]) == (SLP["court"], reports.dmy(SOON), "Arguments")
        assert r["bench"] == "Justice A, Justice B"
        assert r["hearings"] == [{"date": reports.dmy(PAST), "happened": "Notice issued",
                                  "order": "Issue notice.\nNo coercive steps."}]
        assert r["steps"] == [{"what": "File process fee", "who": "Us", "due": reports.dmy(TODAY), "position": "Pending"}]
        assert [p["name"] for p in r["parties"]] == ["State of Delhi"]
        assert [a["number"] for a in r["applications"]] == ["I.A. 2/2026"]

    def test_a_step_that_was_done_says_so(self, known):
        step = page(known)["steps"][0]
        call(known, "put", f"/api/calendar/events/{step['id']}", status="done", filed_on=TODAY)
        assert self.report(known)["steps"][0]["position"] == f"Done on {reports.dmy(TODAY)}"

    def test_a_bare_adjournment_brings_the_last_real_order(self, known):
        middle = (date.today() - timedelta(days=5)).isoformat()
        after(known, hearing(known, middle), outcome="Adjourned", next_date=SOON)
        assert [h["happened"] for h in self.report(known)["hearings"]] == ["Adjourned", "Notice issued"]

    def test_a_program_needs_to_send_only_what_it_wants_changed(self, known, root):
        out = call(known, "post", "/api/report", **CASE, report={"notes": "Press for parity.", "nonsense": 1})
        assert out["rel"] == f"2026/Jun/Alpha v. Beta/Office Reports/Office Report {reports.dmy(SOON)} - Alpha v. Beta.pdf"
        text = words_in((root / out["rel"]).read_bytes())
        for wanted in ("SUPREME COURT OF INDIA", "SLP (Crl.) 678/2026", "Justice A, Justice B", "Notice issued",
                       "No coercive steps.", "File process fee", "Arguments", "State of Delhi", "I.A. 2/2026", "Press for parity."):
            assert wanted in text, wanted
        assert "Rejoinder" not in text and "Exemption" not in text and "nonsense" not in out["report"]

    def test_it_works_with_nothing_but_a_date(self, staff, root):
        assert "next date" in call(staff, "post", "/api/report", 400, **CASE)["msg"]
        out = call(staff, "post", "/api/report", **CASE, report={"listed_on": "28/12/2026"})
        text = words_in((root / out["rel"]).read_bytes())
        assert text.startswith("28-12-2026 ") and "1." not in text and "Bench" not in text

    def test_doing_it_again_keeps_the_older_one_as_a_version(self, known):
        first = call(known, "post", "/api/report", **CASE, report={"notes": "One", "this_time": "Final hearing"})
        assert self.report(known)["notes"] == "One" and self.report(known)["this_time"] == "Final hearing"
        second = call(known, "post", "/api/report", **CASE, report={"notes": "Two"})
        assert first["id"] == second["id"]
        listed = page(known)["reports"]
        assert [(r["id"], r["listed_on"]) for r in listed] == [(first["id"], SOON)]
        assert len(call(known, "get", "/api/files/versions", rel=listed[0]["rel"])["versions"]) == 2
        assert self.report(known, id=first["id"])["notes"] == "Two"

    def test_a_long_table_starts_where_there_is_room(self):
        import re

        pdf = reports.report_pdf(reports.clean({"listed_on": "28-12-2026", "title": "A v. B", "parties": [
            {"name": f"Respondent {n}", "notice": "01-12-2026"} for n in range(60)]}))
        first = words_in(pdf).split("Page 1")[0]
        assert "Notice and Replies" in first and len(re.findall("Respondent ", first)) > 20

    def test_the_date_and_court_come_first(self):
        text = words_in(reports.report_pdf(reports.clean({
            "listed_on": "28-12-2026", "court": "Delhi High Court", "title": "A v. B",
            "court_room": "3", "item_no": "14", "bench": "Justice P, Justice Q"})))
        order = [text.index(x) for x in ("28-12-2026", "Court 3", "Item 14", "DELHI HIGH COURT", "OFFICE REPORT", "Bench: Justice P, Justice Q")]
        assert order == sorted(order)

    @pytest.mark.parametrize("bad", [{"listed_on": "soon"}, {"steps": "all"}, {"steps": [1]}, {"notes": "x" * 20001}])
    def test_what_is_refused(self, known, bad):
        call(known, "post", "/api/report", 400, **CASE, report=bad)

    def test_markup_is_only_text(self, known, root):
        out = call(known, "post", "/api/report", **CASE, report={"notes": "<b>x</b> & <img src=y> ₹5"})
        assert "<b>x</b> & <img src=y> Rs. 5" in words_in((root / out["rel"]).read_bytes())

    def test_a_long_order_runs_over_pages(self, known, root):
        order = "\n".join(f"{n}. The parties shall complete their pleadings within the time given." for n in range(90))
        out = call(known, "post", "/api/report", **CASE, report={"hearings": [{"date": "01-01-2026", "order": order}]})
        assert "Page 3" in words_in((root / out["rel"]).read_bytes())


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
    assert "item_no" not in {r["name"] for r in conn.execute("PRAGMA table_info(case_events)")}
    D._ensure_schema(conn)
    court.save(conn, "court", KEY, SLP)
    assert court.next_hearings(conn, SOON)[0]["court"]["case_no"] == SLP["case_no"]


def test_opening_it_together_upgrades_it_once(app):
    import threading

    from services import db as D

    conn = D.open_app_db_direct()
    for table in ("case_court", "case_parties", "case_applications", "case_links", "case_reports"):
        conn.execute(f"DROP TABLE {table}")
    for column in ("item_no", "court_room", "bench", "order_text", "by_whom"):
        conn.execute(f"ALTER TABLE case_events DROP COLUMN {column}")
    conn.execute("UPDATE app_meta SET value = '13' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    wrong, together = [], threading.Barrier(8)

    def go():
        together.wait()
        try:
            D.open_app_db_direct().close()
        except Exception as exc:
            wrong.append(exc)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wrong == []


class TestWhatAProgramMaySend:
    """An AI is not held to the boxes of a form."""

    def test_numbers_and_lists_that_make_sense_are_taken(self, staff):
        note(staff, case={**CASE, "year": int(CASE["year"])}, bench=["Justice P", "Justice Q"], case_no=7)
        court_now = page(staff)["court"]
        assert (court_now["judges"], court_now["case_no"]) == (["Justice P", "Justice Q"], "7")

    @pytest.mark.parametrize("given", [{"name": {"a": 1}}, {"name": ["a"]}, {"id": "5", "name": "x"}, {"id": True, "name": "x"}])
    def test_what_does_not_is_refused_and_nothing_is_added(self, staff, given):
        note(staff, "parties", 400, **given)
        assert page(staff)["parties"] == []

    def test_an_impossible_id_is_not_found(self, staff):
        note(staff, "parties", 404, id=10 ** 30, name="x")
        call(staff, "delete", f"/api/case/parties/{10 ** 30}", 404)

    def test_the_same_for_a_hearing(self, staff):
        h = hearing(staff, PAST)
        after(staff, h, 400, steps=5)
        after(staff, h, 400, next_date=[1])
        for bad in ({"event_date": None}, {"event_date": 5}, {"purpose": []}, {"bench": {"a": 1}}):
            call(staff, "put", f"/api/calendar/events/{h['id']}", 400, **bad)
        assert page(staff)["hearings"][0]["event_date"] == PAST


def test_an_upgrade_is_kept_without_another_save(app):
    from services import db as D

    conn = D.open_app_db_direct()
    conn.execute("UPDATE app_meta SET value = '13' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    conn = D.open_app_db_direct()
    assert not conn.in_transaction
    conn.close()
    import sqlite3

    kept = sqlite3.connect(D._app_db_path()).execute("SELECT value FROM app_meta WHERE key = 'schema_version'").fetchone()
    assert kept[0] == str(D._SCHEMA_VERSION)


class TestPages:
    @pytest.mark.parametrize("url", ["/case", "/report"])
    def test_a_case_has_a_page(self, staff, url):
        r = staff.get(url, query_string=CASE)
        assert r.status_code == 200 and b"Alpha v. Beta" in r.data

    @pytest.mark.parametrize("case", [{**CASE, "case": "Nobody v. None"}, {**CASE, "year": ".."}, {}])
    def test_a_case_that_is_not_there_goes_home(self, staff, case):
        r = staff.get("/case", query_string=case)
        assert r.status_code == 302 and r.headers["Location"] == "/"

    def test_an_intern_has_no_case_page(self, staff, test_user, db):
        make_intern(staff, test_user, db)
        r = staff.get("/case", query_string=CASE)
        assert r.status_code in (302, 403) and b"case-page" not in r.data

    def test_a_name_cannot_carry_markup(self, staff, root):
        name = "A' onload=1 & B v. C"
        (root / "2026/Jun" / name).mkdir()
        r = staff.get("/case", query_string={**CASE, "case": name})
        assert r.status_code == 200 and b'data-case="A&#39; onload=1 &amp; B v. C"' in r.data


def test_the_digest_says_where_a_hearing_is(staff, db):
    from services.digest import build_digest_body, build_digest_pdf, collect_digest_data

    note(staff, **SLP)
    hearing(staff, on=date.today().isoformat(), item_no="14", court_room="3", purpose="Arguments")
    data = collect_digest_data(db, date.today())
    assert "Arguments, Item 14, SLP (Crl.) 678/2026, Supreme Court of India, Court 3" in build_digest_body(data, date.today())
    assert build_digest_pdf(data, date.today())[:4] == b"%PDF"
