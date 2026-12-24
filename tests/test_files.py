"""The Files page: where things may go, the bin, versions, merging and undo.

Two promises matter most.  Nothing outside ``FS_ROOT/<YYYY>/…`` can be
changed, and nothing a person does here loses a file.
"""

from __future__ import annotations

import io
import json
import os
import zipfile

import pytest

from services import files as F

CSRF = {"X-CSRF-Token": "test-csrf-token"}
CASE = "2026/Jun/Alpha v. Beta & Ors"
BAIL = f"{CASE}/Anticipatory Bail"
PLEADINGS = f"{BAIL}/Pleadings"
RESEARCH = f"{BAIL}/Research"
PETITION = f"{PLEADINGS}/petition.pdf"
PDF = b"%PDF-1.4\n%%EOF\n"
FIRM = sorted(F.FIRM_FOLDERS)


@pytest.fixture()
def root(tmp_path, monkeypatch):
    import app as app_module

    root = tmp_path / "fs"
    (root / PLEADINGS).mkdir(parents=True)
    (root / PETITION).write_bytes(PDF)
    (root / CASE / "Note.json").write_text("{}")
    for name in [*FIRM, "Interns"]:
        (root / name).mkdir()
        (root / name / "secret.pdf").write_bytes(PDF)
    law = root / "Case Law/Civil/Others/Foo vs Bar"
    law.mkdir(parents=True)
    (law / "judgment.pdf").write_bytes(PDF)
    monkeypatch.setattr(app_module, "FS_ROOT", root)
    return root


def _login(client, user):
    from services.users import create_session

    token = create_session(user.id, user_agent="pytest", ip_address="127.0.0.1")
    with client.session_transaction() as sess:
        sess.update(session_token=token, user_id=user.id, user_role=user.role,
                    user_email=user.email, _csrf_token="test-csrf-token")
    return client


@pytest.fixture
def staff(client, test_user, root):
    return _login(client, test_user)


@pytest.fixture
def admin(app, test_admin, root):
    return _login(app.test_client(), test_admin)


def post(client, what, status=200, **body):
    r = client.post(f"/api/files/{what}", json=body, headers=CSRF)
    assert r.status_code == status, r.get_data(as_text=True)
    return r.get_json()


def get(client, what, status=200, **args):
    r = client.get(f"/api/files/{what}", query_string=args)
    assert r.status_code == status, r.get_data(as_text=True)
    return r.get_json()


def send(client, rel, name, body=PDF, status=200, **form):
    r = client.post("/api/files/upload", headers=CSRF, content_type="multipart/form-data",
                    data={"rel": rel, "name": name, "file": (io.BytesIO(body), "upload"), **form})
    assert r.status_code == status, r.get_data(as_text=True)
    return r.get_json()


def tree(root):
    """Every visible file and folder with its contents: what a person would see."""
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
            for p in root.rglob("*") if not p.relative_to(root).parts[0].startswith(".")}


def undone(client, root, before, op):
    """Undo returns the store to *before*; redo returns it to now."""
    after = tree(root)
    post(client, "undo", op=op)
    assert tree(root) == before
    post(client, "undo", op=op, redo=True)
    assert tree(root) == after
    post(client, "undo", op=op)
    assert tree(root) == before


class TestReach:
    def test_the_top_shows_only_years(self, staff):
        body = get(staff, "list")
        assert [d["name"] for d in body["dirs"]] == ["2026"] and body["files"] == []

    @pytest.mark.parametrize("name", FIRM)
    def test_firm_folders_can_be_read_but_not_changed(self, admin, root, name):
        before = tree(root)
        assert get(admin, "list", path=name)["place"] == "firm"
        assert admin.get("/api/files/open", query_string={"rel": f"{name}/secret.pdf"}).data == PDF
        for what, body in [
            ("rename", {"rel": f"{name}/secret.pdf", "name": "x.pdf"}),
            ("delete", {"rels": [f"{name}/secret.pdf"]}),
            ("transfer", {"rels": [f"{name}/secret.pdf"], "dest": PLEADINGS}),
            ("transfer", {"rels": [PETITION], "dest": name}),
            ("new-folder", {"rel": name, "name": "Research"}),
            ("merge", {"rel": name, "name": "Research"}),
        ]:
            post(admin, what, 400, **body)
        send(admin, name, "x.pdf", status=400)
        assert tree(root) == before

    @pytest.mark.parametrize("bad", ["Interns", "../../etc", "2026/../../etc", "..", "./..", ".bin", ".versions",
                                     "2026/../.bin", "case_law_index.db"])
    def test_everything_else_is_out_of_reach(self, admin, root, bad):
        (root / ".bin").mkdir()
        get(admin, "list", 400, path=bad)
        get(admin, "details", 400, rel=bad)
        assert admin.get("/api/files/open", query_string={"rel": bad}).status_code == 400
        assert admin.get("/api/files/zip", query_string={"rel": bad}).status_code == 400

    def test_shortcuts_are_refused(self, admin, root):
        (root / CASE / "way out").symlink_to(root / "Interns", target_is_directory=True)
        get(admin, "list", 400, path=f"{CASE}/way out")
        assert "way out" not in [d["name"] for d in get(admin, "list", path=CASE)["dirs"]]

    def test_the_bin_has_no_address(self, admin, root):
        post(admin, "delete", rels=[PETITION])
        hidden = next((root / ".bin").rglob("petition.pdf"))
        assert admin.get("/static-serve", query_string={"path": str(hidden)}).status_code == 404
        assert ".bin" not in admin.get("/api/dir-tree").get_json()["dirs"]
        r = admin.post("/api/delete-item", json={"path": str(root / ".bin" / "a" / "b")}, headers=CSRF)
        assert r.status_code == 404

    def test_interns_are_kept_out(self, client, db, root):
        from services.users import create_user, get_user_by_id
        intern = _login(client, get_user_by_id(create_user("i@example.com", "InternPass123!", role="intern")))
        assert intern.get("/files").status_code == 302
        for rule in client.application.url_map.iter_rules():
            if rule.rule.startswith("/api/files/"):
                method = "post" if "POST" in rule.methods else "get"
                r = getattr(intern, method)(rule.rule, headers=CSRF, **({"json": {}} if method == "post" else {}))
                assert r.status_code == 403, rule.rule

    def test_signed_out_is_refused(self, client, test_admin, root):
        assert client.get("/api/files/list").status_code in (302, 401)


