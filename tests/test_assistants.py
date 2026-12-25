"""ChatGPT and Claude: signing in (services/oauth.py) and the tools (services/mcp.py)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sys
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from services import mcp, oauth

BASE = "https://localhost"
BACK = "https://chatgpt.com/connector/oauth/abc123"
VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
SOON = (date.today() + timedelta(days=5)).isoformat()
LATER = (date.today() + timedelta(days=40)).isoformat()
TODAY = date.today().isoformat()


def pdf(words="An order"):
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out)
    for line in words.split("\f"):
        c.drawString(72, 720, line)
        c.showPage()
    c.save()
    return out.getvalue()


def b64(data):
    return base64.b64encode(data).decode()


@pytest.fixture
def root(app, tmp_path, monkeypatch):
    import app as module
    monkeypatch.setattr(module, "FS_ROOT", (tmp_path / "fs_root").resolve())
    monkeypatch.setattr(module, "_setup_complete_cached", lambda: True)
    module._init_case_law_db()
    return module.FS_ROOT


@pytest.fixture
def outside(app, root):
    """Someone without a cookie, as the assistant's servers are."""
    return app.test_client()


def register(client, *redirects):
    return client.post("/oauth/register", base_url=BASE, json={"client_name": "x", "redirect_uris": list(redirects) or [BACK]})


def ask(client_id, back=BACK, **more):
    return {"response_type": "code", "client_id": client_id, "redirect_uri": back, "code_challenge": CHALLENGE,
            "code_challenge_method": "S256", "state": "s1", "scope": "read write", "resource": BASE + "/mcp", **more}


def sign_in(client, user):
    from services.users import create_session
    token = create_session(user.id)
    with client.session_transaction(base_url=BASE) as s:
        s.update(session_token=token, user_id=user.id, user_role=user.role, user_email=user.email, _csrf_token="t")


def allow(client, query, may="write", answer="allow"):
    return client.post("/oauth/authorize", base_url=BASE, query_string=query, data={"_csrf_token": "t", "may": may, "answer": answer})


def token(client, the_code, the_client, **more):
    return client.post("/oauth/token", base_url=BASE, data={
        "grant_type": "authorization_code", "code": the_code, "client_id": the_client, "redirect_uri": BACK, "code_verifier": VERIFIER, **more})


def connect(app, user, outside, may="write"):
    person = app.test_client()
    sign_in(person, user)
    cid = register(outside).get_json()["client_id"]
    back = allow(person, ask(cid), may)
    code = parse_qs(urlsplit(back.location).query)["code"][0]
    return person, cid, code, token(outside, code, cid).get_json()


