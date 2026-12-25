"""Letting an assistant such as ChatGPT or Claude act for one person.

OAuth 2.1 as those assistants expect it: the assistant introduces itself
(register), the person signs in here and presses Allow, the assistant gets a
code and turns it into two secrets.  One opens the door for an hour, the other
fetches the next pair.  Neither is the password, and only their hashes are kept.

Anyone may introduce themselves, so a name proves nothing.  What is allowed can
therefore only go to the assistants in HOSTS, or to a program on the person's
own computer.

Every function takes an open connection and leaves committing to the caller,
except where a secret that was stolen has to be cut off at once.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import sqlite3
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

# Host: its name, and where on it an answer may go.
HOSTS = {"chatgpt.com": ("ChatGPT", "/connector"), "claude.ai": ("Claude", "/api/mcp/"), "claude.com": ("Claude", "/api/mcp/")}
_OWN = {"localhost", "127.0.0.1", "::1"}
OWN = "A program on this computer"
SCOPES = ("read", "write")

CODE, ACCESS, REFRESH = 300, 3600, 90 * 86400
_AGAIN = 120            # an answer lost on the way may be asked for again this long
_MOST_CLIENTS = 500


class OAuthError(ValueError):
    def __init__(self, code: str, why: str) -> None:
        super().__init__(why)
        self.code = code


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


# ---- Who is asking ---------------------------------------------------------

def goes_to(redirect: str) -> str:
    """The name of the assistant that *redirect* leads to; "" when it is none."""
    try:
        at = urlsplit(redirect)
        host, port = at.hostname, at.port
    except ValueError:
        return ""
    if "#" in redirect or "@" in at.netloc or re.search(r"[^!-~]|\\|/\.", redirect):
        return ""
    if at.scheme == "https" and not port and host in HOSTS:
        name, folder = HOSTS[host]
        return name if at.path.startswith(folder) else ""
    return OWN if at.scheme == "http" and host in _OWN else ""


def _introduces_itself(client: str) -> str:
    """ChatGPT and Claude can also give an address on their own site instead of
    registering.  It is not opened: the answer can only go back to that same
    site, or to a program on this computer."""
    at = urlsplit(client)
    return HOSTS.get(at.netloc, ("",))[0] if at.scheme == "https" and len(at.path) > 1 else ""


def _same(given: str, known: str) -> bool:
    """A program on the person's own computer takes any free port."""
    if given == known:
        return True
    a, b = urlsplit(given), urlsplit(known)
    return a.scheme == b.scheme == "http" and a.hostname == b.hostname and (a.path, a.query) == (b.path, b.query)