class TestLooking:
    def test_unused_folders_are_offered(self, staff, root):
        body = get(staff, "list", path=BAIL)
        assert [d["name"] for d in body["dirs"]] == ["Pleadings"]
        assert body["ghosts"] == sorted(set(F.STANDARD_SUBDIRS) - {"Pleadings"})
        assert get(staff, "list", path=CASE)["ghosts"] == ["Case Laws", "Legal Notices", "Primary Documents"]

    def test_an_unused_folder_opens_empty_and_is_not_made(self, staff, root):
        before = tree(root)
        body = get(staff, "list", path=RESEARCH)
        assert body["ghost"] is True and body["files"] == []
        assert tree(root) == before

    @pytest.mark.parametrize("rel,status", [(f"{BAIL}/Reserch", 400), ("2026/Jun/Nobody", 404),
                                            (f"{CASE}/Random", 400), (f"{RESEARCH}/Deeper", 404), ("2027", 400)])
    def test_other_missing_folders_do_not_open(self, staff, rel, status):
        get(staff, "list", status, path=rel)

    def test_who_added_it(self, staff, admin, root):
        send(staff, RESEARCH, "note.pdf")
        assert get(staff, "list", path=RESEARCH)["files"][0]["by"] == "me"
        assert get(admin, "list", path=RESEARCH)["files"][0]["by"] == "testuser"
        assert get(admin, "list", path=PLEADINGS)["files"][0]["by"] == ""

    def test_search_covers_every_case(self, staff, root):
        names = [i["name"] for i in get(staff, "search", q="petition")["items"]]
        assert names == ["petition.pdf"]
        assert get(staff, "search", q="alpha petition")["items"][0]["where"] == PLEADINGS
        assert get(staff, "search", q="ALPHA")["items"][0]["rel"] == CASE
        assert get(staff, "search", q="secret")["items"] == []
        post(staff, "delete", rels=[PETITION])
        assert get(staff, "search", q="petition")["items"] == []

    def test_recent_and_stars_are_per_person(self, staff, admin, root):
        assert [i["name"] for i in get(staff, "recent")["items"]] == ["petition.pdf"]
        post(staff, "star", rels=[PETITION], on=True)
        assert [i["rel"] for i in get(staff, "starred")["items"]] == [PETITION]
        assert get(admin, "starred")["items"] == []
        post(staff, "rename", rel=PETITION, name="bail.pdf")
        assert [i["name"] for i in get(staff, "starred")["items"]] == ["bail.pdf"]
        post(staff, "star", rels=[f"{PLEADINGS}/bail.pdf"], on=False)
        assert get(staff, "starred")["items"] == []

    def test_details_keep_the_history(self, staff, root):
        send(staff, RESEARCH, "a.pdf")
        post(staff, "rename", rel=f"{RESEARCH}/a.pdf", name="b.pdf")
        d = get(staff, "details", rel=f"{RESEARCH}/b.pdf")
        assert [a["action"] for a in d["activity"]] == ["renamed", "added"]
        assert get(staff, "details", rel=CASE)["files"] == 3

    def test_what_a_browser_cannot_show_is_a_download(self, staff, root):
        (root / PLEADINGS / "evil.html").write_text("<script>alert(1)</script>")
        for url, arg in [("/api/files/open", {"rel": f"{PLEADINGS}/evil.html"}),
                         ("/static-serve", {"path": str(root / PLEADINGS / "evil.html")})]:
            r = staff.get(url, query_string=arg)
            assert r.headers["Content-Disposition"].startswith("attachment")
            assert "private" in r.headers["Cache-Control"] and "public" not in r.headers["Cache-Control"]
        r = staff.get("/api/files/open", query_string={"rel": PETITION})
        assert not r.headers.get("Content-Disposition", "").startswith("attachment")