def rpc(client, secret, method, params=None, **headers):
    return client.post("/mcp", base_url=BASE, headers={"Authorization": f"Bearer {secret}", **headers},
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


class Assistant:
    def __init__(self, client, secret):
        self.client, self.secret = client, secret

    def raw(self, name, /, **given):
        broke = []
        watch, mcp.log.error = mcp.log.error, lambda *a, **k: broke.append(str(sys.exc_info()[1]))
        try:
            return self._raw(name, **given)
        finally:
            mcp.log.error = watch
            assert not broke, (name, broke)

    def _raw(self, name, /, **given):
        reply = rpc(self.client, self.secret, "tools/call", {"name": name, "arguments": given})
        assert reply.status_code == 200, reply.get_data(True)
        return reply.get_json()["result"]

    def __call__(self, name, /, **given):
        done = self.raw(name, **given)
        assert not done["isError"], (name, done["content"][0]["text"])
        return done["structuredContent"]

    def no(self, name, /, **given):
        done = self.raw(name, **given)
        assert done["isError"], done
        return done["content"][0]["text"]


@pytest.fixture
def gpt(app, test_user, outside):
    return Assistant(outside, connect(app, test_user, outside)[3]["access_token"])


@pytest.fixture
def case(gpt):
    return gpt("create_case", petitioner="Asha Verma", respondent="State of Delhi", our_party="Petitioner",
               case_category="Criminal", petitioner_contact="98100 00000", note="First note")["case"]


# ---- Signing in ------------------------------------------------------------

class TestSignIn:
    def test_how_to_sign_in_is_told(self, outside):
        refused = outside.post("/mcp", base_url=BASE, json={})
        assert refused.status_code == 401
        where = re.search(r'resource_metadata="([^"]+)"', refused.headers["WWW-Authenticate"])[1]
        about = outside.get(urlsplit(where).path, base_url=BASE).get_json()
        assert about["resource"] == BASE + "/mcp" and about["authorization_servers"] == [BASE]
        assert outside.get("/.well-known/oauth-protected-resource/mcp", base_url=BASE).get_json() == about
        server = outside.get("/.well-known/oauth-authorization-server", base_url=BASE).get_json()
        assert server["issuer"] == BASE and server["code_challenge_methods_supported"] == ["S256"]
        assert server["client_id_metadata_document_supported"] and server["authorization_response_iss_parameter_supported"]

    def test_a_made_up_address_is_not_repeated(self, outside, monkeypatch):
        import app as module
        monkeypatch.setattr(module.settings_manager, "get", lambda k, d=None: ["https://ours.example"] if k == "site_addresses" else d)
        monkeypatch.setitem(module.app.config, "SERVER_NAME", None)
        for base in ("https://evil.example", "http://ours.example"):
            reply = outside.get("/.well-known/oauth-authorization-server", base_url=base)
            assert reply.status_code == 404 and "example" not in reply.get_data(True)
        assert outside.get("/.well-known/oauth-authorization-server", base_url="https://ours.example").status_code == 200

    def test_the_whole_way(self, app, test_user, outside):
        cid = register(outside).get_json()["client_id"]
        person = app.test_client()
        sent = person.get("/oauth/authorize", base_url=BASE, query_string=ask(cid))
        assert sent.location == "/login"
        page = person.get("/login", base_url=BASE).get_data(True)
        assert "Sign in to connect ChatGPT" in page
        csrf = re.search(r'name="_csrf_token" value="([^"]+)"', page)[1]
        there = person.post("/login", base_url=BASE, data={"email": "testuser@example.com", "password": "TestPass123!", "_csrf_token": csrf})
        assert there.location.startswith("/oauth/authorize?")
        consent = person.get(there.location, base_url=BASE)
        assert "ChatGPT" in consent.get_data(True)
        assert "form-action 'self' https://chatgpt.com;" in consent.headers["Content-Security-Policy"]
        csrf = re.search(r'name="_csrf_token" value="([^"]+)"', consent.get_data(True))[1]
        back = person.post(there.location, base_url=BASE, data={"_csrf_token": csrf, "answer": "allow", "may": "write"})
        assert back.location.startswith(BACK + "?")
        got = parse_qs(urlsplit(back.location).query)
        assert got["state"] == ["s1"] and got["iss"] == [BASE]
        made = token(outside, got["code"][0], cid, resource=BASE + "/mcp")
        assert made.headers["Cache-Control"] == "no-store"
        assert made.get_json()["scope"] == "read write"
        assert rpc(outside, made.get_json()["access_token"], "ping").get_json()["result"] == {}

    def test_an_ordinary_sign_in_still_goes_home(self, client, test_user, root):
        page = client.get("/login").get_data(True)
        csrf = re.search(r'name="_csrf_token" value="([^"]+)"', page)[1]
        assert client.post("/login", data={"email": "testuser@example.com", "password": "TestPass123!", "_csrf_token": csrf}).location == "/"

    @pytest.mark.parametrize("where", [
        "https://evil.example/connector/x", "https://chatgpt.com.evil.example/connector/x", "https://chatgpt.com/share/x", "http://chatgpt.com/connector/x",
        "https://a@chatgpt.com/connector/x", "https://chatgpt.com:444/connector/x", "https://chatgpt.com/connector/../x", "https://evil.example\\@chatgpt.com/connector/x",
        "https://chatgpt.com/connector/x#y", "http://localhost.evil.example/cb", "javascript:alert(1)", "https://chatgpt.com/connector/x\n", "", "http://[", 7, None])
    def test_an_answer_goes_nowhere_else(self, outside, where):
        assert register(outside, where).status_code == 400

    def test_an_unknown_asker_is_not_sent_on(self, app, test_user, outside):
        person = app.test_client()
        sign_in(person, test_user)
        cid = register(outside).get_json()["client_id"]
        for query in (ask("nobody"), ask(cid, "https://chatgpt.com/connector/oauth/other"), ask("https://evil.example/c.json"),
                      ask("https://claude.ai/oauth/x"), ask("https://chatgpt.com.evil.example/c.json")):
            for reply in (person.get("/oauth/authorize", base_url=BASE, query_string=query), allow(person, query)):
                assert reply.status_code == 400 and "Location" not in reply.headers

    def test_one_that_introduces_itself_by_address(self, app, test_user, outside):
        person = app.test_client()
        sign_in(person, test_user)
        cid, back = "https://chatgpt.com/oauth/client.json", "https://chatgpt.com/connector_platform_oauth_redirect"
        code = parse_qs(urlsplit(allow(person, ask(cid, back)).location).query)["code"][0]
        assert token(outside, code, cid, redirect_uri=back).status_code == 200
        own = "http://localhost:51234/callback"
        assert allow(person, ask("https://claude.ai/oauth/claude-code-client-metadata", own)).location.startswith(own + "?code=")

    def test_a_program_on_this_computer_takes_any_port(self, app, test_user, outside):
        person = app.test_client()
        sign_in(person, test_user)
        cid = register(outside, "http://127.0.0.1/callback").get_json()["client_id"]
        assert "code=" in allow(person, ask(cid, "http://127.0.0.1:4242/callback")).location
        assert allow(person, ask(cid, "http://127.0.0.1:4242/other")).status_code == 400

    def test_what_is_wrong_goes_back_as_an_error(self, app, test_user, outside):
        person = app.test_client()
        sign_in(person, test_user)
        cid = register(outside).get_json()["client_id"]
        for more in ({"response_type": "token"}, {"code_challenge_method": "plain"}, {"code_challenge": ""}):
            assert "error=invalid_request" in person.get("/oauth/authorize", base_url=BASE, query_string=ask(cid, **more)).location
        assert "error=invalid_target" in person.get("/oauth/authorize", base_url=BASE, query_string=ask(cid, resource="https://other.example/mcp")).location
        assert "error=access_denied" in allow(person, ask(cid), answer="no").location
        assert "code=" not in allow(person, ask(cid), answer="no").location

    def test_the_page_says_what_each_choice_means(self, app, test_user, test_admin, outside):
        cid = register(outside).get_json()["client_id"]
        for user, whole in ((test_user, False), (test_admin, True)):
            person = app.test_client()
            sign_in(person, user)
            page = person.get("/oauth/authorize", base_url=BASE, query_string=ask(cid)).get_data(True)
            for part in ("Connect ChatGPT", 'id="may-write"', 'id="may-read"', "goes to the bin", "Add, change or delete anything", "is sent to ChatGPT"):
                assert part in page
            assert ("delete a whole case" in page) is whole
            assert re.search(r'value="write"[^>]*checked', page) and not re.search(r'value="read"[^>]*checked', page)
        page = person.get("/oauth/authorize", base_url=BASE, query_string=ask(cid, scope="read")).get_data(True)
        assert re.search(r'value="read"[^>]*checked', page) and not re.search(r'value="write"[^>]*checked', page)

    def test_allow_needs_the_page(self, app, test_user, outside):
        person = app.test_client()
        sign_in(person, test_user)
        cid = register(outside).get_json()["client_id"]
        reply = person.post("/oauth/authorize", base_url=BASE, query_string=ask(cid), data={"answer": "allow"})
        assert "code=" not in reply.headers.get("Location", "")

    def test_an_intern_cannot(self, app, db, root, outside):
        from services.users import create_user, get_user_by_id
        intern = get_user_by_id(create_user("intern@example.com", "InternPass1!", role="intern"))
        person = app.test_client()
        sign_in(person, intern)
        cid = register(outside).get_json()["client_id"]
        assert allow(person, ask(cid)).status_code in (302, 403)
        assert db.execute("SELECT COUNT(*) FROM oauth_grants").fetchone()[0] == 0

    def test_someone_made_an_intern_loses_it(self, db, gpt, test_user):
        db.execute("UPDATE users SET role = 'intern' WHERE id = ?", (test_user.id,))
        db.commit()
        assert rpc(gpt.client, gpt.secret, "ping").status_code == 401

    def test_a_code_works_once(self, app, test_user, outside):
        _, cid, code, got = connect(app, test_user, outside)
        assert token(outside, code, cid).get_json()["error"] == "invalid_grant"
        assert rpc(outside, got["access_token"], "ping").status_code == 401      # somebody else had it

    @pytest.mark.parametrize("wrong", [{"code_verifier": "w" * 50}, {"code_verifier": ""}, {"redirect_uri": "https://chatgpt.com/connector/x"},
                                       {"client_id": "other"}, {"code": "x"}, {"resource": "https://other.example"}, {"grant_type": "password"}])
    def test_a_code_needs_all_of_it(self, app, test_user, outside, wrong):
        person = app.test_client()
        sign_in(person, test_user)
        cid = register(outside).get_json()["client_id"]
        code = parse_qs(urlsplit(allow(person, ask(cid)).location).query)["code"][0]
        assert token(outside, code, cid, **wrong).status_code == 400

    def test_a_new_pair(self, app, test_user, outside, monkeypatch):
        _, cid, _, got = connect(app, test_user, outside)
        again = lambda secret, client=cid: outside.post("/oauth/token", base_url=BASE, data={  # noqa: E731
            "grant_type": "refresh_token", "refresh_token": secret, "client_id": client})
        assert again(got["refresh_token"], "other").status_code == 400
        assert again(got["access_token"]).status_code == 400
        new = again(got["refresh_token"]).get_json()
        assert rpc(outside, new["access_token"], "ping").status_code == 200
        assert again(got["refresh_token"]).status_code == 200                    # the answer was lost on the way
        now = oauth.time.time
        monkeypatch.setattr(oauth.time, "time", lambda: now() + 600)
        assert again(got["refresh_token"]).status_code == 400                    # used much later: stolen
        assert rpc(outside, new["access_token"], "ping").status_code == 401

    def test_it_runs_out(self, gpt, monkeypatch):
        now = oauth.time.time
        monkeypatch.setattr(oauth.time, "time", lambda: now() + oauth.ACCESS + 5)
        assert rpc(gpt.client, gpt.secret, "ping").status_code == 401

    def test_only_hashes_are_kept(self, app, db, test_user, outside):
        _, _, code, got = connect(app, test_user, outside)
        kept = json.dumps([list(r) for t in ("oauth_clients", "oauth_grants", "oauth_secrets") for r in db.execute(f"SELECT * FROM {t}")])
        assert not any(x in kept for x in (code, got["access_token"], got["refresh_token"]))

    def test_it_ends(self, app, db, test_user, outside):
        from services.users import create_user, get_user_by_id, set_user_active, set_user_password
        person, cid, _, got = connect(app, test_user, outside)
        page = person.get("/account", base_url=BASE).get_data(True)
        assert BASE + "/mcp" in page and "Can read and change" in page
        number = re.search(r'name="connection" value="(\d+)"', page)[1]
        other = get_user_by_id(create_user("other@example.com", "OtherPass1!", role="admin"))
        stranger = app.test_client()
        sign_in(stranger, other)
        for who, status in ((stranger, 200), (person, 401)):
            who.post("/account", base_url=BASE, data={"_csrf_token": "t", "form_name": "disconnect", "connection": number})
            assert rpc(outside, got["access_token"], "ping").status_code == status
        for end in (lambda: set_user_password(test_user.id, "Another1!"), lambda: set_user_active(test_user.id, False)):
            got = connect(app, test_user, outside)[3]
            end()
            assert rpc(outside, got["access_token"], "ping").status_code == 401
            assert db.execute("SELECT COUNT(*) FROM oauth_secrets").fetchone()[0] == 0

    def test_revoke(self, gpt):
        assert gpt.client.post("/oauth/revoke", base_url=BASE, data={"token": gpt.secret}).status_code == 200
        assert rpc(gpt.client, gpt.secret, "ping").status_code == 401


# ---- The protocol ----------------------------------------------------------

class TestProtocol:
    def test_the_older_way(self, gpt):
        said = rpc(gpt.client, gpt.secret, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}).get_json()["result"]
        assert said["protocolVersion"] == "2025-06-18" and said["serverInfo"]["name"] == "case-organizer" and said["instructions"]
        assert rpc(gpt.client, gpt.secret, "initialize", {"protocolVersion": "1999-01-01"}).get_json()["result"]["protocolVersion"] == "2025-11-25"
        told = gpt.client.post("/mcp", base_url=BASE, headers={"Authorization": "Bearer " + gpt.secret}, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert told.status_code == 202 and not told.data
        assert "resultType" not in rpc(gpt.client, gpt.secret, "tools/list").get_json()["result"]

    def test_the_newer_way(self, gpt):
        def send(method, params=None, version=mcp.MODERN, **headers):
            return rpc(gpt.client, gpt.secret, method, {**(params or {}), "_meta": {"io.modelcontextprotocol/protocolVersion": version}},
                       **{"MCP-Protocol-Version": version, "Mcp-Method": method, **headers})
        found = send("server/discover").get_json()["result"]
        assert mcp.MODERN in found["supportedVersions"] and found["resultType"] == "complete" and found["ttlMs"]
        assert send("tools/list").get_json()["result"]["cacheScope"] == "private"
        call = {"name": "find_cases", "arguments": {}}
        assert send("tools/call", call, **{"Mcp-Name": "find_cases"}).get_json()["result"]["resultType"] == "complete"
        assert send("tools/call", call, **{"Mcp-Name": "=?base64?" + b64(b"find_cases") + "?="}).status_code == 200
        for reply, code in ((send("tools/call", call), -32020), (send("ping", **{"Mcp-Method": "x"}), -32020), (send("ping", version="2031-01-01"), -32022)):
            assert reply.status_code == 400 and reply.get_json()["error"]["code"] == code
        assert send("what/ever").status_code == 404

    def test_nonsense(self, gpt):
        for body in (b"", b"[]", b"{}", b"nonsense", b'{"jsonrpc":"2.0","id":1,"method":7}', b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]'):
            assert gpt.client.post("/mcp", base_url=BASE, data=body, content_type="application/json",
                                   headers={"Authorization": "Bearer " + gpt.secret}).status_code == 400
        assert rpc(gpt.client, gpt.secret, "tools/call", {"name": "purge"}).get_json()["error"]["code"] == -32602
        assert rpc(gpt.client, gpt.secret, "tools/call", {"name": ["x"]}).get_json()["error"]["code"] == -32602
        assert rpc(gpt.client, gpt.secret, "ping", **{"MCP-Protocol-Version": "2031-01-01"}).status_code == 400
        for method in ("get", "delete"):
            assert getattr(gpt.client, method)("/mcp", base_url=BASE, headers={"Authorization": "Bearer " + gpt.secret}).status_code == 405

    def test_every_tool_says_what_it_does(self, gpt):
        tools = rpc(gpt.client, gpt.secret, "tools/list").get_json()["result"]["tools"]
        assert len(tools) == len(mcp.TOOLS)
        for t in tools:
            assert t["description"] and t["inputSchema"]["additionalProperties"] is False
            assert {"readOnlyHint", "destructiveHint", "openWorldHint"} <= t["annotations"].keys()
            assert set(t["inputSchema"].get("required", [])) <= t["inputSchema"]["properties"].keys()
            if "file" in t["inputSchema"]["properties"]:
                assert t["_meta"]["openai/fileParams"] == ["file"]
        assert len(mcp.INSTRUCTIONS) < 1200

    def test_wrong_boxes(self, gpt):
        assert "missing" in gpt.no("open_case")
        assert "there is no" in gpt.no("find_cases", wrods="x")
        assert "must be text" in gpt.no("find_cases", words=5)
        assert "whole number" in gpt.no("delete_event", id="5")
        assert "whole number" in gpt.no("delete_event", id=True)
        assert "one of" in gpt.no("calendar", kinds=["party"])

    def test_only_read(self, app, test_user, outside):
        reader = Assistant(outside, connect(app, test_user, outside, may="read")[3]["access_token"])
        names = {t["name"] for t in rpc(outside, reader.secret, "tools/list").get_json()["result"]["tools"]}
        assert names == {t.name for t in mcp.TOOLS.values() if t.reads}
        for t in mcp.TOOLS.values():
            if not t.reads:
                assert "may only read" in reader.no(t.name)
        reader("find_cases")


# ---- The tools -------------------------------------------------------------

class TestCases:
    def test_open_find_change(self, gpt, case, db):
        assert re.fullmatch(r"\d{4}/[A-Z][a-z]{2}/Asha Verma v\. State of Delhi", case)
        assert gpt("find_cases", words="asha")["cases"][0]["case"] == case
        assert gpt("find_cases")["cases"][0]["case"] == case
        assert "already" in gpt.no("create_case", petitioner="Asha Verma", respondent="State of Delhi", our_party="Petitioner")
        court = gpt("save_court_details", case=case, court="Delhi High Court", case_no="Bail Appln. 1/2026", bench="Mehta, Rao")
        assert court["case_no"] == "Bail Appln. 1/2026"
        assert "16 letters" in gpt.no("save_court_details", case=case, cnr="12")
        party = gpt("save_party", case=case, name="State of Delhi", notice=TODAY)
        assert gpt("save_party", case=case, id=party["id"], served="Not yet")["name"] == "State of Delhi"
        gpt("save_application", case=case, title="Interim bail", status="Pending")
        gpt("save_earlier_case", case=case, court="Sessions Court", case_no="12/2025", result="Dismissed")
        gpt("change_case", case=case, respondent_address="Tis Hazari", origin_court="Tis Hazari", add_to_note="Second note")
        page = gpt("open_case", case="asha verma")                    # a few words are enough when only one fits
        assert page["case"] == case and page["petitioner"] == "Asha Verma" and page["our_party"] == "Petitioner"
        assert page["note"] == "First note\n\nSecond note"
        assert page["details"]["respondent_address"] == "Tis Hazari" and page["details"]["petitioner_contact"] == "98100 00000"
        assert page["details"]["origin_court"] == "Tis Hazari"
        assert page["parties"][0]["served"] == "Not yet" and page["applications"][0]["title"] == "Interim bail"
        assert page["earlier_cases"][0]["case_no"] == "12/2025"
        gpt("remove_case_entry", kind="party", id=party["id"])
        assert "parties" not in gpt("open_case", case=case)
        assert db.execute("SELECT created_by FROM case_events").fetchall() == []

    def test_names_a_folder_cannot_have(self, gpt):
        made = gpt("create_case", petitioner="M/s Suri & Co.", respondent="State & Anr.", our_party="Petitioner")["case"]
        assert made.endswith("/Ms Suri & Co. v. State & Anr")
        page = gpt("open_case", case=made)
        assert page["petitioner"] == "M/s Suri & Co." and page["respondent"] == "State & Anr."
        assert "already" in gpt.no("create_case", petitioner="M/s Suri & Co.", respondent="State & Anr.", our_party="Petitioner")

    def test_two_that_fit_are_not_guessed(self, gpt, case):
        gpt("create_case", petitioner="Asha Verma", respondent="Union of India", our_party="Petitioner")
        assert "Which of these?" in gpt.no("open_case", case="Asha Verma")
        assert "No case" in gpt.no("open_case", case="Nobody")
        assert gpt.no("open_case", case="2026/Dec/Nobody v. None")

    @pytest.mark.parametrize("path", ["../../etc", "2026/../..", "2026/Dec/../../..", "2026/Dec/..", "/etc/passwd", "2026/Dec/a/../../../b"])
    def test_out_of_the_store(self, gpt, case, path):
        gpt.no("open_case", case=path)
        gpt.no("change_case", case=path, note="x")
        for name, given in (("list_folder", {"path": path}), ("read_file", {"path": path}), ("get_file", {"path": path}),
                            ("delete_files", {"paths": [path]}), ("rename_file", {"path": path, "name": "x"}),
                            ("add_file", {"folder": path, "text": "x", "name": "x.txt"}), ("make_folder", {"inside": path, "name": "Drafts"})):
            gpt.no(name, **given)


class TestCalendar:
    def test_a_hearing_from_start_to_end(self, gpt, case):
        first = gpt("add_event", case=case, kind="hearing", date=TODAY, purpose="Bail", start_time="10:30", item_no="12")["event"]
        assert first["title"] == "Hearing" and first["start_time"] == "10:30" and first["item_no"] == "12"
        assert gpt("add_event", case=case, kind="hearing", date=TODAY)["already_there"]
        done = gpt("note_hearing", id=first["id"], outcome="Notice issued", next_date=LATER, next_purpose="Reply",
                   to_be_done=[{"what": "File reply", "who": "State", "due": SOON}, {"what": "Serve"}])
        assert done["hearing"]["outcome"] == "Notice issued" and done["next_hearing"]["date"] == LATER and done["next_hearing"]["purpose"] == "Reply"
        again = gpt("note_hearing", id=first["id"], order_text="Issue notice.", to_be_done=[{"what": "File reply", "due": SOON}])
        assert again["hearing"]["outcome"] == "Notice issued" and again["next_hearing"]["id"] == done["next_hearing"]["id"]
        kept = gpt("calendar", case=case)["events"]
        assert [e["event_type"] for e in kept].count("hearing") == 2 and [e["title"] for e in kept].count("File reply") == 1
        assert gpt("next_hearings")["hearings"][0]["date"] in (TODAY, LATER)
        order = gpt("attach_order", id=first["id"], content_base64=b64(pdf("Issue notice to the State")), name="x.pdf")
        assert "Issue notice" in order["words_of_the_order"]
        assert "Issue notice" in gpt("read_file", path=order["file"])["text"][0]["text"]
        page = gpt("open_case", case=case)
        assert [h.get("order_file") for h in page["hearings"]] == [None, order["file"]]
        assert {s["what"]: s["done"] for s in page["to_be_done"]} == {"File reply": False, "Serve": False}

    def test_the_others(self, gpt, case, test_user):
        e = gpt("add_event", case=case, kind="deadline", date=SOON, title="Reply", for_people=["TESTUSER@example.com"],
                remind=[{"kind": "at_time", "at_time": "09:00"}])["event"]
        assert e["for_people"] == ["testuser@example.com"]
        assert "not one person" in gpt.no("add_event", case=case, kind="task", date=SOON, title="x", for_people=["Nobody"])
        assert gpt("change_event", id=e["id"], date=LATER, notes="Moved")["event"]["date"] == LATER
        assert gpt("mark_done", id=e["id"])["event"]["status"] == "done"
        filing = gpt("add_event", case=case, kind="filing", date=SOON, title="Vakalatnama")["event"]
        assert gpt("mark_done", id=filing["id"], done_on=TODAY)["event"]["filed_on"] == TODAY
        hearing = gpt("add_event", case=case, kind="hearing", date=SOON)["event"]
        assert "note_hearing" in gpt.no("mark_done", id=hearing["id"])
        gpt("add_event", case=case, kind="task", date=TODAY, title="Call", repeat="weekly")
        days = [e["date"] for e in gpt("calendar")["events"] if e["title"] == "Call"]
        assert len(days) == 5 and days == sorted(set(days))
        assert {e["event_type"] for e in gpt("calendar", kinds=["hearing"])["events"]} == {"hearing"}
        assert gpt("delete_event", id=hearing["id"])["deleted"]["id"] == hearing["id"]
        assert gpt.no("change_event", id=hearing["id"], date=LATER)
        for wrong in ({"date": "2026-02-30"}, {"date": "tomorrow"}, {"date": SOON, "start_time": "25:00"}):
            assert gpt.no("add_event", case=case, kind="hearing", **wrong)
        assert gpt.no("calendar", from_date=LATER, to_date=TODAY)


class TestFiles:
    def test_file_a_paper(self, gpt, case, root):
        paper = b64(pdf("Rejoinder"))
        assert "Which" not in gpt.no("file_in_case", case=case, category="Criminal", content_base64=paper, name="r.pdf")
        done = gpt("file_in_case", case=case, category="Criminal", matter="Anticipatory Bail", folder="Pleadings", title="Rejoinder",
                   date=TODAY, content_base64=paper, name="r.pdf")
        assert (root / done["file"]).is_file() and "/Pleadings/" in done["file"]
        assert gpt("file_in_case", case=case, category="Criminal", matter="Anticipatory Bail", folder="Pleadings", title="Rejoinder",
                   date=TODAY, content_base64=paper, name="r.pdf")["already_there"]
        other = b64(pdf("Another"))
        same_name = dict(case=case, category="Criminal", matter="Anticipatory Bail", folder="Pleadings", title="Rejoinder", date=TODAY, content_base64=other, name="r.pdf")
        assert gpt.no("file_in_case", **same_name)
        assert (root / gpt("file_in_case", **same_name, if_name_is_taken="both")["file"]).is_file()
        brief = gpt("file_in_case", case=case, category="Brief", content_base64=paper, name="b.pdf")["file"]
        assert (root / brief).is_file()
        assert gpt("open_case", case=case)["brief"] == brief

    def test_work_with_files(self, gpt, case, root):
        made = gpt("make_case_folders", case=case, matter="Anticipatory Bail")
        folder = made["folder"]
        assert "Drafts" in " ".join(made["made"]) and gpt("list_folder")["items"][0]["folder"] is True
        one = gpt("add_file", folder=f"{folder}/Drafts", text="Dear Sir", name="Letter.txt")["file"]
        two = gpt("add_file", folder=f"{folder}/Drafts", content_base64=b64(pdf("one\ftwo\fthree")), name="Two.pdf")["file"]
        assert gpt.no("add_file", folder=f"{folder}/Drafts", text="Other", name="Letter.txt")
        assert gpt.no("add_file", folder=f"{folder}/Drafts", content_base64=b64(b"MZ not a pdf"), name="Bad.pdf")
        assert gpt.no("add_file", folder=f"{folder}/Drafts", content_base64=b64(b"MZ"), name="Bad.exe")
        assert gpt.no("add_file", folder=f"{folder}/Drafts", content_base64="***", name="Bad.pdf")
        assert gpt.no("add_file", folder=f"{folder}/Drafts", name="Bad.pdf")
        read = gpt("read_file", path=two, pages=2)
        assert read["pages_in_all"] == 3 and read["next_page"] == 3 and [p["page"] for p in read["text"]] == [1, 2]
        assert gpt("read_file", path=two, from_page=3)["text"][0]["text"] == "three"
        assert "3 pages" in gpt.no("read_file", path=two, from_page=9)
        assert gpt("read_file", path=one)["text"][0]["text"] == "Dear Sir"
        assert any(i["path"] == one for i in gpt("search_files", words="letter")["items"])
        new = gpt("rename_file", path=one, name="Notice")["path"]
        assert new.endswith("Notice.txt")
        moved = gpt("move_files", paths=[new], into=f"{folder}/Notes")
        assert (root / folder / "Notes/Notice.txt").is_file()
        gpt("undo_files", undo=moved["undo"])
        assert (root / new).is_file()
        gpt("delete_files", paths=[new])
        assert not (root / new).exists()
        gone = gpt("list_bin")["items"][0]
        gpt("restore_files", tokens=[gone["token"]])
        assert (root / new).is_file()
        assert (root / gpt("join_files", paths=[two, two], into=f"{folder}/Drafts", name="Joined")["file"]).is_file()
        assert gpt("make_folder", inside=folder, name="Research")["folder"] if not (root / folder / "Research").exists() else True

    def test_a_word_file(self, gpt, case, root):
        import zipfile
        folder = gpt("make_case_folders", case=case, matter="Anticipatory Bail")["folder"] + "/Drafts"
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        for name, body, says in (("Good", "<w:p><w:r><w:t>Dear</w:t><w:tab/><w:t>Sir</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>In a table</w:t></w:r></w:p></w:tc></w:tr></w:tbl>", "Dear Sir\nIn a table"),
                                 ("Bad", "<w:p>", None)):
            with zipfile.ZipFile(root / folder / f"{name}.docx", "w") as z:
                z.writestr("word/document.xml", f"<w:document {ns}><w:body>{body}</w:body></w:document>")
            if says:
                assert gpt("read_file", path=f"{folder}/{name}.docx")["text"][0]["text"] == says
            else:
                assert "damaged" in gpt.no("read_file", path=f"{folder}/{name}.docx")

    def test_links(self, app, gpt, case, root, test_user):
        folder = gpt("make_case_folders", case=case, matter="Anticipatory Bail")["folder"] + "/Drafts"
        path = gpt("add_file", folder=folder, text="Dear Sir", name="Letter.txt")["file"]
        stranger = app.test_client()
        got = stranger.get(gpt("get_file", path=path)["download"])
        assert got.data == b"Dear Sir" and "attachment" in got.headers["Content-Disposition"]
        send = gpt("get_upload_link", folder=folder, name="Sent.pdf")["send_to"]
        assert stranger.get(send).status_code == 404
        assert stranger.put(gpt("get_file", path=path)["download"], data=b"x").status_code == 404
        assert stranger.put(send, data=b"not a pdf").status_code == 409
        assert stranger.put(send, data=pdf()).status_code == 200 and (root / folder / "Sent.pdf").is_file()
        assert stranger.put(send, data=pdf("other")).status_code == 409             # never over another
        assert stranger.get(send[:-3] + "abc").status_code == 404
        from services.users import set_user_active
        link = gpt("get_file", path=path)["download"]
        set_user_active(test_user.id, False)
        assert stranger.get(link).status_code == 404

    @pytest.mark.parametrize("url", ["http://files.oaiusercontent.com/x", "https://127.0.0.1/x", "https://oaiusercontent.com.evil.example/x", "file:///etc/passwd",
                                     "https://a@files.oaiusercontent.com/x", "https://files.oaiusercontent.com:8443/x", "https://192.168.1.8/x", "", "https://["])
    def test_a_file_is_only_fetched_from_the_chat(self, gpt, case, url, monkeypatch):
        monkeypatch.setattr(mcp.urllib.request.OpenerDirector, "open", lambda *a, **k: pytest.fail("it was opened"))
        assert "not from the chat" in gpt.no("file_in_case", case=case, category="Brief", file={"download_url": url, "file_id": "f", "file_name": "x.pdf"})

    def test_an_attached_file(self, gpt, case, root, monkeypatch):
        monkeypatch.setattr(mcp.urllib.request.OpenerDirector, "open", lambda *a, **k: io.BytesIO(pdf()))
        given = {"download_url": "https://files.oaiusercontent.com/file-1", "file_id": "f", "file_name": "Order.pdf", "mime_type": "application/pdf"}
        assert gpt("file_in_case", case=case, category="Brief", file=given)["file"].endswith("Brief.pdf")

    def test_a_redirect_is_looked_at_too(self):
        with pytest.raises(mcp.ToolError):
            mcp._Stay().redirect_request(None, None, 302, "", {}, "http://169.254.169.254/")


class TestTheRest:
    def test_case_law(self, gpt, case, root):
        given = dict(petitioner="Arnesh Kumar", respondent="State of Bihar", court_type="Supreme Court", year=2014, category="Criminal",
                     subject="498A (Cruelty/Dowry)", note="Arrest is not automatic", content_base64=b64(pdf("Arrest brings humiliation")), name="a.pdf")
        done = gpt("add_case_law", **given, citations=[{"journal": "SCC", "year": 2014, "volume": "8", "page": "273"}])
        found = gpt("search_case_law", words="humiliation")["judgments"][0]
        assert found["id"] == done["id"] and "273" in found["citation"] and found["note"] == "Arrest is not automatic"
        assert "humiliation" in gpt("read_file", path=found["file"])["text"][0]["text"]
        assert "ear" in gpt.no("search_case_law", year="soon")
        assert "too long" in gpt.no("create_case", petitioner="x" * 300, respondent="y", our_party="Petitioner")
        assert gpt.no("add_case_law", **given, citations=[{"journal": "SCC", "year": 2014, "page": "273"}])

    def test_office_report(self, app, gpt, case, root):
        gpt("add_event", case=case, kind="hearing", date=SOON, purpose="Reply")
        assert gpt("draft_office_report", case=case)["report"]["title"]
        made = gpt("make_office_report", case=case, report={"this_time": "Arguments on bail", "notes": "Press for early hearing"})
        assert (root / made["file"]).is_file() and made["report"]["this_time"] == "Arguments on bail"
        assert app.test_client().get(made["download"]).data.startswith(b"%PDF")
        assert gpt("open_case", case=case)["office_reports"][0]["rel"] == made["file"]
        assert "there is no" in gpt.no("make_office_report", case=case, report={"nonsense": "x"})

    def test_what_was_changed_is_shown(self, app, test_user, outside, root):
        person, _, _, got = connect(app, test_user, outside)
        gpt = Assistant(outside, got["access_token"])
        case = gpt("create_case", petitioner="A & Sons", respondent="B", our_party="Petitioner")["case"]
        gpt("find_cases")
        page = person.get("/account", base_url=BASE).get_data(True)
        assert "Create a case" in page and "Find cases" not in page and "A &amp; Sons" in page
        assert case

    def test_the_plugin(self, app, test_user, root):
        import zipfile
        person = app.test_client()
        sign_in(person, test_user)
        z = zipfile.ZipFile(io.BytesIO(person.get("/account/plugin.zip", base_url=BASE).data))
        about = json.loads(z.read(".codex-plugin/plugin.json"))
        assert re.fullmatch(r"case-organizer-[0-9a-f]{6}", about["name"]) and about["interface"]["displayName"] == "Case Organizer"
        assert about["interface"]["composerIcon"].removeprefix("./") in z.namelist()
        assert about["mcpServers"] == "./.mcp.json" and not {"plugin.json", "mcp.json"} & set(z.namelist())     # see account_plugin
        server = json.loads(z.read(".mcp.json"))["mcpServers"]["case-organizer"]
        auth, told = server["extensions"]["com.openai"]["auth"], person.get("/.well-known/oauth-authorization-server", base_url=BASE).get_json()
        assert server["url"] == auth["resource"] == BASE + "/mcp" and auth["type"] == "oauth"
        assert [auth[k] for k in ("authorizationUrl", "tokenUrl", "registrationUrl")] == [
            told[k] for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint")]
        again = zipfile.ZipFile(io.BytesIO(person.get("/account/plugin.zip", base_url=BASE).data))
        assert json.loads(again.read(".codex-plugin/plugin.json"))["name"] == about["name"]       # the same until something changes
        assert person.get("/account/plugin.zip", base_url="http://localhost").status_code == 200       # this computer
        skills = [n for n in z.namelist() if n.endswith("SKILL.md")]
        assert len(skills) == 5
        for n in skills:
            text = z.read(n).decode()
            assert text.startswith("---\nname: " + n.split("/")[1] + "\ndescription: ")
            for word in re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", text):      # tools it speaks of are there
                assert word in mcp.TOOLS or any(word in t.boxes for t in mcp.TOOLS.values()) or word in mcp.REPORT_BOXES, (n, word)


def refused_by_chatgpt(data):
    """What OpenAI's upload check would say, rule by rule, from
    developers.openai.com/plugins/deploy/submission-errors (December 2026)."""
    import zipfile
    from PIL import Image
    z, wrong = zipfile.ZipFile(io.BytesIO(data)), []

    def rule(name, holds):
        if not holds:
            wrong.append(name)

    def text(box, name, longest, where="", needed=True):
        value = box.get(name)
        rule(f"{where}{name}", value is None and not needed or isinstance(value, str) and value.strip()
             and len(value) <= longest and not re.search(r"[\x00-\x09\x0b-\x1f\x7f]", value))

    names = z.namelist()
    rule("archive size", len(data) < 100e6 and len(names) < 5000 and z.testzip() is None)
    rule("archive paths", len({n.casefold() for n in names}) == len(names) and not any(
        n != n.strip() or "\\" in n or n.startswith("/") or "//" in n or ".." in n.split("/") or n.count("/") > 19 for n in names))
    rule("one manifest", {n for n in names if n.endswith("plugin.json")} == {".codex-plugin/plugin.json"})
    about = json.loads(z.read(".codex-plugin/plugin.json"))
    rule("name", re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", about["name"]) and len(about["name"]) <= 64)
    rule("version", re.fullmatch(r"\d+\.\d+\.\d+", about["version"]))
    text(about, "description", 1024)
    text(about.get("author", {}), "name", 120, "author.")
    face = about.get("interface", {})
    for name, longest in (("displayName", 30), ("shortDescription", 30), ("longDescription", 4000), ("developerName", 80)):
        text(face, name, longest, "interface.")
    rule("category", face.get("category") in {
        "Productivity", "Creativity", "Developer Tools", "Business & Operations", "Data & Analytics", "Communication",
        "Education & Research", "Security", "Finance", "Healthcare", "Travel", "Entertainment", "Other"})
    able, asks = face.get("capabilities"), face.get("defaultPrompt", [])
    rule("capabilities", isinstance(able, list) and len(able) <= 20 and all(isinstance(c, str) and 0 < len(c.strip()) <= 120 for c in able))
    rule("defaultPrompt", len(asks) <= 3 and len(set(asks)) == len(asks) and all(0 < len(a.strip()) <= 128 and "\n" not in a for a in asks))
    for name in ("websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL"):
        rule(name, name not in face or re.fullmatch(r"https://[^\s@]{1,1000}", face[name]))
    for name in ("logo", "composerIcon"):
        path = face.get(name, "")
        rule(name, path.startswith("./") and path[2:] in names)
        if path[2:] in names:
            picture = Image.open(io.BytesIO(z.read(path[2:])))
            rule(name + " picture", picture.format == "PNG" and path.endswith(".png") and picture.width == picture.height
                 and 48 <= picture.width <= 4096 and len(z.read(path[2:])) <= 5 * 2**20)
    rule("skills", about.get("skills") == "./skills/")
    folders = {n.split("/")[1] for n in names if n.startswith("skills/")}
    said = []
    for folder in folders:
        rule(f"skill {folder}", f"skills/{folder}/SKILL.md" in names and not folder.startswith("."))
        head, body = re.fullmatch(r"---\n(.*?)\n---\n(.*)", z.read(f"skills/{folder}/SKILL.md").decode(), re.S).groups()
        box = dict(line.split(": ", 1) for line in head.split("\n"))
        said.append(box["name"])
        rule(f"skill {folder} head", set(box) == {"name", "description"} and 0 < len(box["description"]) <= 1024 and body.strip()
             and not any(": " in v or " #" in v or v[0] in "[]{}>|*&!%#`@,?'\"-" for v in box.values()))       # plain YAML
        rule(f"skill {folder} name", len(about["name"] + ":" + box["name"]) <= 64)
    rule("skill names", said and len(set(said)) == len(said))
    rule("mcpServers", about.get("mcpServers") == "./.mcp.json" and ".mcp.json" in names)
    servers = json.loads(z.read(".mcp.json"))["mcpServers"]
    rule("one server", len(servers) == 1 and all(n.strip() for n in servers))
    for server in servers.values():
        auth = server["extensions"]["com.openai"]["auth"]
        rule("sign-in", auth["type"] == "oauth" and auth["client"] == {"mode": "dcr"})
        rule("sign-in addresses", all(re.fullmatch(r"https://[^\s@#]+", u) for u in (
            server["url"], *(auth[k] for k in ("authorizationUrl", "tokenUrl", "registrationUrl", "resource", "authorizationServerBase")))))
    return wrong


def test_chatgpt_takes_the_plugin(app, test_user, root):
    person = app.test_client()
    sign_in(person, test_user)
    data = person.get("/account/plugin.zip", base_url=BASE).data
    assert refused_by_chatgpt(data) == []


# ---- Walls -----------------------------------------------------------------

class TestWalls:
    def test_a_token_opens_nothing_else(self, gpt, case):
        for path in ("/", "/api/files/list", "/settings", "/api/chat/people", "/account"):
            assert gpt.client.get(path, base_url=BASE, headers={"Authorization": "Bearer " + gpt.secret}).status_code in (302, 401)

    def test_a_cookie_does_not_open_the_tools(self, app, test_user, root):
        person = app.test_client()
        sign_in(person, test_user)
        for name in mcp.TOOLS:
            said = person.post("/mcp", base_url=BASE, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": name, "arguments": {"case": "2026/Dec/A v. B"}}}).get_json()["result"]
            assert said["isError"] and "structuredContent" not in said and "Sign in" in said["content"][0]["text"]

    def test_before_sign_in_only_the_names_are_told(self, app, outside, case, monkeypatch):
        """ChatGPT's cloud offers the sign-in only for tools that it can see."""
        def say(method, params=None, **headers):
            return outside.post("/mcp", base_url=BASE, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
        import app as module
        monkeypatch.setattr(module, "_acting_app", lambda *a: pytest.fail("the office was opened"))
        assert say("initialize", {"protocolVersion": "2025-11-25"}).get_json()["result"]["serverInfo"]["icons"]
        tools = say("tools/list").get_json()["result"]["tools"]
        assert len(tools) == len(mcp.TOOLS) and all(t["securitySchemes"][0]["type"] == "oauth2" for t in tools)
        asks = say("tools/call", {"name": "find_cases", "arguments": {}}).get_json()["result"]["_meta"]["mcp/www_authenticate"][0]
        assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource"' in asks and "error=" in asks and "error_description=" in asks
        # A sign-in that is over, or made up, still gets nothing at all; so does looking without asking.
        for secret in ("Bearer made-up", "Bearer ", "Basic eA==", ""):
            assert say("tools/list", Authorization=secret).status_code == 401, secret
        assert outside.get("/mcp", base_url=BASE).status_code == 401
        for odd in ("resources/list", "tools/anything", ""):
            assert say(odd).status_code == 401
        big = outside.post("/mcp", base_url=BASE, data=b'{"method":"ping","x":"' + b"a" * 30_000_000 + b'"}', content_type="application/json")
        assert big.status_code in (400, 401, 413)

    def test_acting_cannot_be_sent(self, outside, test_admin):
        for name in ("caseorg.acting", "Caseorg-Acting", "caseorg_acting"):
            assert outside.get("/api/files/list", headers={name: str(test_admin.id)}).status_code == 401

    def test_only_what_the_tools_need(self, app, test_admin, root):
        import app as module
        for rule in app.url_map.iter_rules():
            if rule.endpoint in module._ASSISTANT_MAY | module._ASSISTANT_DOORS | {"oauth_authorize", "static", "ping", "login", "setup", "forgot_password", "reset_password", "service_worker"}:
                continue
            path = re.sub(r"<int:[^>]+>", "1", rule.rule)
            path = re.sub(r"<[^>]+>", "x", path)
            method = next(m for m in sorted(rule.methods) if m not in {"HEAD", "OPTIONS"})
            reply = app.test_client().open(path, method=method, environ_overrides={module._ACTING: test_admin.id}, base_url=BASE)
            assert reply.status_code in (302, 303, 401, 403, 404, 405, 308), (rule.endpoint, reply.status_code)
        assert module._ASSISTANT_MAY <= set(app.view_functions) and module._ASSISTANT_DOORS <= set(app.view_functions)

    def test_large_and_many(self, app, outside, monkeypatch):
        assert outside.post("/oauth/register", base_url=BASE, data=b"x" * (2 * 1024 * 1024), content_type="application/json").status_code in (400, 413)
        monkeypatch.setattr(oauth, "_MOST_CLIENTS", 1)
        register(outside)
        assert register(outside).get_json()["error"] == "temporarily_unavailable"


def test_chatgpt_on_the_computer_signs_in_and_works(app, outside, test_user):
    """The desktop app: known by its document, and its answer comes back to this computer."""
    who, back = "https://chatgpt.com/oauth/codex/client.json", "http://127.0.0.1:45921/callback"
    with app.test_client() as person:
        sign_in(person, test_user)
        for may, scope in (("write", "read write"), ("read", "read")):
            code = parse_qs(urlsplit(allow(person, ask(who, back), may).headers["Location"]).query)["code"][0]
            given = token(outside, code, who, redirect_uri=back).get_json()
            assert given["scope"] == scope
            assert rpc(outside, given["access_token"], "tools/list").get_json()["result"]["tools"]


def test_chatgpts_cloud_signs_in_and_stays(app, outside, test_user):
    """The website and the Dot: asks to stay signed in, and can renew without the person."""
    assert "offline_access" in outside.get("/.well-known/oauth-authorization-server", base_url=BASE).get_json()["scopes_supported"]
    cid = register(outside).get_json()["client_id"]
    with app.test_client() as person:
        sign_in(person, test_user)
        page = person.get("/oauth/authorize", base_url=BASE, query_string=ask(cid, scope="read offline_access")).get_data(as_text=True)
        assert re.search(r'value="read"[^>]*checked', page)
        code = parse_qs(urlsplit(allow(person, ask(cid, scope="read write offline_access")).location).query)["code"][0]
    given = token(outside, code, cid).get_json()
    assert given["scope"] == "read write"
    again = outside.post("/oauth/token", base_url=BASE, data={
        "grant_type": "refresh_token", "refresh_token": given["refresh_token"], "client_id": cid}).get_json()
    assert rpc(outside, again["access_token"], "tools/list").get_json()["result"]["tools"]


def test_cancel_takes_back_what_the_app_kept(app, outside, test_user, test_admin):
    """ChatGPT keeps its permission when the plugin is removed, and uses it while the window is still open."""
    who, back = "https://chatgpt.com/oauth/codex/client.json", "http://127.0.0.1:45921/callback"

    def let_in(user):
        with app.test_client() as person:
            sign_in(person, user)
            code = parse_qs(urlsplit(allow(person, ask(who, back)).location).query)["code"][0]
        return token(outside, code, who, redirect_uri=back).get_json()["access_token"]

    mine, theirs = let_in(test_user), let_in(test_admin)
    with app.test_client() as person:
        sign_in(person, test_user)
        page = person.get("/oauth/authorize", base_url=BASE, query_string=ask(who, back)).get_data(as_text=True)
        assert "already has access" in page and "Cancel takes that away" in page
        assert rpc(outside, mine, "ping").status_code == 200                     # looking changes nothing
        assert "error=access_denied" in allow(person, ask(who, back), answer="no").location
        assert "already has access" not in person.get("/oauth/authorize", base_url=BASE, query_string=ask(who, back)).get_data(as_text=True)
    assert rpc(outside, mine, "ping").status_code == 401
    assert rpc(outside, theirs, "ping").status_code == 200


def test_the_server_shows_its_face(gpt, outside):
    """ChatGPT takes the icon, the name and the line about it from here, not from the person."""
    about = rpc(outside, gpt.secret, "initialize", {"protocolVersion": "2025-11-25"}).get_json()["result"]["serverInfo"]
    assert about["title"] == "Case Organizer" and about["description"] and about["websiteUrl"] == BASE
    icon = outside.get(about["icons"][0]["src"].removeprefix(BASE), base_url=BASE)          # without signing in
    assert icon.status_code == 200 and icon.data[:4] == b"\x89PNG"