def register(conn: sqlite3.Connection, data: Any) -> Dict[str, Any]:
    redirects = data.get("redirect_uris") if isinstance(data, dict) else None
    if not isinstance(redirects, list) or not 0 < len(redirects) <= 10 or not all(
            isinstance(r, str) and len(r) <= 500 and goes_to(r) for r in redirects):
        raise OAuthError("invalid_redirect_uri", "Only ChatGPT, Claude, or a program on this computer can be connected.")
    now = int(time.time())
    # Those that never got as far as Allow are forgotten.
    conn.execute("DELETE FROM oauth_clients WHERE created_at < ? AND id NOT IN (SELECT client_id FROM oauth_grants)", (now - 86400,))
    if conn.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] >= _MOST_CLIENTS:
        raise OAuthError("temporarily_unavailable", "Try again tomorrow.")
    client = secrets.token_urlsafe(18)
    conn.execute("INSERT INTO oauth_clients (id, redirects, created_at) VALUES (?, ?, ?)", (client, json.dumps(redirects), now))
    return {"client_id": client, "client_id_issued_at": now, "redirect_uris": redirects,
            "client_name": goes_to(redirects[0]), "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "scope": " ".join(SCOPES)}


def known(conn: sqlite3.Connection, client: str, redirect: str) -> str:
    """The assistant's name, or OAuthError when it is not the one it says."""
    name = goes_to(redirect)
    row = conn.execute("SELECT redirects FROM oauth_clients WHERE id = ?", (client,)).fetchone()
    if row is not None:
        fits = any(_same(redirect, r) for r in json.loads(row["redirects"]))
    else:
        fits = _introduces_itself(client) and name in (_introduces_itself(client), OWN)
    if not name or not fits:
        raise OAuthError("invalid_client", "This connection is not known here. Start again from the assistant.")
    return name


# ---- Allow, and the secrets ------------------------------------------------

def allow(conn: sqlite3.Connection, user_id: int, client: str, redirect: str, challenge: str, *, write: bool) -> str:
    """The person pressed Allow.  Returns the code for the assistant."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge or ""):
        raise OAuthError("invalid_request", "The assistant did not send a proper challenge.")
    now = int(time.time())
    grant = conn.execute(
        "INSERT INTO oauth_grants (user_id, client_id, name, scope, created_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, client, known(conn, client, redirect), "read write" if write else "read", now)).lastrowid
    return _secret(conn, grant, "code", CODE, challenge=challenge, redirect=redirect)


def _secret(conn: sqlite3.Connection, grant: int, kind: str, lasts: int, **more: str) -> str:
    secret = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO oauth_secrets (hash, grant_id, kind, expires_at, challenge, redirect) VALUES (?, ?, ?, ?, ?, ?)",
                 (_hash(secret), grant, kind, int(time.time()) + lasts, more.get("challenge"), more.get("redirect")))
    return secret


def _pair(conn: sqlite3.Connection, grant: Mapping[str, Any]) -> Dict[str, Any]:
    now = int(time.time())
    conn.execute("DELETE FROM oauth_secrets WHERE expires_at < ?", (now,))
    conn.execute("DELETE FROM oauth_grants WHERE created_at < ? AND id NOT IN (SELECT grant_id FROM oauth_secrets)", (now - CODE,))
    return {"access_token": _secret(conn, grant["id"], "access", ACCESS), "token_type": "Bearer", "expires_in": ACCESS,
            "refresh_token": _secret(conn, grant["id"], "refresh", REFRESH), "scope": grant["scope"]}


def _take(conn: sqlite3.Connection, secret: str, kind: str, client: str) -> Tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Use a code or a refresh secret.  Used a second time, somebody else has
    it: the whole connection ends."""
    now = int(time.time())
    row = conn.execute("SELECT * FROM oauth_secrets WHERE hash = ? AND kind = ? AND expires_at >= ?",
                       (_hash(secret or ""), kind, now)).fetchone()
    grant = row and conn.execute("SELECT * FROM oauth_grants WHERE id = ?", (row["grant_id"],)).fetchone()
    if not grant or grant["client_id"] != client:
        raise OAuthError("invalid_grant", "This has expired. Connect again.")
    first = conn.execute("UPDATE oauth_secrets SET used_at = ? WHERE hash = ? AND used_at IS NULL", (now, row["hash"])).rowcount
    if not first:
        used = conn.execute("SELECT used_at FROM oauth_secrets WHERE hash = ?", (row["hash"],)).fetchone()["used_at"]
        if kind == "code" or now - used > _AGAIN:
            end(conn, grant["id"])
            conn.commit()
            raise OAuthError("invalid_grant", "This was used before. Connect again.")
    return row, grant


def exchange(conn: sqlite3.Connection, code: str, client: str, redirect: str, verifier: str) -> Dict[str, Any]:
    row, grant = _take(conn, code, "code", client)
    proof = base64.urlsafe_b64encode(hashlib.sha256((verifier or "").encode("utf-8", "replace")).digest()).rstrip(b"=").decode()
    if redirect != row["redirect"] or not secrets.compare_digest(proof, row["challenge"]):
        end(conn, grant["id"])
        conn.commit()
        raise OAuthError("invalid_grant", "That does not match. Connect again.")
    return _pair(conn, grant)


def refresh(conn: sqlite3.Connection, secret: str, client: str) -> Dict[str, Any]:
    return _pair(conn, _take(conn, secret, "refresh", client)[1])


def check(conn: sqlite3.Connection, secret: str) -> Optional[Dict[str, Any]]:
    """The connection an access secret belongs to, while its owner may use the
    app.  Interns have no use of cases and files, so none of this either."""
    now = int(time.time())
    row = conn.execute(
        "SELECT g.* FROM oauth_secrets s JOIN oauth_grants g ON g.id = s.grant_id JOIN users u ON u.id = g.user_id"
        " WHERE s.hash = ? AND s.kind = 'access' AND s.expires_at >= ? AND u.is_active = 1 AND u.role != 'intern'",
        (_hash(secret or ""), now)).fetchone()
    if row is None:
        return None
    if now - (row["last_used_at"] or 0) > 60:
        conn.execute("UPDATE oauth_grants SET last_used_at = ? WHERE id = ?", (now, row["id"]))
    return dict(row)


def live(conn: sqlite3.Connection, grant: int) -> Optional[Dict[str, Any]]:
    """The same by its number, for a link that was made for it."""
    row = conn.execute("SELECT g.* FROM oauth_grants g JOIN users u ON u.id = g.user_id"
                       " WHERE g.id = ? AND u.is_active = 1 AND u.role != 'intern'", (grant,)).fetchone()
    return dict(row) if row else None


# ---- Seen and ended under AI Plugins ---------------------------------------

def connections(conn: sqlite3.Connection, user_id: int) -> List[Dict[str, Any]]:
    """One never finished is not shown."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM oauth_grants g WHERE user_id = ? AND EXISTS"
        " (SELECT 1 FROM oauth_secrets s WHERE s.grant_id = g.id AND s.kind = 'refresh' AND s.expires_at >= ?)"
        " ORDER BY id DESC", (user_id, int(time.time())))]


def changes(conn: sqlite3.Connection, user_id: int, page: int = 0, many: int = 50) -> Dict[str, Any]:
    """All that was changed for this person, the newest first, also by what is
    no longer connected.  Page 0 is the first page, not asked for by number."""
    at = max(page, 1)
    rows = [dict(r) for r in conn.execute("SELECT name, what, at FROM oauth_changes WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                                          (user_id, many + 1, (at - 1) * many))]
    return {"rows": rows[:many], "page": page, "newer": at - 1, "older": at + 1 if len(rows) > many else 0}


def note(conn: sqlite3.Connection, grant: Mapping[str, Any], what: str) -> None:
    conn.execute("INSERT INTO oauth_changes (grant_id, user_id, name, what, at) VALUES (?, ?, ?, ?, ?)",
                 (grant["id"], grant["user_id"], grant["name"], what[:300], int(time.time())))


def end(conn: sqlite3.Connection, grant: int, user_id: Optional[int] = None) -> bool:
    mine = "" if user_id is None else " AND user_id = ?"
    return bool(conn.execute(f"DELETE FROM oauth_grants WHERE id = ?{mine}", (grant, *([] if user_id is None else [user_id]))).rowcount)


def there_already(conn: sqlite3.Connection, user_id: int, client: str) -> List[Dict[str, Any]]:
    """What this app was allowed before.  ChatGPT keeps that when its plugin is removed."""
    return [g for g in connections(conn, user_id) if g["client_id"] == client]


def end_all(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("DELETE FROM oauth_grants WHERE user_id = ?", (user_id,))


def revoke(conn: sqlite3.Connection, secret: str) -> None:
    conn.execute("DELETE FROM oauth_grants WHERE id = (SELECT grant_id FROM oauth_secrets WHERE hash = ?)", (_hash(secret or ""),))
