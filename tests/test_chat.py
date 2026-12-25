"""Chat, the move from Mail, and display names."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from services import chat, users
from services.chat import ChatError

CSRF = {"X-CSRF-Token": "test-csrf-token"}


@pytest.fixture
def asha(db):
    return _user("asha@example.com", "Asha Verma")


@pytest.fixture
def ravi(db):
    return _user("ravi@example.com", "Ravi Kumar")


@pytest.fixture
def meera(db):
    return _user("meera@example.com", "", "intern")


def _user(email, name="", role="user"):
    uid = users.create_user(email, "Pass-1234-word", role=role)
    if name:
        users.set_display_name(uid, name)
    return users.get_user_by_id(uid)


def signed_in(app, user):
    client = app.test_client()
    token = users.create_session(user.id)
    with client.session_transaction() as s:
        s.update(session_token=token, user_id=user.id, user_role=user.role, user_email=user.email, _csrf_token="test-csrf-token")
    return client


def texts(found):
    return [m["body"] for m in found["messages"]]


@pytest.fixture
def root(app, monkeypatch, tmp_path):
    import app as app_module

    root = tmp_path / "fs_root"
    (root / "2026" / "Dec" / "Asha v. State" / "Pleadings").mkdir(parents=True)
    (root / "2026" / "Dec" / "Asha v. State" / "Pleadings" / "Petition.pdf").write_bytes(b"%PDF-1.4 x")
    monkeypatch.setattr(app_module, "FS_ROOT", root)
    return root


class TestDirect:
    def test_two_people_have_one_chat(self, db, asha, ravi):
        a = chat.send(db, asha, to=ravi.id, body="Is the reply filed?")
        b = chat.send(db, ravi, to=asha.id, body="Yes, on Monday.")
        assert a["chat"] == b["chat"]
        assert texts(chat.messages(db, asha, a["chat"])) == ["Is the reply filed?", "Yes, on Monday."]
        [seen] = chat.chats(db, ravi)
        assert seen["name"] == "Asha Verma" and seen["last"]["text"] == "Yes, on Monday." and seen["last"]["mine"]

    def test_unread_until_read(self, db, asha, ravi):
        sent = chat.send(db, asha, to=ravi.id, body="One")
        chat.send(db, asha, to=ravi.id, body="Two")
        assert (chat.unread(db, ravi.id), chat.unread(db, asha.id)) == (2, 0)
        chat.mark_read(db, ravi, sent["chat"], sent["message"]["id"])
        assert chat.unread(db, ravi.id) == 1
        chat.mark_read(db, ravi, sent["chat"], 10**9)            # never past what is there
        assert chat.unread(db, ravi.id) == 0
        chat.send(db, asha, to=ravi.id, body="Three")
        assert chat.unread(db, ravi.id) == 1

    def test_only_its_people_can_read_it(self, app, db, asha, ravi, test_admin):
        sent = chat.send(db, asha, to=ravi.id, body="Private word")
        db.commit()
        other = signed_in(app, test_admin)
        assert other.get(f"/api/chat/{sent['chat']}/messages").status_code == 404
        assert other.post("/api/chat/send", json={"chat": sent["chat"], "body": "x"}, headers=CSRF).status_code == 404
        assert other.put(f"/api/chat/message/{sent['message']['id']}", json={"body": "x"}, headers=CSRF).status_code == 404
        assert other.delete(f"/api/chat/message/{sent['message']['id']}", headers=CSRF).status_code == 404
        assert other.get("/api/chat/search?q=private").json["messages"] == []
        got = other.get(f"/api/chat/updates?chat={sent['chat']}&since=0").json
        assert got["chats"] == [] and "messages" not in got

    @pytest.mark.parametrize("given", [
        {"body": ""}, {"body": "  \n "}, {"body": "x"}, {"body": ["x"], "to": 1}, {"body": "x", "to": "1"}, {"body": "x", "to": 10**30},
        {"body": "x", "chat": 999}, {"body": "x" * 10_001, "to": 2}, {"body": "x", "chat": 1, "to": 2}, {"body": "x", "chat": {}}, {"to": True, "body": "x"},
        {"body": "x", "to": 2, "links": "case"}, {"body": "x", "to": 2, "links": [{"kind": "case", "rel": "../.."}]},
        {"body": "x", "to": 2, "links": [{"kind": "file", "rel": "/etc/passwd"}]}, {"body": "x", "to": 2, "links": [{"kind": "hearing", "event_id": "1"}]},
        {"body": "x", "to": 2, "links": [{"kind": "file", "rel": ["a"]}]}, {"body": "x", "to": 2, "links": [{}] * 11},
    ])
    def test_what_cannot_be_sent(self, app, db, root, asha, ravi, given):
        answer = signed_in(app, asha).post("/api/chat/send", json=given, headers=CSRF)
        assert answer.status_code in (400, 404) and answer.json["msg"]
        assert db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM chats").fetchone()[0] == 0

    def test_not_to_oneself_or_a_closed_account(self, db, asha, ravi):
        with pytest.raises(ChatError, match="yourself"):
            chat.send(db, asha, to=asha.id, body="x")
        sent = chat.send(db, asha, to=ravi.id, body="Before")
        users.set_user_active(ravi.id, False)
        for given in ({"to": ravi.id}, {"chat_id": sent["chat"]}):
            with pytest.raises(ChatError):
                chat.send(db, asha, body="After", **given)
        assert chat.chats(db, asha)[0]["can_write"] is False

    def test_text_is_kept_as_typed(self, db, asha, ravi):
        sent = chat.send(db, asha, to=ravi.id, body="  1. Notice\r\n2. <b>Reply</b> याचिका\x00 ₹500 \ud83d ")
        assert sent["message"]["body"] == "1. Notice\n2. <b>Reply</b> याचिका ₹500"


class TestChanging:
    def test_edit_and_delete_reach_the_other_screen(self, db, asha, ravi):
        sent = chat.send(db, asha, to=ravi.id, body="Item 41")
        since, mid = chat.rev(db), sent["message"]["id"]
        chat.edit(db, asha, mid, "Item 14")
        [changed] = chat.changes(db, ravi, sent["chat"], since)
        assert changed["body"] == "Item 14" and changed["edited"]
        since = chat.rev(db)
        chat.delete(db, asha, mid)
        [changed] = chat.changes(db, ravi, sent["chat"], since)
        assert changed["deleted"] and changed["body"] == ""
        assert chat.unread(db, ravi.id) == 0
        assert chat.changes(db, ravi, sent["chat"], chat.rev(db)) == []
        with pytest.raises(ChatError):
            chat.edit(db, asha, mid, "Back again")

    def test_only_ones_own(self, db, asha, ravi):
        mid = chat.send(db, asha, to=ravi.id, body="Mine")["message"]["id"]
        for change in (lambda: chat.edit(db, ravi, mid, "x"), lambda: chat.delete(db, ravi, mid)):
            with pytest.raises(ChatError, match="your own"):
                change()

    def test_search_and_pages(self, db, asha, ravi):
        for n in range(150):
            sent = chat.send(db, asha, to=ravi.id, body=f"Line {n} of 100% proof")
        page = chat.messages(db, ravi, sent["chat"])
        assert len(page["messages"]) == chat.PAGE and page["more"]
        older = chat.messages(db, ravi, sent["chat"], before=page["messages"][0]["id"])
        assert older["messages"][-1]["id"] < page["messages"][0]["id"]
        [found] = chat.search(db, ravi, "line 7 100%")[-1:]
        assert found["body"].startswith("Line 7 ")
        assert chat.search(db, ravi, "_") == [] and chat.search(db, ravi, " ") == []
        near = chat.messages(db, ravi, sent["chat"], around=found["id"])
        assert found["id"] in [m["id"] for m in near["messages"]] and near["messages"][-1]["body"].startswith("Line 149")


class TestGroups:
    def test_new_people_read_from_when_they_came(self, db, asha, ravi, meera):
        g = chat.new_group(db, asha, "  Bail  matters ", [ravi.id])
        chat.send(db, asha, chat_id=g, body="Before Meera")
        chat.edit_group(db, asha, g, "Bail matters", [ravi.id, meera.id])
        chat.send(db, ravi, chat_id=g, body="After Meera")
        assert texts(chat.messages(db, meera, g)) == ["added meera@example.com", "After Meera"]
        assert chat.unread(db, meera.id) == 1
        assert chat.search(db, meera, "before") == []
        chat.edit_group(db, asha, g, "Bail matters", [ravi.id])
        with pytest.raises(ChatError):
            chat.messages(db, meera, g)

    def test_half_an_emoji_in_a_name(self, db, asha, ravi):
        chat.new_group(db, asha, "Office \ud83d", [ravi.id])
        assert chat.chats(db, asha)[0]["name"] == "Office"

    def test_interns_can_leave_but_not_change(self, db, asha, meera):
        g = chat.new_group(db, asha, "Research", [meera.id])
        for change in (lambda: chat.edit_group(db, meera, g, "x", []), lambda: chat.new_group(db, meera, "x", [asha.id])):
            with pytest.raises(ChatError, match="Interns"):
                change()
        chat.leave(db, meera, g)
        assert chat.chats(db, meera) == []
        chat.leave(db, asha, g)                 # the last one out
        assert db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 0

    @pytest.mark.parametrize("name, who", [("", [1]), ("x", []), ("x", "1"), ("x", [999]), ("x", ["1"]), ("x" * 81, [1]), ({}, [1]), ("x", [True])])
    def test_what_is_not_a_group(self, app, db, asha, name, who):
        assert signed_in(app, asha).post("/api/chat/groups", json={"name": name, "people": who}, headers=CSRF).status_code == 400

    def test_a_deleted_user_leaves_their_words(self, db, asha, ravi):
        g = chat.new_group(db, asha, "Office", [ravi.id])
        chat.send(db, ravi, chat_id=g, body="Filed today")
        direct = chat.send(db, ravi, to=asha.id, body="See the group")["chat"]
        users.delete_user(ravi.id)
        assert chat.messages(db, asha, g)["messages"][-1]["by"] == "Ravi Kumar"
        [found] = [c for c in chat.chats(db, asha) if c["id"] == direct]
        assert found["name"] == "Ravi Kumar" and not found["can_write"]


class TestLinks:
    def test_a_link_follows_the_case(self, app, db, root, asha, ravi, test_admin):
        from services import calendar_events as cal, files

        client = signed_in(app, asha)
        event = client.post("/api/calendar/events", json={
            "case_year": "2026", "case_month": "Dec", "case_name": "Asha v. State", "event_type": "hearing", "title": "Hearing",
            "event_date": "2026-12-28", "item_no": "14"}, headers=CSRF).json
        event_id = event.get("id") or event["event"]["id"]
        case, file = "2026/Dec/Asha v. State", "2026/Dec/Asha v. State/Pleadings/Petition.pdf"
        sent = client.post("/api/chat/send", json={"to": ravi.id, "links": [
            {"kind": "case", "rel": case}, {"kind": "file", "rel": file}, {"kind": "hearing", "event_id": event_id}]}, headers=CSRF).json
        assert sent["ok"] and [k["gone"] for k in sent["message"]["links"]] == [False] * 3
        assert sent["message"]["links"][2]["item_no"] == "14"

        admin = users.get_user_by_id(test_admin.id)
        files.rename(db, root, admin, case, "Asha Verma v. State")
        shown = signed_in(app, ravi).get(f"/api/chat/{sent['chat']}/messages").json["messages"][0]["links"]
        assert [k["label"] for k in shown] == ["Asha Verma v. State", "Petition.pdf", "Asha Verma v. State"]
        assert shown[1]["rel"].startswith("2026/Dec/Asha Verma v. State/")

        gone = files.delete(db, root, admin, ["2026/Dec/Asha Verma v. State"])
        links = lambda: signed_in(app, ravi).get(f"/api/chat/{sent['chat']}/messages").json["messages"][0]["links"]
        assert [k["gone"] for k in links()] == [True] * 3
        files.restore(db, root, admin, [r["token"] for r in files.bin_list(db, admin)])
        assert [k["gone"] for k in links()] == [False] * 3
        files.delete(db, root, admin, ["2026/Dec/Asha Verma v. State"])
        files.purge(db, root, admin, None)
        assert [(k["gone"], k["label"]) for k in links()][:2] == [(True, "Asha v. State"), (True, "Petition.pdf")]

    def test_interns_cannot_link(self, app, db, root, meera, asha):
        client = signed_in(app, meera)
        answer = client.post("/api/chat/send", json={"to": asha.id, "links": [{"kind": "case", "rel": "2026/Dec/Asha v. State"}]}, headers=CSRF)
        assert answer.status_code == 403
        assert client.post("/api/chat/send", json={"to": asha.id, "body": "Good morning"}, headers=CSRF).status_code == 200


class TestEmail:
    def test_once_until_it_is_read(self, app, db, root, asha, ravi, monkeypatch):
        import app as app_module

        told = []
        monkeypatch.setattr(app_module, "send_email_async", lambda to, subject, body: told.append((to, subject, body)))
        monkeypatch.setattr(app_module, "_CHAT_HERE", {})
        a, r = signed_in(app, asha), signed_in(app, ravi)
        write = lambda text: a.post("/api/chat/send", json={"to": ravi.id, "body": text}, headers=CSRF).json
        sent = write("The secret strategy")
        write("Another")
        [(to, subject, body)] = told
        assert to == ravi.email and subject == "New message from Asha Verma" and "secret" not in body and f"chat={sent['chat']}" in body
        r.post(f"/api/chat/{sent['chat']}/read", json={"upto": write("Third")["message"]["id"]}, headers=CSRF)
        write("Fourth")
        assert len(told) == 2
        r.post(f"/api/chat/{sent['chat']}/read", json={"upto": 10**6}, headers=CSRF)
        r.get("/api/chat/updates?here=1")       # looking at it now
        write("Fifth")
        assert len(told) == 2


class TestFromMail:
    def test_old_mails_become_chats(self, tmp_path, monkeypatch):
        import services.db as db_mod

        path = tmp_path / "old.db"
        monkeypatch.setattr(db_mod, "_app_db_path", lambda: path)
        db_mod.open_app_db_direct().close()
        old = sqlite3.connect(path)
        old.executescript("""
            DROP TABLE chat_links; DROP TABLE chat_messages; DROP TABLE chat_members; DROP TABLE chats;
            DELETE FROM app_meta WHERE key = 'chat_rev'; UPDATE app_meta SET value = '14' WHERE key = 'schema_version';
            ALTER TABLE users DROP COLUMN display_name;
            DELETE FROM users;
            INSERT INTO users (id, email, password_hash, role, is_active) VALUES
              (1, 'asha@example.com', 'x', 'admin', 1), (2, 'ravi@example.com', 'x', 'user', 1), (3, 'system@caseorg.local', 'x', 'admin', 0);
            INSERT INTO user_messages (id, sender_id, recipient_id, subject, body, is_read, created_at) VALUES
              (5, 1, 2, 'Bail matter', 'Please file it.', 1, '2026-01-02 10:00:00'),
              (6, 2, 1, '', 'Filed.', 1, '2026-01-02 11:00:00'),
              (7, 1, 2, NULL, 'Thank you.', 0, '2026-01-03 09:00:00'),
              (8, 3, 2, 'Reminder: Hearing', 'Tomorrow', 0, '2026-01-04 09:00:00');
        """)
        old.commit()
        old.close()
        conn = db_mod.open_app_db_direct()
        asha, ravi = {"id": 1, "role": "admin"}, {"id": 2, "role": "user"}
        notices, direct = chat.chats(conn, ravi)
        assert (notices["kind"], notices["name"], notices["unread"], notices["can_write"]) == ("notices", "Case Organizer", 1, False)
        assert (direct["name"], direct["unread"]) == ("asha@example.com", 1)
        found = chat.messages(conn, asha, direct["id"])["messages"]
        assert [(m["body"], m["at"]) for m in found] == [
            ("Bail matter\n\nPlease file it.", "2026-01-02 10:00:00"), ("Filed.", "2026-01-02 11:00:00"), ("Thank you.", "2026-01-03 09:00:00")]
        assert chat.unread(conn, 1) == 0
        assert chat.of_mail(conn, ravi, 5) == {"id": found[0]["id"], "chat": direct["id"]}
        assert conn.execute("SELECT COUNT(*) FROM user_messages").fetchone()[0] == 4
        chat.delete(conn, asha, found[0]["id"])     # gone means gone, the old copy too
        assert conn.execute("SELECT COUNT(*) FROM user_messages WHERE id = 5").fetchone()[0] == 0
        conn.close()

    def test_links_in_old_emails_still_open(self, app, db, asha, ravi):
        client = signed_in(app, asha)
        sent = chat.send(db, asha, to=ravi.id, body="Old one")
        db.execute("UPDATE chat_messages SET mail_id = 77")
        db.commit()
        assert client.get("/messages/77").location == f"/chat?chat={sent['chat']}&message={sent['message']['id']}"
        assert client.get("/messages").location == client.get("/messages/78").location == "/chat"


class TestReminders:
    def test_a_reminder_comes_as_a_chat(self, db, ravi):
        mid = chat.notify(db, ravi.id, "Reminder: Hearing\nPurpose: Arguments",
                          [{"kind": "hearing", "rel": "2026/Dec/A v. B", "event_id": 4, "label": "A v. B"}])
        [c] = chat.chats(db, ravi)
        assert c["unread"] == 1 and not c["can_write"]
        with pytest.raises(ChatError, match="cannot be answered"):
            chat.send(db, ravi, chat_id=c["id"], body="Ok")
        chat.delete(db, ravi, mid)
        assert chat.unread(db, ravi.id) == 0


class TestDisplayName:
    def test_chosen_in_my_account(self, app, db, asha, ravi):
        client = signed_in(app, asha)
        page = lambda name: client.post("/account", data={"form_name": "update_display_name", "display_name": name, "_csrf_token": "test-csrf-token"}).text
        assert 'value="Asha V."' in page("  Asha   V. ")
        assert 'user-email-display">Asha V.<' in client.get("/").text        # the top bar
        page("Ravi Kumar")                      # two people may have the same one
        assert [p["name"] for p in chat.people(db)] == ["Ravi Kumar"] * 2
        assert "too long" in page("x" * 61)
        page("")
        assert 'user-email-display">asha@example.com<' in client.get("/").text
        assert chat.name_of(db, asha.id) == "asha@example.com"
        page("<script>alert(1)</script>")
        assert "<script>alert(1)" not in client.get("/account").text