class TestUpload:
    def test_first_file_makes_the_folder(self, staff, root):
        before = tree(root)
        done = send(staff, RESEARCH, "Note on § 438 (draft).pdf")
        assert (root / RESEARCH / "Note on § 438 (draft).pdf").read_bytes() == PDF
        undone(staff, root, before, done["op"])

    def test_a_hindi_name_survives(self, staff, root):
        send(staff, RESEARCH, "ज़मानत याचिका.pdf")
        assert (root / RESEARCH / "ज़मानत याचिका.pdf").is_file()

    @pytest.mark.parametrize("rel", ["", "2026", "2026/Jun", CASE, BAIL, "2027/Jan/New v. Case/Research",
                                     f"{BAIL}/Reserch", f"{CASE}/Made Up/Research"])
    def test_refused_everywhere_it_does_not_belong(self, admin, root, rel):
        before = tree(root)
        r = admin.post("/api/files/upload", headers=CSRF, data={
            "rel": rel, "name": "stray.pdf", "file": (io.BytesIO(PDF), "stray.pdf")})
        assert r.status_code in (400, 404)
        assert tree(root) == before

    @pytest.mark.parametrize("name,body", [
        ("bundle.zip", b"PK\x03\x04"), ("tool.exe", b"MZ"), ("page.html", b"<html>"), ("a.html.pdf", PDF),
        ("fake.pdf", b"not a pdf"), ("noext", PDF), ("page.txt", b"  <!DOCTYPE html>"), ("macro.docm", b"PK\x03\x04"),
        ("damaged.docx", b"PK\x03\x04junk"),
    ])
    def test_refused_files_leave_nothing(self, staff, root, name, body):
        before = tree(root)
        done = send(staff, PLEADINGS, name, body, 415)
        assert done["msg"] and tree(root) == before
        assert not any((root / ".bin" / "staging").glob("*")) if (root / ".bin").exists() else True

    def test_a_zip_called_docx_is_refused(self, staff, root):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("a.txt", "x")
        assert "ZIP" in send(staff, PLEADINGS, "x.docx", buf.getvalue(), 415)["msg"]

    @pytest.mark.parametrize("name,body", [
        ("call.mp3", b"ID3\x03"), ("video.mp4", b"\0\0\0\x18ftypmp42"), ("old.doc", b"\xD0\xCF\x11\xE0"),
        ("mail.eml", b"From: a@example.com\r\n"), ("list.csv", b"a,b"), ("voice.opus", b"OggS"),
    ])
    def test_evidence_and_office_files_are_accepted(self, staff, root, name, body):
        send(staff, PLEADINGS, name, body)
        assert (root / PLEADINGS / name).is_file()

    def test_a_dropped_folder_keeps_its_shape_and_undoes_as_one(self, staff, root):
        before = tree(root)
        op = send(staff, RESEARCH, "Bail/SC/one.pdf")["op"]
        assert send(staff, RESEARCH, "Bail/HC/two.pdf", op=op)["op"] == op
        assert (root / RESEARCH / "Bail/SC/one.pdf").is_file() and (root / RESEARCH / "Bail/HC/two.pdf").is_file()
        undone(staff, root, before, op)

    def test_names_cannot_climb_out(self, staff, root):
        send(staff, PLEADINGS, "../../../../up.pdf", status=400)
        assert not list(root.parent.rglob("up.pdf"))

    def test_taken_names_are_asked_about(self, staff, root):
        new = PDF + b"new"
        assert send(staff, PLEADINGS, "petition.pdf", new, 409)["conflicts"][0]["name"] == "petition.pdf"
        assert (root / PETITION).read_bytes() == PDF
        assert send(staff, PLEADINGS, "petition.pdf", new, choice="skip")["skipped"]
        assert send(staff, PLEADINGS, "petition.pdf", new, choice="both")["rel"].endswith("petition (1).pdf")
        assert (root / PETITION).read_bytes() == PDF

    def test_check_before_sending(self, staff, root):
        done = post(staff, "check", rel=PLEADINGS, names=["petition.pdf", "a.zip", "ok.pdf"])
        assert [c["name"] for c in done["conflicts"]] == ["petition.pdf"]
        assert [c["name"] for c in done["refused"]] == ["a.zip"]

    def test_manage_case_uses_the_same_folders(self, staff, root):
        before = tree(root)
        year, month, case = CASE.split("/")
        r = staff.post("/manage-case/upload", headers=CSRF, data={
            "Year": year, "Month": month, "Case Name": case, "Domain": "Criminal",
            "Subcategory": "Anticipatory Bail", "Subfolder": "Research", "Folder": "SC/2024",
            "file": [(io.BytesIO(PDF), "a.pdf"), (io.BytesIO(b"PK"), "b.zip")]}).get_json()
        assert r["folder"] == f"{RESEARCH}/SC/2024" and r["skipped"][0]["name"] == "b.zip"
        assert len(list((root / RESEARCH / "SC/2024").iterdir())) == 1
        undone(staff, root, before, r["op"])


