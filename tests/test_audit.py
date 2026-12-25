"""What the 4.14 security audit found, so that it stays closed."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import ssl
import stat

import pytest

import app as app_module
from services import chat_files, email, rate_limit, users
from services.settings import settings_manager

CSRF = {"X-CSRF-Token": "test-csrf-token"}
TUNNEL = {"X-Forwarded-For": "6.6.6.6, 203.0.113.9", "X-Forwarded-Proto": "https"}


def token_of(client, **kw):
    return re.search(r'name="_csrf_token" value="([^"]+)"', client.get("/login", **kw).get_data(as_text=True)).group(1)


def sign_in(client, email_, password, **kw):
    return client.post("/login", data={"email": email_, "password": password, "_csrf_token": token_of(client, **kw)}, **kw)


class TestSetup:
    def test_a_database_that_cannot_be_read_does_not_offer_setup(self, app, test_admin, monkeypatch):
        def locked():
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(app_module, "count_users", locked)
        app.config["PROPAGATE_EXCEPTIONS"] = False
        app.testing = False
        try:
            client = app.test_client()
            got = client.get("/setup")
            assert got.status_code == 500 and b"admin_password" not in got.data
        finally:
            app.testing = True

    def test_nor_a_second_time(self, app, test_admin):
        client = app.test_client()
        token = token_of(client)
        client.post("/setup", data={"_csrf_token": token, "fs_root": "/tmp/x", "smtp_host": "x", "smtp_port": "25", "smtp_from_email": "a@b.c",
                                    "admin_email": "evil@example.com", "admin_password": "Pass-1234-word", "admin_password2": "Pass-1234-word"})
        with app.app_context():
            assert users.get_user_by_email("evil@example.com") is None


class TestBehindATunnel:
    def test_one_stranger_does_not_lock_out_everyone(self, app, test_admin):
        for _ in range(7):
            sign_in(app.test_client(), "nobody@example.com", "wrong-password-1", headers=TUNNEL)
        with app.app_context():
            conn = app_module.get_app_db()
            keys = {r["client_key"] for r in conn.execute("SELECT client_key FROM rate_limit_log WHERE action = 'login'")}
        assert keys == {"203.0.113.9"}         # what the tunnel wrote, not what the visitor did

    def test_only_this_machine_is_believed(self, app, test_admin):
        sign_in(app.test_client(), "nobody@example.com", "wrong-password-1", headers=TUNNEL, environ_overrides={"REMOTE_ADDR": "192.168.1.50"})
        with app.app_context():
            assert app_module.get_app_db().execute("SELECT client_key FROM rate_limit_log").fetchone()["client_key"] == "192.168.1.50"

    def test_a_secure_page_has_a_secure_cookie(self, app, test_admin):
        client = app.test_client()
        got = client.get("/login", headers=TUNNEL)
        assert "Secure" in got.headers["Set-Cookie"] and "max-age" in got.headers["Strict-Transport-Security"]
        plain = app.test_client().get("/login")
        assert "Secure" not in plain.headers["Set-Cookie"] and "Strict-Transport-Security" not in plain.headers

    @pytest.mark.parametrize("given,counted", [("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::"), ("::ffff:203.0.113.9", "203.0.113.9"), ("junk", "127.0.0.1")])
    def test_addresses(self, app, test_admin, given, counted):
        sign_in(app.test_client(), "nobody@example.com", "wrong-password-1", headers={"X-Forwarded-For": given})
        with app.app_context():
            assert app_module.get_app_db().execute("SELECT client_key FROM rate_limit_log").fetchone()["client_key"] == counted


class TestGuessing:
    def test_one_account_from_many_addresses(self, app, db):
        users.create_user("asha@example.com", "Pass-1234-word")
        for i in range(20):
            sign_in(app.test_client(), "asha@example.com", "wrong-password-1", headers={"X-Forwarded-For": f"203.0.113.{i}"})
        right = {"X-Forwarded-For": "198.51.100.1"}
        assert "Too many" in sign_in(app.test_client(), "asha@example.com", "Pass-1234-word", headers=right).get_data(as_text=True)

    def test_does_not_lock_out_its_owner(self, app, db):
        uid = users.create_user("asha@example.com", "Pass-1234-word")
        users.create_session(uid, ip_address="198.51.100.1")
        for i in range(25):
            sign_in(app.test_client(), "asha@example.com", "wrong-password-1", headers={"X-Forwarded-For": f"203.0.113.{i}"})
        got = sign_in(app.test_client(), "asha@example.com", "Pass-1234-word", headers={"X-Forwarded-For": "198.51.100.1"})
        assert got.status_code == 302

    def test_nor_in_my_account(self, auth_client):
        for _ in range(11):
            got = auth_client.post("/account", data={"form_name": "update_password", "current_password": "nope", "new_password": "Pass-1234-word",
                                                     "confirm_password": "Pass-1234-word"}, headers=CSRF)
        assert "Too many attempts" in got.get_data(as_text=True)


class TestResetLinks:
    def test_only_the_hash_is_stored(self, db, test_user):
        uid = test_user["id"]
        token = users.create_password_reset_token(uid)
        stored = db.execute("SELECT token FROM password_resets").fetchone()["token"]
        assert token not in stored and users.get_password_reset(stored) is None
        assert users.get_password_reset(token)["user_id"] == uid

    @pytest.fixture
    def mails(self, monkeypatch):
        sent = []
        monkeypatch.setattr(app_module, "send_email_async", lambda *a, **k: sent.append(a))
        monkeypatch.setattr(app_module, "email_ready", lambda: None)
        return sent

    def ask(self, app, address, **kw):
        client = app.test_client()
        return client.post("/forgot-password", data={"email": address, "_csrf_token": token_of(client, **kw)}, follow_redirects=True, **kw)

    def test_a_made_up_address_does_not_get_into_the_link(self, app, db, test_user, mails, monkeypatch):
        monkeypatch.setitem(settings_manager._settings, "site_addresses", ["https://office.example"])
        self.ask(app, test_user["email"], headers={"Host": "evil.example"})
        assert "https://office.example/reset-password/" in mails[0][2] and "evil" not in mails[0][2]

    def test_the_answer_does_not_tell_who_has_an_account(self, app, db, test_user, mails):
        pages = [re.sub(r'(nonce|value|content)="[^"]*"', "", self.ask(app, a).get_data(as_text=True)) for a in (test_user["email"], "nobody@example.com")]
        assert pages[0] == pages[1] and len(mails) == 1


class TestLimits:
    def test_a_stranger_cannot_send_much(self, app, test_admin):
        client = app.test_client()
        big = {"email": "a@b.c", "password": "x" * (2 * 1024 * 1024)}
        assert client.post("/login", data=big).status_code == 413
        assert client.post("/api/files/upload", data={"file": (io.BytesIO(b"x" * (2 * 1024 * 1024)), "a.pdf")}).status_code == 413

    def test_slices_belong_to_who_sent_them(self, app, auth_client, test_user):
        data = {"upload_id": "abcdefgh12", "index": "0", "total": "1", "chunk": (io.BytesIO(b"%PDF-1"), "a.pdf")}
        assert auth_client.post("/api/upload/chunk", data=data, headers=CSRF).status_code == 200
        [part] = app_module.CHUNK_DIR.glob("*abcdefgh12.part")
        assert re.fullmatch(r"\d+-abcdefgh12\.part", part.name)
        os.utime(part, (1, 1))
        app_module._sweep_chunks()
        assert not part.exists()

    def test_pdfminer_only_loads_its_own_maps(self):
        pytest.importorskip("pdfminer")
        from pdfminer.cmapdb import CMapDB

        app_module._guard_pdfminer()
        app_module._guard_pdfminer()
        for name in ("/tmp/evil", "../../evil", "\\\\host\\share\\evil", "a.b", ""):
            with pytest.raises(CMapDB.CMapNotFound):
                CMapDB._load_data(name)
        try:
            assert CMapDB._load_data("UniGB-UCS2-H")
        except CMapDB.CMapNotFound:
            pytest.skip("this pdfminer comes without its maps, as on Ubuntu")

    def test_other_picture_formats_are_not_read(self, tmp_path):
        from PIL import Image

        path = tmp_path / "a.png"
        Image.new("RGB", (900, 700)).save(path, "TIFF")
        assert chat_files._picture_size(path) == (None, None)
        assert app_module._render_image_thumbnail(path, tmp_path / "out.png") is False


class TestKept:
    @pytest.mark.skipif(os.name == "nt", reason="no such permissions on Windows")
    def test_settings_are_private(self):
        settings_manager.set("audit", "x")
        assert stat.S_IMODE(settings_manager.paths.settings_file.stat().st_mode) == 0o600
        assert json.loads(settings_manager.paths.settings_file.read_text())["audit"] == "x"
        settings_manager.delete("audit")
        assert not [p for p in settings_manager.paths.config_dir.iterdir() if p.name.startswith(".settings")]

    def test_pages_and_papers_are_nobody_elses(self, auth_client):
        for url in ("/", "/chat", "/api/chat/updates", "/account"):
            kept = auth_client.get(url).headers["Cache-Control"]
            assert "private" in kept and "public" not in kept, url
        assert "public" in auth_client.get("/static/css/style.css").headers["Cache-Control"]

    def test_headers(self, client):
        got = client.get("/login").headers
        assert "frame-ancestors 'self'" in got["Content-Security-Policy"] and "microphone=(self)" in got["Permissions-Policy"]


class TestMailServer:
    def test_has_to_prove_who_it_is(self, monkeypatch):
        monkeypatch.setattr(email.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("93.184.216.34", 0))])
        assert email._tls_for("smtp.example.com").verify_mode == ssl.CERT_REQUIRED
        monkeypatch.setattr(email.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("192.168.1.8", 0))])
        assert email._tls_for("mail.office").verify_mode == ssl.CERT_NONE


class TestVoiceLength:
    @pytest.mark.parametrize("given,kept", [("8.44", 8.4), ("inf", 36000), ("-3", 0), ("nan", None), ("x", None), ("1e400", 36000)])
    def test_any_length_is_made_sense_of(self, auth_client, tmp_path, monkeypatch, given, kept):
        monkeypatch.setattr(app_module, "FS_ROOT", tmp_path)
        got = auth_client.post("/api/chat/upload", headers=CSRF, data={"seconds": given, "file": (io.BytesIO(b"\x1A\x45\xDF\xA3 sound"), "Voice message.webm")})
        assert got.status_code == 200 and got.get_json()["file"]["seconds"] == kept