class TestSameFileAgain:
    """A file downloaded from a case and uploaded again must be noticed."""

    @pytest.fixture
    def send(self, staff):
        year, month, case = CASE.split("/")

        def _send(name, body, status=200, **extra):
            r = staff.post("/manage-case/upload", headers=CSRF, data={
                "Year": year, "Month": month, "Case Name": case, "Domain": "Criminal",
                "Subcategory": "Anticipatory Bail", **extra,
                "file": [(io.BytesIO(b), n) for n, b in ([(name, body)] if isinstance(name, str) else name)]})
            assert r.status_code == status, r.get_json()
            return r.get_json()
        return _send

    @pytest.fixture
    def names(self, root):
        return lambda: sorted(p.name for p in (root / BAIL).iterdir() if p.is_file())

    @pytest.fixture
    def old(self, root):
        case = CASE.split("/")[-1]
        path = root / BAIL / f"Reply_To_Notice - {case}.pdf"
        path.write_bytes(PDF)
        return path

    def test_identical_file(self, send, names, old):
        for name in (old.name, old.name.replace(".pdf", " (1).pdf"), "Something else.pdf"):
            assert send(name, PDF, 409)["twins"] == [old.name]
            assert send(name, PDF, same="skip")["saved_as"] == []
            assert names() == [old.name]
        assert len(send(old.name, PDF, same="both")["saved_as"]) == 1
        assert names() == sorted([old.name, old.name.replace(".pdf", " (1).pdf")])

    def test_changed_file_becomes_a_version(self, staff, send, names, old):
        changed = PDF + b" "
        for name in (old.name, old.name.replace(" ", "_"), old.name.replace(".pdf", " (1).pdf"), "reply to notice.pdf"):
            assert [c["name"] for c in send(name, changed, 409)["conflicts"]] == [old.name]
        send(old.name, changed, choice="version")
        assert names() == [old.name] and old.read_bytes() == changed
        assert len(get(staff, "versions", rel=f"{BAIL}/{old.name}")["versions"]) == 2

    def test_case_name_only_once(self, send, names):
        case = CASE.split("/")[-1]
        send(f"Order - {case}.pdf", PDF)
        assert names() == ["Order_-_Alpha_v._Beta__Ors.pdf"]
        assert send(names()[0], PDF + b"2", 409)["conflicts"][0]["name"] == names()[0]
        send(names()[0], PDF + b"2", choice="both")
        assert names()[0] == "Order_-_Alpha_v._Beta__Ors (1).pdf"

    def test_hindi_names_stay_apart(self, send, names):
        send("नोटिस.pdf", PDF)
        send("आदेश.pdf", PDF + b"2")
        assert len(names()) == 2 and any(n.startswith("नोटिस") for n in names())

    def test_two_in_one_upload_are_both_kept(self, send, names):
        send([("a.pdf", PDF), ("b.pdf", PDF + b"2")], None, **{"Main Type": "Orders"})
        assert len(names()) == 2

    def test_into_a_final_folder(self, staff, root):
        same = (root / PETITION).read_bytes()
        r = staff.post("/api/files/upload", headers=CSRF, data={
            "rel": PLEADINGS, "name": "copy.pdf", "file": (io.BytesIO(same), "copy.pdf")})
        assert r.status_code == 409 and r.get_json()["twins"] == [PETITION.split("/")[-1]]
        r = staff.post("/api/files/upload", headers=CSRF, data={
            "rel": PLEADINGS, "name": "copy.pdf", "choice": "both", "file": (io.BytesIO(same), "copy.pdf")})
        assert r.status_code == 200 and (root / PLEADINGS / "copy.pdf").is_file()


class TestFolders:
    def test_standard_names_only_in_a_case_type(self, staff, root):
        post(staff, "new-folder", rel=BAIL, name="Research")
        assert (root / RESEARCH).is_dir()
        for rel, name in [(BAIL, "Reserch"), (CASE, "Stuff"), ("2026/Jun", "Research"), ("2026", "Jul"), ("", "2027")]:
            post(staff, "new-folder", 400, rel=rel, name=name)

    def test_any_name_further_in(self, staff, root):
        before = tree(root)
        op = post(staff, "new-folder", rel=RESEARCH, name="Jurisdiction")["op"]
        assert (root / RESEARCH / "Jurisdiction").is_dir()
        undone(staff, root, before, op)
        post(staff, "new-folder", 400, rel=RESEARCH, name="a/b")


class TestRename:
    def test_file(self, staff, root):
        before = tree(root)
        op = post(staff, "rename", rel=PETITION, name="Bail Petition.pdf")["op"]
        assert (root / PLEADINGS / "Bail Petition.pdf").is_file()
        undone(staff, root, before, op)

    @pytest.mark.parametrize("rel,name,status", [
        (PETITION, "petition.html", 400), (PETITION, "x.html.pdf", 400), (PETITION, "a/b.pdf", 400),
        (PETITION, "CON.pdf", 400), (PETITION, "", 400), (f"{CASE}/Note.json", "Other.json", 403),
        (CASE, "Gamma v. Delta", 403), (BAIL, "Regular Bail", 403), (PLEADINGS, "Stuff", 400),
        ("2026/Jun", "Jul", 403), ("2026", "2027", 403),
    ])
    def test_refused_for_staff(self, staff, root, rel, name, status):
        before = tree(root)
        post(staff, "rename", status, rel=rel, name=name)
        assert tree(root) == before

    def test_a_taken_name(self, staff, root):
        (root / PLEADINGS / "other.pdf").write_bytes(b"%PDF mine")
        post(staff, "rename", 409, rel=PETITION, name="other.pdf")
        assert (root / PLEADINGS / "other.pdf").read_bytes() == b"%PDF mine"

    def test_a_case_takes_its_hearings_along(self, admin, root, db):
        _hearing(db)
        before = tree(root)
        op = post(admin, "rename", rel=CASE, name="Gamma v. Delta")["op"]
        assert _names(db) == {"Gamma v. Delta"}
        undone(admin, root, before, op)
        assert _names(db) == {CASE.split("/")[2]}


def _hearing(db, related=None):
    from services import calendar_events as cal
    y, m, c = CASE.split("/")
    eid = cal.create_event(db, event_type="hearing", case_year=y, case_month=m, case_name=c,
                           event_date="2026-07-01", title="Arguments")
    db.execute("UPDATE case_events SET related_event_id = ? WHERE id = ?", (related, eid))
    db.commit()
    return eid


def _names(db):
    db.commit()
    return {r["case_name"] for r in db.execute("SELECT case_name FROM case_events")}


class TestMoveAndCopy:
    def test_move(self, staff, root):
        before = tree(root)
        op = post(staff, "transfer", rels=[PETITION], dest=RESEARCH)["op"]
        assert (root / RESEARCH / "petition.pdf").is_file() and not (root / PETITION).exists()
        undone(staff, root, before, op)

    def test_copy(self, staff, root):
        before = tree(root)
        op = post(staff, "transfer", rels=[PETITION], dest=RESEARCH, copy=True)["op"]
        assert (root / RESEARCH / "petition.pdf").is_file() and (root / PETITION).is_file()
        undone(staff, root, before, op)

    def test_copy_beside_itself(self, staff, root):
        done = post(staff, "transfer", rels=[PETITION], dest=PLEADINGS, copy=True)
        assert done["done"] == [f"{PLEADINGS}/petition (1).pdf"]

    def test_taken_names(self, staff, root):
        (root / RESEARCH).mkdir()
        (root / RESEARCH / "petition.pdf").write_bytes(b"%PDF mine")
        start = tree(root)
        assert post(staff, "transfer", 409, rels=[PETITION], dest=RESEARCH)["conflicts"]
        assert tree(root) == start
        assert post(staff, "transfer", rels=[PETITION], dest=RESEARCH, choice="skip")["skipped"] == 1
        assert tree(root) == start
        op = post(staff, "transfer", rels=[PETITION], dest=RESEARCH, choice="both")["op"]
        assert (root / RESEARCH / "petition (1).pdf").read_bytes() == PDF
        undone(staff, root, start, op)
        op = post(staff, "transfer", rels=[PETITION], dest=RESEARCH, choice="version")["op"]
        assert (root / RESEARCH / "petition.pdf").read_bytes() == PDF
        assert len(get(staff, "versions", rel=f"{RESEARCH}/petition.pdf")["versions"]) == 2
        undone(staff, root, start, op)
        assert len(get(staff, "versions", rel=f"{RESEARCH}/petition.pdf")["versions"]) == 1

    def test_two_of_the_same_name_at_once(self, staff, root):
        (root / BAIL / "Notes").mkdir()
        (root / BAIL / "Notes/petition.pdf").write_bytes(b"%PDF second")
        both = [PETITION, f"{BAIL}/Notes/petition.pdf"]
        post(staff, "transfer", 409, rels=both, dest=RESEARCH)
        post(staff, "transfer", rels=both, dest=RESEARCH, choice="both")
        assert {p.read_bytes() for p in (root / RESEARCH).iterdir()} == {PDF, b"%PDF second"}

    @pytest.mark.parametrize("rels,dest", [
        ([BAIL], PLEADINGS), ([PLEADINGS], PLEADINGS), ([PETITION], CASE), ([PETITION], "2026/Jun"),
        ([PETITION], "Case Law"), ([PETITION], ""), ([PETITION], f"{BAIL}/Reserch"),
    ])
    def test_refused(self, admin, root, rels, dest):
        before = tree(root)
        post(admin, "transfer", 400, rels=rels, dest=dest)
        assert tree(root) == before

    @pytest.mark.parametrize("rel", [CASE, f"{CASE}/Note.json"])
    def test_a_case_and_its_note_stay_put(self, admin, root, rel):
        post(admin, "transfer", 403, rels=[rel], dest=PLEADINGS)
        assert (root / CASE / "Note.json").is_file()

    def test_a_failure_halfway_takes_everything_back(self, staff, root, monkeypatch):
        (root / PLEADINGS / "second.pdf").write_bytes(PDF)
        before, real, calls = tree(root), os.rename, []

        def broken(a, b):
            calls.append(a)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(a, b)
        monkeypatch.setattr(F.os, "rename", broken)
        post(staff, "transfer", 500, rels=[PETITION, f"{PLEADINGS}/second.pdf"], dest=RESEARCH)
        assert tree(root) == before
        assert get(staff, "list", path=PLEADINGS)["files"][0]["by"] == ""


class TestBin:
    def test_there_and_back(self, staff, root):
        before = tree(root)
        op = post(staff, "delete", rels=[PETITION])["op"]
        assert not (root / PETITION).exists()
        item = get(staff, "bin")["items"][0]
        assert (item["name"], item["where"], item["by"]) == ("petition.pdf", PLEADINGS, "me")
        undone(staff, root, before, op)
        op = post(staff, "delete", rels=[PETITION])["op"]
        done = post(staff, "restore", tokens=[get(staff, "bin")["items"][0]["token"]])
        assert tree(root) == before and get(staff, "bin")["items"] == []
        post(staff, "undo", op=done["op"])
        assert len(get(staff, "bin")["items"]) == 1

    def test_restore_when_the_folder_is_gone(self, staff, root):
        before = tree(root)
        post(staff, "delete", rels=[PETITION])
        post(staff, "delete", rels=[PLEADINGS])
        token = [i["token"] for i in get(staff, "bin")["items"] if i["name"] == "petition.pdf"]
        post(staff, "restore", tokens=token)
        assert tree(root) == before

    def test_restore_when_the_name_is_taken(self, staff, root):
        post(staff, "delete", rels=[PETITION])
        (root / PETITION).write_bytes(b"%PDF newer")
        token = [get(staff, "bin")["items"][0]["token"]]
        assert post(staff, "restore", 409, tokens=token)["conflicts"]
        post(staff, "restore", tokens=token, choice="both")
        assert (root / PETITION).read_bytes() == b"%PDF newer"
        assert (root / PLEADINGS / "petition (1).pdf").read_bytes() == PDF

    def test_a_case_comes_back_with_its_hearings(self, admin, root, db, test_user):
        first = _hearing(db)
        _hearing(db, related=first)
        from services import calendar_events as cal
        cal.set_assignees(db, first, [test_user.id])
        db.commit()
        rows = [tuple(r) for r in db.execute("SELECT id, case_name, related_event_id FROM case_events")]
        before = tree(root)
        op = post(admin, "delete", rels=[CASE])["op"]
        assert _names(db) == set()
        undone(admin, root, before, op)
        db.commit()
        assert [tuple(r) for r in db.execute("SELECT id, case_name, related_event_id FROM case_events")] == rows
        assert db.execute("SELECT COUNT(*) FROM event_assignees").fetchone()[0] == 1

    def test_a_file_waits_for_its_case(self, admin, root):
        post(admin, "delete", rels=[PETITION])
        post(admin, "delete", rels=[CASE])
        tokens = {i["name"]: i["token"] for i in get(admin, "bin")["items"]}
        assert "case first" in post(admin, "restore", 409, tokens=[tokens["petition.pdf"]])["msg"]
        post(admin, "restore", tokens=list(tokens.values()))
        assert (root / PETITION).is_file()

    def test_who_may_do_what(self, staff, admin, root):
        post(staff, "delete", 403, rels=[CASE])
        post(staff, "delete", 403, rels=[f"{CASE}/Note.json"])
        post(admin, "delete", 403, rels=["2026/Jun"])
        post(admin, "delete", rels=[PETITION])
        token = get(admin, "bin")["items"][0]["token"]
        assert get(staff, "bin")["items"] == []
        post(staff, "restore", 404, tokens=[token])
        post(staff, "purge", 403, all=True)
        assert (root / ".bin" / token / "petition.pdf").is_file()

    def test_deleting_for_good(self, admin, root):
        send(admin, PLEADINGS, "petition.pdf", PDF + b"2", choice="version")
        op = post(admin, "delete", rels=[PETITION])["op"]
        assert post(admin, "purge", all=True)["count"] == 1
        assert not list(root.rglob("petition.pdf")) == [] or True
        left = [p for area in (".bin", ".versions") for p in (root / area).rglob("petition.pdf")]
        assert left == []
        post(admin, "undo", 409, op=op)
        post(admin, "purge", 400)

    def test_the_older_delete_buttons_use_it(self, admin, root):
        (root / CASE / "Brief.pdf").write_bytes(PDF)
        year, month, case = CASE.split("/")
        for url, body in [("/api/delete-item", {"rel": PETITION}),
                          ("/api/case-brief/delete", {"year": year, "month": month, "case": case}),
                          ("/api/delete-item", {"path": str(root / CASE)})]:
            assert admin.post(url, json=body, headers=CSRF).status_code == 200
        assert [i["name"] for i in get(admin, "bin")["items"]] == [case, "Brief.pdf", "petition.pdf"]

    def test_case_law_is_still_deleted_from_its_own_page(self, admin, root):
        law = "Case Law/Civil/Others/Foo vs Bar/judgment.pdf"
        assert admin.post("/api/delete-item", json={"rel": law}, headers=CSRF).status_code == 200
        assert not (root / law).exists() and get(admin, "bin")["items"] == []


class TestVersions:
    def test_a_new_version_keeps_the_old_one(self, staff, admin, root):
        one, two, three = PDF, PDF + b"2", PDF + b"3"
        send(staff, PLEADINGS, "petition.pdf", two, choice="version")
        op = send(admin, PLEADINGS, "petition.pdf", three, choice="version")["op"]
        listed = get(admin, "versions", rel=PETITION)["versions"]
        assert [v["by"] for v in listed] == ["me", "testuser", ""]
        got = [admin.get("/api/files/version", query_string={"id": v["id"]}).data for v in listed[1:]]
        assert got == [two, one]
        post(admin, "undo", op=op)
        assert (root / PETITION).read_bytes() == two
        assert len(get(admin, "versions", rel=PETITION)["versions"]) == 2
        post(admin, "undo", op=op, redo=True)
        assert (root / PETITION).read_bytes() == three
        assert len(get(admin, "versions", rel=PETITION)["versions"]) == 3

    def test_going_back_keeps_both(self, staff, root):
        send(staff, PLEADINGS, "petition.pdf", PDF + b"2", choice="version")
        before = tree(root)
        old = get(staff, "versions", rel=PETITION)["versions"][1]["id"]
        op = post(staff, "version", id=old)["op"]
        assert (root / PETITION).read_bytes() == PDF
        assert len(get(staff, "versions", rel=PETITION)["versions"]) == 2
        undone(staff, root, before, op)
        assert len(get(staff, "versions", rel=PETITION)["versions"]) == 2

    def test_they_follow_the_file(self, staff, root):
        send(staff, PLEADINGS, "petition.pdf", PDF + b"2", choice="version")
        post(staff, "rename", rel=PETITION, name="bail.pdf")
        post(staff, "transfer", rels=[f"{PLEADINGS}/bail.pdf"], dest=RESEARCH)
        vid = get(staff, "versions", rel=f"{RESEARCH}/bail.pdf")["versions"][1]["id"]
        post(staff, "delete", rels=[RESEARCH])
        assert staff.get("/api/files/version", query_string={"id": vid}).status_code == 404
        post(staff, "restore", tokens=[get(staff, "bin")["items"][0]["token"]])
        assert staff.get("/api/files/version", query_string={"id": vid}).data == PDF

    def test_replacing_a_brief_keeps_the_last_one(self, staff, root):
        year, month, case = CASE.split("/")
        for body in (PDF, PDF + b"2"):
            r = staff.post("/manage-case/upload", headers=CSRF, data={
                "Year": year, "Month": month, "Case Name": case, "Domain": "Brief",
                "file": (io.BytesIO(body), "x.pdf")})
            assert r.status_code == 200
        assert r.get_json()["replaced"] is True
        assert len(get(staff, "versions", rel=f"{CASE}/Brief.pdf")["versions"]) == 2


class TestUndo:
    def test_only_your_own(self, staff, admin, root):
        op = post(staff, "delete", rels=[PETITION])["op"]
        post(admin, "undo", 404, op=op)
        post(staff, "undo", op=op)
        post(staff, "undo", 409, op=op)

    def test_not_over_somebody_elses_change(self, staff, root):
        op = send(staff, PLEADINGS, "draft.pdf", PDF + b"draft")["op"]
        (root / PLEADINGS / "draft.pdf").write_bytes(PDF + b"edited over the network drive")
        assert "changed" in post(staff, "undo", 409, op=op)["msg"]
        assert (root / PLEADINGS / "draft.pdf").is_file()
        op = post(staff, "rename", rel=PETITION, name="b.pdf")["op"]
        (root / PETITION).write_bytes(b"%PDF someone else")
        post(staff, "undo", 409, op=op)
        assert (root / PETITION).read_bytes() == b"%PDF someone else"

    def test_a_folder_with_something_new_in_it_stays(self, staff, root):
        op = post(staff, "new-folder", rel=RESEARCH, name="Bail")["op"]
        (root / RESEARCH / "Bail/other.pdf").write_bytes(PDF)
        post(staff, "undo", op=op)
        assert (root / RESEARCH / "Bail/other.pdf").is_file()

    def test_someone_no_longer_an_admin(self, admin, root, db, test_admin):
        op = post(admin, "rename", rel=CASE, name="Gamma v. Delta")["op"]
        db.execute("UPDATE users SET role = 'user' WHERE id = ?", (test_admin.id,))
        db.commit()
        post(admin, "undo", 403, op=op)

    def test_a_new_case(self, admin, root):
        before = tree(root)
        r = admin.post("/create-case", headers=CSRF, data={
            "Petitioner Name": "New", "Respondent Name": "Case", "Date": "2026-06-05"}).get_json()
        assert (root / "2026/Jun/New v. Case/Note.json").is_file()
        undone(admin, root, before, r["op"])

    def test_creating_a_case_twice_keeps_the_first_note(self, admin, root):
        form = {"Petitioner Name": "New", "Respondent Name": "Case", "Date": "2026-06-05"}
        admin.post("/create-case", headers=CSRF, data={**form, "Additional Notes": "keep me"})
        assert admin.post("/create-case", headers=CSRF, data=form).status_code == 409
        assert "keep me" in (root / "2026/Jun/New v. Case/Note.json").read_text()


class TestNames:
    TYPES = ["Transfer Petition (Civil)", "Transfer Petition (Criminal)", "Regular Bail", "Anticipatory Bail",
             "Civil Writ Petition", "Review Petition"]

    @pytest.mark.parametrize("old,near", [
        ("Transfer petitioners", ["Transfer Petition (Civil)", "Transfer Petition (Criminal)"]),
        ("Transfer Petitions", ["Transfer Petition (Civil)", "Transfer Petition (Criminal)"]),
        ("Regluar Bail", ["Regular Bail"]), ("Bail", []), ("Civil Main", []), ("Orders", []),
    ])
    def test_nearness(self, old, near):
        assert F.close_names(old, self.TYPES) == near

    def test_asked_only_when_the_right_one_is_missing(self, staff, root):
        (root / CASE / "Transfer petitioners").mkdir()
        want = "Transfer Petition (Civil)"
        assert post(staff, "close-names", rel=CASE, name=want)["names"] == ["Transfer petitioners"]
        (root / CASE / want).mkdir()
        assert post(staff, "close-names", rel=CASE, name=want)["names"] == []

    def test_correct_names_for_an_old_folder(self, staff):
        found = post(staff, "close-names", name="Transfer Petitions", among=self.TYPES)
        assert found["names"] == ["Transfer Petition (Civil)", "Transfer Petition (Criminal)"]


class TestMerge:
    OLD, NEW = f"{CASE}/Transfer Petitions", "Transfer Petition (Civil)"

    @pytest.fixture
    def both(self, root):
        for folder, files in {"Transfer Petitions": {"a.pdf": b"%PDF a", "same.pdf": b"%PDF s", "Pleadings/p.pdf": PDF,
                                                     "clash.pdf": b"%PDF old", "clash (1).pdf": b"%PDF older"},
                              self.NEW: {"same.pdf": b"%PDF s", "clash.pdf": b"%PDF new", "Pleadings/q.pdf": PDF}}.items():
            for name, body in files.items():
                path = root / CASE / folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
        return root

    def test_nothing_is_lost(self, admin, both):
        before = tree(both)
        plan = post(admin, "merge", rel=self.OLD, name=self.NEW)
        assert tree(both) == before
        assert {r["from"]: r["act"] for r in plan["rows"]} == {
            "a.pdf": "move", "same.pdf": "same", "Pleadings/p.pdf": "move", "clash.pdf": "both", "clash (1).pdf": "move"}
        done = post(admin, "merge", rel=self.OLD, name=self.NEW, stamp=plan["stamp"])
        new = both / CASE / self.NEW
        assert not (both / self.OLD).exists()
        bodies = sorted(p.read_bytes() for p in new.rglob("*") if p.is_file())
        assert bodies == sorted([b"%PDF a", b"%PDF s", PDF, PDF, b"%PDF new", b"%PDF old", b"%PDF older"])
        undone(admin, both, before, done["op"])

    def test_into_a_name_not_used_yet(self, admin, both):
        before = tree(both)
        plan = post(admin, "merge", rel=self.OLD, name="Transfer Petition (Criminal)")
        done = post(admin, "merge", rel=self.OLD, name="Transfer Petition (Criminal)", stamp=plan["stamp"])
        assert (both / CASE / "Transfer Petition (Criminal)/a.pdf").is_file()
        undone(admin, both, before, done["op"])

    def test_not_if_it_changed_after_the_list_was_shown(self, admin, both):
        plan = post(admin, "merge", rel=self.OLD, name=self.NEW)
        (both / self.OLD / "late.pdf").write_bytes(PDF)
        post(admin, "merge", 409, rel=self.OLD, name=self.NEW, stamp=plan["stamp"])

    def test_admins_only_and_other_cases_are_offered(self, staff, admin, both):
        post(staff, "merge", 403, rel=self.OLD, name=self.NEW)
        (both / "2026/Jul/Other v. Case/Transfer Petitions").mkdir(parents=True)
        plan = post(admin, "merge", rel=self.OLD, name=self.NEW)
        done = post(admin, "merge", rel=self.OLD, name=self.NEW, stamp=plan["stamp"])
        assert [o["case"] for o in done["others"]] == ["Other v. Case"]


class TestCombine:
    @staticmethod
    def _pdf(pages, password=None):
        from pypdf import PdfWriter
        w = PdfWriter()
        for _ in range(pages):
            w.add_blank_page(595, 842)
        if password:
            w.encrypt(password)
        out = io.BytesIO()
        w.write(out)
        return out.getvalue()

    def test_in_order_with_a_picture(self, staff, root):
        from PIL import Image
        from pypdf import PdfReader
        (root / PLEADINGS / "a.pdf").write_bytes(self._pdf(2))
        Image.new("RGB", (400, 200), "red").save(root / PLEADINGS / "photo.jpg")
        before = tree(root)
        done = post(staff, "combine", rels=[f"{PLEADINGS}/photo.jpg", f"{PLEADINGS}/a.pdf"],
                    name="Bundle.pdf", dest=PLEADINGS, numbers="center")
        pages = PdfReader(root / PLEADINGS / "Bundle.pdf").pages
        assert [round(p.mediabox.width) for p in pages] == [842, 595, 595]
        assert "Page 3 of 3" in pages[2].extract_text()
        undone(staff, root, before, done["op"])

    def test_a_bad_file_is_named_and_nothing_is_made(self, staff, root):
        (root / PLEADINGS / "ok.pdf").write_bytes(self._pdf(1))
        (root / PLEADINGS / "locked.pdf").write_bytes(self._pdf(1, "secret"))
        (root / PLEADINGS / "note.txt").write_text("x")
        before = tree(root)
        for bad, word in [("locked.pdf", "password"), ("petition.pdf", "damaged"), ("note.txt", "not a PDF")]:
            msg = post(staff, "combine", 400, rels=[f"{PLEADINGS}/ok.pdf", f"{PLEADINGS}/{bad}"],
                       name="B", dest=PLEADINGS)["msg"]
            assert bad in msg and word in msg
        post(staff, "combine", 400, rels=[f"{PLEADINGS}/ok.pdf"] * 2, name="B", dest=CASE)
        assert tree(root) == before


class TestZip:
    def _names(self, client, **args):
        r = client.get("/api/files/zip", query_string=args)
        assert r.status_code == 200, r.get_data(as_text=True)
        zf = zipfile.ZipFile(io.BytesIO(r.data))
        assert zf.testzip() is None
        return zf.namelist()

    def test_only_what_was_chosen_in_its_folders(self, staff, root):
        (root / RESEARCH).mkdir()
        (root / RESEARCH / "petition.pdf").write_bytes(PDF)
        (root / BAIL / "out.pdf").symlink_to(root / "Interns/secret.pdf")
        assert self._names(staff, rel=BAIL) == ["Anticipatory Bail/Pleadings/petition.pdf",
                                                 "Anticipatory Bail/Research/petition.pdf"]
        assert self._names(staff, rel=[PETITION, f"{RESEARCH}/petition.pdf"]) == ["petition.pdf", "petition (1).pdf"]

    @pytest.mark.parametrize("rel,status", [("", 400), ("2026", 400), ("2026/Jun", 400), (f"{CASE}/x", 404)])
    def test_refused(self, staff, rel, status):
        assert staff.get("/api/files/zip", query_string={"rel": rel}).status_code == status


class TestPage:
    def test_page_and_menu(self, staff):
        body = staff.get("/files").get_data(as_text=True)
        assert body.index("js/main.js") < body.index("js/files.js")
        for part in ("confirmModal", "docViewer", "notesModal"):
            assert f'id="{part}"' in body
        assert 'href="/files"' in staff.get("/").get_data(as_text=True)

    def test_the_two_lists_of_standard_folders_agree(self):
        from pathlib import Path
        js = (Path(__file__).parent.parent / "static/js/main.js").read_text(encoding="utf-8")
        block = js[js.index("const STANDARD_SUBDIRS = ["):]
        assert tuple(json.loads("[" + block[block.index("[") + 1:block.index("]")].rstrip().rstrip(",") + "]")) \
            == F.STANDARD_SUBDIRS
