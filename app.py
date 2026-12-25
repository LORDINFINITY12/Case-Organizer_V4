# ════════════════════════════════════════════════════════════════════
# IMPORTS & CONSTANTS
# ════════════════════════════════════════════════════════════════════
#
# Standard library, Flask/Werkzeug, and internal service imports.
# Also defines all application-wide constants: file-system root,
# allowed extensions, court/citation lookup tables, and spool dirs.
# ════════════════════════════════════════════════════════════════════

from __future__ import annotations

# ---- Standard library ----------------------------------------------------
import hashlib
import logging
import os
import re
import sqlite3
import shutil
import secrets
import tempfile
import zipfile
from concurrent.futures import TimeoutError as FutureTimeout
from io import BytesIO
from html.parser import HTMLParser
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta, timezone
import time
from functools import wraps
from pathlib import Path
import json
from typing import Dict, Any, Iterable, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

# ---- Flask / Werkzeug ---------------------------------------------------
from flask import (
    Request, Response,
    Flask, request, jsonify, session, redirect, url_for,
    render_template, render_template_string, flash, send_file, send_from_directory, g, abort,
    has_request_context, after_this_request,
)
from itsdangerous import BadSignature, URLSafeTimedSerializer
from markupsafe import Markup
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import BadRequest, InternalServerError, RequestEntityTooLarge
from werkzeug.test import EnvironBuilder, run_wsgi_app
from werkzeug.utils import secure_filename

# ---- Internal services ---------------------------------------------------
from services.db import get_app_db, close_app_db
from services.settings import settings_manager
from services.users import (
    create_user,
    count_users,
    count_admins,
    UserExistsError,
    EmailInUseError,
    authenticate_user,
    get_user_by_email,
    get_user_by_id,
    create_password_reset_token,
    get_password_reset,
    consume_password_reset,
    set_user_password,
    mark_user_login,
    list_users,
    set_user_active,
    delete_user,
    update_user_email,
    set_display_name,
    update_user_role,
    create_session,
    validate_session,
    delete_session,
    invalidate_user_sessions,
    cleanup_expired_sessions,
)
from services.email import send_email_async, EmailConfigError, clear_email_cache, email_ready
from services import calendar_events as cal
from services import court
from services import files as case_files
from services.files import FilesError, STANDARD_SUBDIRS
from services import invoices as inv
from services import reports
from services import reminders as rem
from services.digest import send_daily_digest
from services import mcp, oauth, pages
from services.proxy import LocalProxy, SessionCookies, client_ip
from services.rate_limit import is_rate_limited, record_success
from services import chat, chat_files
from services.chat import ChatError

log = logging.getLogger(__name__)  # module-level logger shared by all routes

# ---- App config (pulled from caseorg_config.py) ------------------------
try:
    import caseorg_config as config  # renamed to avoid clashing with Debian's 'config' module
except Exception as e:
    raise RuntimeError("caseorg_config.py missing or invalid") from e


FS_ROOT = Path(config.FS_ROOT).resolve() if getattr(config, "FS_ROOT", None) else None  # user-defined storage root
SECRET_KEY = getattr(config, "SECRET_KEY", None)
if not SECRET_KEY:
    raise RuntimeError(
        "No SECRET_KEY configured. Run /setup or set CASEORG_SECRET_KEY."
    )
ALLOWED_EXTENSIONS = set(getattr(config, "ALLOWED_EXTENSIONS", []))  # e.g. {"pdf","docx","txt","json",...}

POSTFIX_PREFILL_FILE = settings_manager.paths.config_dir / "postfix.json"  # Debian postfix auto-config

SESSION_TIMEOUT = timedelta(days=30)  # rolling window; refreshed on every authenticated request

# ---- Case law storage constants ------------------------------------------
CASE_LAW_ROOT_NAME = "Case Law"       # sub-directory name under FS_ROOT
CASE_LAW_DB_NAME = "case_law_index.db"  # SQLite index sitting at FS_ROOT level
CASE_LAW_PRIMARY_TYPES = ("Criminal", "Civil", "Commercial")
CASE_LAW_CASE_TYPES = {
    "Criminal": [
        "498A (Cruelty/Dowry)", "Murder", "Rape", "Sexual Harassment", "Hurt",
        "138 NI Act", "Fraud", "Human Trafficking", "NDPS", "PMLA", "POCSO", "Constitutional", "Others"
    ],
    "Civil": [
        "Property", "Rent Control", "Inheritance/Succession", "Contract",
        "Marital Divorce", "Marital Maintenance", "Marital Guardianship", "Constitutional", "Others"
    ],
    "Commercial": [
        "Trademark", "Copyright", "Patent", "Banking", "Constitutional", "Others"
    ],
}
# ── Court / Forum constants ──────────────────────────────────────────────────
COURT_TYPES = ("Supreme Court", "Federal Court", "Privy Council", "High Court")

# Top-level courts (not High Courts) with (full_name, scc_online_abbreviation)
TOP_COURTS = {
    "Supreme Court": ("Supreme Court of India", "SC"),
    "Federal Court": ("Federal Court of India", "FC"),
    "Privy Council": ("Judicial Committee of the Privy Council", "PC"),
}

# Each entry: (display_name, scc_online_abbrev, is_historical)
HIGH_COURTS = [
    # ── Current ──
    ("Allahabad High Court", "All", False),
    ("Andhra Pradesh High Court", "AP", False),
    ("Bombay High Court", "Bom", False),
    ("Calcutta High Court", "Cal", False),
    ("Chhattisgarh High Court", "CG", False),
    ("Delhi High Court", "Del", False),
    ("Gauhati High Court", "Gau", False),
    ("Gujarat High Court", "Guj", False),
    ("Himachal Pradesh High Court", "HP", False),
    ("Jammu and Kashmir and Ladakh High Court", "J&K", False),
    ("Jharkhand High Court", "Jhar", False),
    ("Karnataka High Court", "Kar", False),
    ("Kerala High Court", "Ker", False),
    ("Madhya Pradesh High Court", "MP", False),
    ("Madras High Court", "Mad", False),
    ("Manipur High Court", "Mani", False),
    ("Meghalaya High Court", "Meg", False),
    ("Orissa High Court", "Ori", False),
    ("Patna High Court", "Pat", False),
    ("Punjab and Haryana High Court", "P&H", False),
    ("Rajasthan High Court", "Raj", False),
    ("Sikkim High Court", "Sik", False),
    ("Telangana High Court", "Tel", False),
    ("Tripura High Court", "Tri", False),
    ("Uttarakhand High Court", "Utt", False),
    # ── Historical / Defunct ──
    ("Hyderabad High Court", "Hyd", True),
    ("Mysore High Court", "Mys", True),
    ("Travancore-Cochin High Court", "TC", True),
    ("PEPSU High Court", "PEPSU", True),
    ("Nagpur High Court", "Nag", True),
]

# Lookup: court_name → abbreviation (covers top courts + all high courts)
_COURT_ABBREV_MAP = {}
for _ct_key, (_ct_name, _ct_abbr) in TOP_COURTS.items():
    _COURT_ABBREV_MAP[_ct_name] = _ct_abbr
for _hc_name, _hc_abbr, _hc_hist in HIGH_COURTS:
    _COURT_ABBREV_MAP[_hc_name] = _hc_abbr

# ── Citation / Journal constants ─────────────────────────────────────────────
CITATION_JOURNALS = ("INSC", "SCC", "SCC Online", "SCR", "AIR")

CITATION_JOURNAL_CONFIG = {
    "INSC":       {"has_volume": False, "has_court_abbrev": False,
                   "format": "({year}) INSC {page}"},
    "SCC":        {"has_volume": True,  "has_court_abbrev": False,
                   "format": "({year}) {volume} SCC {page}"},
    "SCC Online": {"has_volume": False, "has_court_abbrev": True,
                   "format": "{year} SCC OnLine {court_abbrev} {page}"},
    "SCR":        {"has_volume": True,  "has_court_abbrev": False,
                   "format": "({year}) {volume} SCR {page}"},
    "AIR":        {"has_volume": False, "has_court_abbrev": True,
                   "format": "AIR {year} {court_abbrev} {page}"},
}


# ---- Upload spool directory ----------------------------------------------
# Temporary staging area for file uploads before they are moved to FS_ROOT.
# Overridable via CASEORG_UPLOAD_TMP_DIR; defaults to config_dir/upload_spool.
UPLOAD_SPOOL_DIR = Path(
    os.environ.get(
        "CASEORG_UPLOAD_TMP_DIR",
        str(settings_manager.paths.config_dir / "upload_spool"),
    )
).expanduser().resolve()
with suppress(Exception):
    UPLOAD_SPOOL_DIR.mkdir(parents=True, exist_ok=True)
if UPLOAD_SPOOL_DIR.exists():
    tempfile.tempdir = str(UPLOAD_SPOOL_DIR)  # redirect Python tempfile calls here


class CaseOrganizerRequest(Request):
    # Keep request-body size unlimited at Flask/Werkzeug layer.
    # If uploads fail due to size, it is typically proxy/storage bound.  A file
    # sent in the chat is the exception, refused before it is read.
    # So is anything from someone who has not signed in (_enforce_session_timeout).
    from_stranger = False

    @property
    def max_content_length(self):
        if self.from_stranger:
            return 1024 * 1024
        if self.endpoint == "assistant_calls":
            return 40 * 1024 * 1024
        if self.endpoint == "assistant_file":
            return mcp.LARGEST_FILE
        return chat_files.LARGEST + 1024 * 1024 if self.path == "/api/chat/upload" else None

    max_form_memory_size = None


# ════════════════════════════════════════════════════════════════════
# APP INITIALISATION
# ════════════════════════════════════════════════════════════════════
#
# Create the Flask app instance, wire up env-var-based tunables
# (slow-request threshold, static cache age, PDF thumbnail limits),
# and configure the session cookie.
# ════════════════════════════════════════════════════════════════════

# ---- Env-var tunables (all have sensible defaults) -------------------
SLOW_REQ_THRESHOLD_MS = float(os.environ.get("CASEORG_SLOW_MS", "250") or "250")     # log requests slower than this
STATIC_MAX_AGE = int(os.environ.get("CASEORG_STATIC_MAX_AGE", "86400") or "86400")   # Cache-Control max-age for static files
PDF_THUMB_MAX_PAGES = int(os.environ.get("CASEORG_PDF_THUMB_MAX_PAGES", "200") or "200")
PDF_THUMB_MAX_DIM_PX = int(
    os.environ.get(
        "CASEORG_PDF_THUMB_MAX_DIM",
        os.environ.get("CASEORG_PDF_THUMB_WIDTH", "520"),
    )
    or "520"
)

# ---- Flask app creation --------------------------------------------------
app = Flask(__name__)
app.request_class = CaseOrganizerRequest  # removes Werkzeug body-size limits
app.wsgi_app = LocalProxy(app.wsgi_app)
app.session_interface = SessionCookies()
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = SESSION_TIMEOUT
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = STATIC_MAX_AGE
app.config["MAX_CONTENT_LENGTH"] = None           # no server-side upload cap (proxy handles it)
app.config["SESSION_COOKIE_HTTPONLY"] = True        # prevent JS access to session cookie
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"      # CSRF baseline protection
_debug_mode = os.environ.get("FLASK_DEBUG", "0") == "1"
# Session cookie Secure flag is OPT-IN. This is a self-hosted app that is
# normally reached over plain HTTP on a LAN IP, where a Secure cookie would be
# silently dropped by the browser and login would loop back to the login page.
# Deployments that terminate TLS (reverse proxy / HTTPS) should set
# CASEORG_COOKIE_SECURE=1 to require HTTPS for the session cookie.
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("CASEORG_COOKIE_SECURE") == "1"

_SESSION_CLEANUP_INTERVAL = 3600.0   # purge expired DB sessions at most once per hour
_SESSION_CLEANUP_LAST_RUN = 0.0

log.info("Running app.py from: %s", os.path.abspath(__file__))
log.info("FS_ROOT: %s", FS_ROOT)
log.info("UPLOAD_SPOOL_DIR: %s", UPLOAD_SPOOL_DIR)


# ════════════════════════════════════════════════════════════════════
# UTILITY HELPERS
# ════════════════════════════════════════════════════════════════════
#
# Pure functions and small helpers used across multiple sections.
# No route-level side effects — safe to call from anywhere.
# ════════════════════════════════════════════════════════════════════

# ---- Request-type detection ----------------------------------------------
def _wants_json_response() -> bool:
    """True when the current request expects a JSON reply (API or upload endpoint)."""
    return (
        request.path.startswith("/api/")
        or request.path == "/manage-case/upload"
        or request.path == "/case-law/upload"
    )


# ---- Filename / text sanitisation ----------------------------------------
def _sanitize_filename_fragment(value: str) -> str:
    """Strip anything that isn't alphanumeric, dash, or underscore."""
    return re.sub(r"[^a-zA-Z0-9_-]+", "", (value or "").strip().replace(" ", "-")).lower()


def safe_text(value: Any) -> str:
    """Minimal HTML-escape for embedding user text in invoice PDF HTML."""
    text = str(value or "").strip() or "—"
    return (
        text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
    )


# ---- File-system utilities -----------------------------------------------
def ensure_root() -> None:
    """Create the storage root if configured."""
    if FS_ROOT:
        FS_ROOT.mkdir(parents=True, exist_ok=True)


def _is_static_request() -> bool:
    """True for /static/ requests — skips auth/session DB to keep asset serving fast."""
    endpoint = request.endpoint or ""
    return endpoint == "static" or (request.path or "").startswith("/static/")


# Inner extensions that must never hide behind an allowed final extension
# (e.g. "report.html.txt") — browsers or future serving changes could render
# these as markup/script.
_MASKED_EXTENSIONS = {
    "html", "htm", "xhtml", "shtml", "svg", "xml",
    "js", "mjs", "php", "phtml", "exe", "sh", "bat",
}


def allowed_file(filename: str) -> bool:
    """Check the final extension against the whitelist and reject double
    extensions that mask markup/script types (e.g. ``foo.html.txt``).

    Dots inside the stem are otherwise legitimate here — case names such as
    "State v. Sharma" routinely appear in stored filenames.
    """
    parts = filename.lower().split(".")
    if len(parts) < 2 or parts[-1] not in ALLOWED_EXTENSIONS:
        return False
    if any(part.strip() in _MASKED_EXTENSIONS for part in parts[1:-1]):
        return False
    return True


# Magic-byte signatures for MIME validation of uploaded files.
_MAGIC_SIGNATURES: dict[str, list[bytes]] = {
    "pdf":  [b"%PDF"],
    "png":  [b"\x89PNG"],
    "jpg":  [b"\xFF\xD8\xFF"],
    "jpeg": [b"\xFF\xD8\xFF"],
    "docx": [b"PK\x03\x04"],       # OOXML is a ZIP container
    "json": [],                      # plain text — skip magic check
    "txt":  [],                      # plain text — skip magic check
}


# HTML/markup markers — txt/json have no magic bytes, so reject content that
# would render as a document if ever served with a markup content type.
_HTML_CONTENT_MARKERS = (b"<!doctype", b"<html", b"<head", b"<body", b"<script", b"<svg", b"<?xml")


def validate_upload(file_storage) -> Optional[str]:
    """Check extension AND magic bytes.  Returns an error string, or None if OK."""
    filename = file_storage.filename or ""
    if not allowed_file(filename):
        return f"File type not allowed: {filename}"

    ext = filename.rsplit(".", 1)[1].lower()
    sigs = _MAGIC_SIGNATURES.get(ext)
    if not sigs:
        # Plain-text types: make sure the content isn't a disguised HTML/SVG
        # document (the double-extension/renamed-markup upload trick).
        head = file_storage.stream.read(512)
        file_storage.stream.seek(0)
        probe = head.lstrip()[:16].lower()
        if any(probe.startswith(marker) for marker in _HTML_CONTENT_MARKERS):
            return f"File content does not match its .{ext} extension."
        return None

    header = file_storage.stream.read(8)
    file_storage.stream.seek(0)
    if not any(header.startswith(sig) for sig in sigs):
        return f"File content does not match its .{ext} extension."
    return None


# ---- Password policy ------------------------------------------------------
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128  # bounded so multi-MB passwords can't DoS Argon2


def password_policy_error(password: str) -> Optional[str]:
    """Validate a candidate password. Returns an error message or None.

    Applied uniformly everywhere a password is set: /setup, /reset-password,
    /account, and the admin user-creation form. Login is unaffected, so
    accounts with older, shorter passwords keep working.
    """
    if not password or len(password) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters long."
    if len(password) > PASSWORD_MAX_LENGTH:
        return f"Password must be at most {PASSWORD_MAX_LENGTH} characters long."
    return None


def _safe_path(path: Path, root: Path) -> Path:
    """Resolve *path* and verify it lives under *root*.

    Returns the resolved path.  Raises ``ValueError`` if the resolved
    path escapes the root directory.
    """
    resolved = path.resolve()
    root_resolved = root.resolve()
    # Allow exact match (root itself) or a child of root
    if resolved != root_resolved and not str(resolved).startswith(str(root_resolved) + os.sep):
        raise ValueError("Path escapes allowed root")
    # The bin and previous versions are only reached through services/files.py.
    if FS_ROOT and root_resolved == FS_ROOT.resolve() and resolved != root_resolved \
            and resolved.relative_to(root_resolved).parts[0] in case_files.RESERVED:
        raise ValueError("Path is reserved")
    return resolved


# ---- Date / string formatting helpers ------------------------------------
def month_dir_name(dt: datetime) -> str:
    """Short month name for directory names, e.g. 'Jan', 'Feb'."""
    return dt.strftime("%b")

def ddmmyyyy(dt: datetime) -> str:
    """Date stamp used in case filenames, e.g. '19032026'."""
    return dt.strftime("%d%m%Y")

def normalize_ws(s: str) -> str:
    """Collapse all whitespace runs to a single space and strip edges."""
    return re.sub(r"\s+", " ", s or "").strip()


_ILLEGAL_FS_CHARS = re.compile(r"[\\/:*?\"<>|]")  # characters forbidden in Win/Linux filenames

# Device names Windows reserves in every directory, with or without an
# extension (CON, con.txt, COM1.pdf ... all resolve to the device).
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def validate_fs_component(name: str) -> Optional[str]:
    """Return an error message if *name* is not a safe single path component,
    else None.  The same rules apply on Linux and Windows so a case store
    created on one OS stays readable on the other:

    * no path separators or other Windows-illegal characters,
    * no trailing dot/space (Windows strips them silently, so the on-disk
      name would no longer match the requested one),
    * no reserved device base-names (CON, COM1, nul.txt, ...).
    """
    if not (name or "").strip():
        return "Name is required"
    if name in {".", ".."}:
        return "Invalid name"
    if _ILLEGAL_FS_CHARS.search(name):
        return "Name contains characters not allowed in folder names (\\ / : * ? \" < > |)"
    if name != name.rstrip(". "):
        return "Name may not end with a dot or space"
    if len(name.encode("utf-8", "ignore")) > 240:       # disks stop at 255
        return "Name is too long"
    if name.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED_NAMES:
        return f"'{name}' is a reserved name on Windows"
    return None


def sanitize_case_law_component(text: str, replacement: str = " ") -> str:
    """Remove filesystem-illegal characters from a case-law path fragment."""
    cleaned = normalize_ws(text)
    cleaned = _ILLEGAL_FS_CHARS.sub(replacement, cleaned)
    cleaned = normalize_ws(cleaned)
    cleaned = cleaned.rstrip(". ")
    if cleaned.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED_NAMES:
        cleaned += "_"
    return cleaned


def _folder_component(raw: str) -> str:
    """Flatten *raw* into a single OS-safe folder name.

    Taxonomy subcategories can contain "/" (e.g. "Section 482 CrPC / Section 528
    BNSS"); collapsing the separators keeps each one a single folder.  Shared by
    the upload route and the directory-template route so the two can never
    disagree about where a subcategory lives on disk.
    """
    return sanitize_case_law_component(
        normalize_ws((raw or "").replace("/", " - ").replace("\\", " - "))
    )


def ensure_unique_path(path: Path) -> Path:
    """Append ' (1)', ' (2)', … to *path* until it no longer collides on disk."""
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def short_excerpt(text: str, limit: int = 200, collapse_whitespace: bool = True) -> str:
    """Truncate *text* for search-result previews, adding '…' if trimmed."""
    if not text:
        return ""
    compact = normalize_ws(text) if collapse_whitespace else str(text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


# ════════════════════════════════════════════════════════════════════
# MIDDLEWARE & LIFECYCLE
# ════════════════════════════════════════════════════════════════════
#
# before_request / after_request hooks, error handlers, teardown
# callbacks, and Jinja2 context processors.  Registration order
# matters: hooks run in the order they are registered.
# ════════════════════════════════════════════════════════════════════

# ---- Request timing (slow request logger) --------------------------------
@app.before_request
def _capture_request_start() -> None:
    g._req_started_at = time.perf_counter()


@app.after_request
def _log_slow_requests(response):
    started = getattr(g, "_req_started_at", None)
    if started is None:
        return response
    duration_ms = (time.perf_counter() - started) * 1000.0
    if duration_ms >= SLOW_REQ_THRESHOLD_MS and not _is_static_request():
        app.logger.info("slow request %.1f ms %s %s", duration_ms, request.method, request.path)
    return response


# ---- Security headers & Content-Security-Policy --------------------------
# Two CSP profiles: a strict nonce-based default for the main app and a
# permissive one for /bento/* routes (the integrated BentoPDF suite injects
# inline scripts and optionally loads WASM engines from cdn.jsdelivr.net).
#
# The default profile carries no 'unsafe-inline'/'unsafe-eval': every inline
# <script> in the app templates carries a per-request nonce instead.
_CSP_DEFAULT_TEMPLATE = (
    "default-src 'self'; "
    "script-src 'self' 'nonce-{nonce}' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com "
    "https://cdnjs.cloudflare.com https://unpkg.com; "
    "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com https://unpkg.com; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    "frame-src 'self'; "
    "worker-src 'self' blob:; "
    "object-src 'self'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)

# The Bento WASM engines (PyMuPDF, Ghostscript, CoherentPDF) are opt-in via
# its WASM Settings page, which suggests cdn.jsdelivr.net URLs. Set
# CASEORG_BENTO_CDN=0 to strip the CDN origin entirely (hardened deployments
# self-hosting the WASM assets).
_BENTO_CDN_ORIGIN = (
    " https://cdn.jsdelivr.net"
    if os.environ.get("CASEORG_BENTO_CDN", "1") != "0"
    else ""
)
# Runtime fetch origins used by BentoPDF v2.8.6 tools, behind the same
# hardening toggle: CJK fallback fonts (Noto, via githack) and the RFC 3161
# timestamp authority the timestamp-pdf tool defaults to.
_BENTO_FETCH_ORIGINS = (
    " https://rawcdn.githack.com https://freetsa.org"
    if os.environ.get("CASEORG_BENTO_CDN", "1") != "0"
    else ""
)
_CSP_BENTO = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval'"
    f"{_BENTO_CDN_ORIGIN} blob:; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com "
    f"https://cdnjs.cloudflare.com https://unpkg.com{_BENTO_CDN_ORIGIN}; "
    "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com https://unpkg.com; "
    "img-src 'self' data: blob:; "
    f"connect-src 'self'{_BENTO_CDN_ORIGIN}{_BENTO_FETCH_ORIGINS} blob: data:; "
    "frame-src 'self' blob:; "
    "worker-src 'self' blob:; "
    "object-src 'self'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)


def _csp_nonce() -> str:
    """Per-request nonce for inline <script> tags under the default CSP."""
    if has_request_context():
        nonce = request.environ.get("caseorg.csp_nonce")
        if nonce is None:
            nonce = secrets.token_urlsafe(16)
            request.environ["caseorg.csp_nonce"] = nonce
        return nonce
    # App-context-only renders (no request) still get a usable nonce.
    nonce = getattr(g, "_csp_nonce", None)
    if nonce is None:
        nonce = secrets.token_urlsafe(16)
        g._csp_nonce = nonce
    return nonce


@app.context_processor
def _inject_csp_nonce():
    return {"csp_nonce": _csp_nonce()}


@app.after_request
def _set_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    # Explicitly disabled: the legacy XSS auditor is deprecated and can be
    # abused in old browsers. CSP is the actual XSS mitigation.
    response.headers["X-XSS-Protection"] = "0"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    # Only advertise HSTS over an actual HTTPS request — never force TLS on a
    # plain-HTTP LAN deployment.
    if request.is_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Permissions-Policy"] = "camera=(), geolocation=(), payment=(), usb=(), microphone=(self)"
    # Pages, answers and papers are this person's: nothing in between keeps
    # them, and the browser asks before it shows its own copy.  (send_file
    # would call them public for a day, which is meant for the app's own files.)
    kept = response.cache_control
    if not _is_static_request() and not request.path.startswith("/bento") and (kept.public or not kept):
        kept.public, kept.max_age, kept.private, kept.no_cache = None, None, True, True
    if request.path.startswith("/bento"):
        response.headers["Content-Security-Policy"] = _CSP_BENTO
    else:
        policy = _CSP_DEFAULT_TEMPLATE.format(nonce=_csp_nonce())
        if g.get("form_may_lead_to"):       # oauth_authorize, to an assistant it knows
            policy = policy.replace("form-action 'self'", f"form-action 'self' {g.form_may_lead_to}")
        response.headers["Content-Security-Policy"] = policy
    return response


# ---- Error handlers (JSON for API endpoints, HTML otherwise) -------------
_BENTO_ROOT_PAGE = re.compile(r"/[A-Za-z0-9._-]+\.html")


@app.errorhandler(404)
def _handle_not_found(exc):
    # BentoPDF's JS renders tool links at the site root (/merge-pdf.html);
    # under Case Organizer the suite lives at /bento/.  Redirect any
    # root-level .html request whose page exists in the bento tree, so
    # navigation from the tools directory (and any in-tool link) works.
    path = request.path
    if _BENTO_ROOT_PAGE.fullmatch(path):
        candidate = Path(app.static_folder) / "bento" / path.lstrip("/")
        if candidate.is_file():
            return redirect("/bento" + path, code=302)
    return exc


@app.errorhandler(RequestEntityTooLarge)
def _handle_request_entity_too_large(_: RequestEntityTooLarge):
    if request.path == "/api/chat/upload":
        return jsonify({"ok": False, "msg": chat_files.too_big()}), 413
    if _wants_json_response():
        return jsonify({"ok": False, "msg": "Uploaded file is too large for the current server limit."}), 413
    return "Uploaded file is too large for the current server limit.", 413


@app.errorhandler(BadRequest)
def _handle_bad_request(exc: BadRequest):
    if _wants_json_response():
        msg = str(getattr(exc, "description", "") or "Invalid request payload.")
        return jsonify({"ok": False, "msg": msg}), 400
    return exc


@app.errorhandler(InternalServerError)
def _handle_internal_server_error(exc: InternalServerError):
    if not _wants_json_response():
        return exc

    root_exc = getattr(exc, "original_exception", None)
    if isinstance(root_exc, OSError):
        detail = str(root_exc)
        return jsonify(
            {
                "ok": False,
                "msg": (
                    f"Server failed while processing the upload ({detail}). "
                    f"Check available disk space for upload spool path: {UPLOAD_SPOOL_DIR}"
                ),
            }
        ), 500

    return jsonify(
        {
            "ok": False,
            "msg": (
                "Server failed while processing the upload. "
                "If file is large, check reverse-proxy body limits and upload spool storage."
            ),
        }
    ), 500


# ---- Teardown: close per-request DB connections at end of each request ---
@app.teardown_appcontext
def close_case_law_db(_: Optional[BaseException]) -> None:
    conn = g.pop('case_law_db', None)
    if conn is not None:
        conn.close()


@app.teardown_appcontext
def close_application_db(exc: Optional[BaseException]) -> None:
    close_app_db(exc)


# ---- Jinja2 context processors (auto-injected into every template) -------
@app.context_processor
def inject_current_user() -> Dict[str, Any]:
    """Make current_user, unread_count, and current_year available in all templates."""
    return {
        "current_user": g.get('current_user'),
        "unread_count": g.get('unread_count', 0),
        "current_year": datetime.now().year,
    }


@app.template_filter("dmy")
def _format_dmy(value: Any, with_time: bool = True) -> str:
    """Render a stored timestamp in Indian dd/mm/yyyy form.

    SQLite hands these back as 'YYYY-MM-DD HH:MM:SS' strings, which read as
    American dates to the people using this. Anything unrecognised is passed
    through untouched rather than blanked, so a surprise format is visibly odd
    instead of silently missing.
    """
    if value is None or value == "":
        return ""
    if isinstance(value, (datetime, date)):
        dt: Optional[datetime] = (
            value if isinstance(value, datetime) else datetime(value.year, value.month, value.day)
        )
    else:
        text = str(value).strip()
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return text
        if fmt == "%Y-%m-%d":
            with_time = False
    if with_time and (dt.hour or dt.minute or dt.second):
        return dt.strftime("%d/%m/%Y %H:%M")
    return dt.strftime("%d/%m/%Y")


@app.context_processor
def inject_csrf() -> Dict[str, Any]:
    """Provide csrf_token (string) and csrf_input (ready-made hidden field) to templates."""
    token = _ensure_csrf_token()
    return {
        "csrf_token": token,
        "csrf_input": Markup(f'<input type="hidden" name="_csrf_token" value="{token}">'),
    }


@app.context_processor
def inject_static_url() -> Dict[str, Any]:
    """Provide static_url() — like url_for('static') but appends ?v=mtime for cache-busting."""
    def static_url(filename: str) -> str:
        safe_name = (filename or "").lstrip("/")
        rel_path = Path(safe_name)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            return url_for("static", filename=safe_name)
        try:
            full_path = Path(app.static_folder) / rel_path
            version = int(full_path.stat().st_mtime)
        except OSError:
            version = None

        if version is None:
            return url_for("static", filename=safe_name)
        return url_for("static", filename=safe_name, v=version)

    return {"static_url": static_url}


# ════════════════════════════════════════════════════════════════════
# AUTH DECORATORS
# ════════════════════════════════════════════════════════════════════
#
# Four decorators for protecting routes:
#   require_login      – HTML redirect to /login if not authenticated
#   require_login_api  – JSON 401 if not authenticated
#   require_admin      – HTML redirect if not admin
#   require_admin_api  – JSON 401/403 if not admin
# ════════════════════════════════════════════════════════════════════


def is_initial_setup_complete() -> bool:
    """Quick check used by login/setup routes to gate the first-run wizard."""
    return _setup_complete_live()


def require_login(handler):
    """Decorator: redirect unauthenticated users to the login page."""
    @wraps(handler)
    def wrapper(*args, **kwargs):
        if g.get('current_user') is None:
            flash("Please log in first.", "error")
            return redirect(url_for("login"))
        return handler(*args, **kwargs)

    return wrapper


def require_login_api(handler):
    """Decorator: return JSON 401 for unauthenticated API callers."""
    @wraps(handler)
    def wrapper(*args, **kwargs):
        user = g.get('current_user')
        if user is None:
            return jsonify({"ok": False, "msg": "Authentication required."}), 401
        return handler(*args, **kwargs)

    return wrapper


def require_admin(handler):
    """Decorator: require admin role or redirect to home."""
    @wraps(handler)
    def wrapper(*args, **kwargs):
        if g.get('current_user') is None:
            flash("Please log in first.", "error")
            return redirect(url_for("login"))
        if g.current_user['role'] != 'admin':
            flash("Administrator access required.", "error")
            return redirect(url_for("home"))
        return handler(*args, **kwargs)

    return wrapper


def require_admin_api(handler):
    """Decorator: require admin role or return JSON 403."""
    @wraps(handler)
    def wrapper(*args, **kwargs):
        user = g.get('current_user')
        if user is None:
            return jsonify({"ok": False, "msg": "Authentication required."}), 401
        if user['role'] != 'admin':
            return jsonify({"ok": False, "msg": "Administrator access required."}), 403
        return handler(*args, **kwargs)

    return wrapper


# ════════════════════════════════════════════════════════════════════
# SESSION & AUTH HELPERS
# ════════════════════════════════════════════════════════════════════
#
# Session management (create/destroy/validate), CSRF token handling,
# and the chain of before_request hooks that enforce authentication:
#   1. _enforce_session_timeout  — verify DB-backed session token
#   2. _validate_csrf_token      — reject mutating requests without CSRF
#   3. _load_current_user        — populate g.current_user from session
#   4. _cleanup_expired_sessions — periodic DB purge (hourly)
#   5. _require_setup            — redirect to /setup if first-run
# ════════════════════════════════════════════════════════════════════

# ---- Session lifecycle ---------------------------------------------------
def login_user_session(user) -> None:
    """Create a fresh server-side session for *user* after successful authentication."""
    session.clear()
    session.permanent = True
    token = create_session(
        user_id=user['id'],
        user_agent=request.headers.get('User-Agent', ''),
        ip_address=client_ip(),
    )
    session['session_token'] = token
    session['user_id'] = user['id']
    session['user_role'] = user['role']
    session['user_email'] = user.get('email', '')
    session['_csrf_token'] = secrets.token_urlsafe(32)


def logout_user_session() -> None:
    """Invalidate the DB session row and clear the cookie."""
    token = session.get('session_token')
    if token:
        delete_session(token)
    session.clear()


def _ensure_csrf_token() -> str:
    """Return the CSRF token for the current session, creating one if absent."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _session_expired_response():
    """Return the appropriate expired-session response for API vs HTML requests."""
    wants_json = (
        request.accept_mimetypes.best == "application/json"
        or request.accept_mimetypes["application/json"] > request.accept_mimetypes["text/html"]
        or request.path.startswith("/api/")
    )
    if wants_json:
        return jsonify({"ok": False, "msg": "Session expired. Please log in again."}), 401
    flash("Session expired. Please log in again.", "warning")
    return redirect(url_for("login"))


@app.before_request
def _enforce_session_timeout():
    if _is_static_request():
        return
    if _ACTING in request.environ:          # checked by whoever put it there
        return
    if request.endpoint in _ASSISTANT_DOORS:
        request.from_stranger = True        # until its own secret has been checked
        return
    user_id = session.get('user_id')
    if user_id is None:
        request.from_stranger = True
        return
    token = session.get('session_token')
    if not token:
        session.clear()
        return _session_expired_response()
    valid_user_id = validate_session(token)
    if valid_user_id is None or valid_user_id != user_id:
        session.clear()
        return _session_expired_response()
    session.permanent = True


# ---- Assistants (services/oauth.py, services/mcp.py) ---------------------
# Reached without signing in: each checks a secret of its own, or gives none away.
_ASSISTANT_DOORS = frozenset({
    "assistant_calls", "assistant_file", "oauth_about_server", "oauth_about_app",
    "oauth_register", "oauth_token", "oauth_revoke",
})
# Set on the request an assistant's tool makes to the app itself.  It cannot
# come over the network, where every header arrives under a name with HTTP_.
_ACTING = "caseorg.acting"
# All that such a request may reach; anything added later is out of reach.
_ASSISTANT_MAY = frozenset({
    "api_case_search", "search", "create_case", "api_case_template", "manage_case_upload", "api_note", "api_update_note",
    "api_case", "api_case_save", "api_case_remove", "api_after_hearing", "api_hearing_order", "api_next_hearings",
    "api_calendar_month", "api_calendar_event", "api_calendar_case_timeline", "api_calendar_assignable_users",
    "api_calendar_create_event", "api_calendar_update_event", "api_calendar_delete_event",
    "api_calendar_mark_filed", "api_calendar_mark_complete",
    "api_files_list", "api_files_search", "api_files_details", "api_files_text", "api_files_check", "api_files_upload",
    "api_files_new_folder", "api_files_rename", "api_files_transfer", "api_files_delete", "api_files_bin",
    "api_files_restore", "api_files_undo", "api_files_combine",
    "case_law_search", "case_law_upload", "api_report", "api_report_save",
})


# ---- CSRF protection (before_request) ------------------------------------
_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})  # read-only verbs skip CSRF check


@app.before_request
def _validate_csrf_token():
    if request.method in _CSRF_SAFE_METHODS:
        return
    if _is_static_request():
        return
    # Neither has a cookie that another page could ride on.
    if _ACTING in request.environ or request.endpoint in _ASSISTANT_DOORS:
        return

    token = (
        request.form.get("_csrf_token")
        or request.headers.get("X-CSRF-Token")
    )
    if not token and request.is_json:
        json_data = request.get_json(silent=True)
        if isinstance(json_data, dict):
            token = json_data.get("_csrf_token")

    expected = session.get("_csrf_token")
    if not expected or not token or not secrets.compare_digest(token, expected):
        accept = request.accept_mimetypes
        wants_json = (
            accept.best == "application/json"
            or accept["application/json"] > accept["text/html"]
            or request.path.startswith("/api/")
        )
        if wants_json:
            return jsonify({"ok": False, "msg": "CSRF validation failed. Please refresh and try again."}), 403
        flash("Your session token expired or was invalid. Please try again.", "error")
        # request.url is client-controlled (Host header) — redirect to a
        # fixed internal endpoint to avoid an open redirect.
        return redirect(url_for("home"))


# ---- Load authenticated user into Flask g --------------------------------
@app.before_request
def _load_current_user() -> None:
    if _is_static_request():
        return
    g.current_user = None
    g.unread_count = 0
    if request.endpoint in _ASSISTANT_DOORS:
        return
    acting = request.environ.get(_ACTING)
    if acting is not None:
        user = get_user_by_id(acting)
        if user and user["is_active"] and request.endpoint in _ASSISTANT_MAY:
            g.current_user = user
        return
    user_id = session.get('user_id')
    if user_id is None:
        return
    user = get_user_by_id(user_id)
    if user and user['is_active']:
        g.current_user = user
        if user['role'] == 'admin':
            _remember_address()
        g.unread_count = chat.unread(get_app_db(), user['id'])
    else:
        session.clear()


# ---- Periodic housekeeping (expired session purge, once per hour) --------
@app.before_request
def _cleanup_expired_sessions() -> None:
    if _is_static_request():
        return
    global _SESSION_CLEANUP_LAST_RUN
    now = time.monotonic()
    if (now - _SESSION_CLEANUP_LAST_RUN) < _SESSION_CLEANUP_INTERVAL:
        return
    _SESSION_CLEANUP_LAST_RUN = now
    with suppress(Exception):
        cleanup_expired_sessions()


# ---- First-run guard: redirect everything to /setup until admin exists ---
@app.before_request
def _require_setup():
    if _is_static_request():
        return
    allowed_endpoints = {  # routes accessible before setup is complete
        "setup",
        "login",
        "static",
        "ping",
        "service_worker",
        "__routes",
        "forgot_password",
        "reset_password",
    }

    endpoint = request.endpoint or ""

    setup_complete = _setup_complete_cached()
    if not setup_complete:
        # Reconcile stale/failed cache values before forcing setup redirects.
        setup_complete = _update_setup_cache(_setup_complete_live())

    if not setup_complete:
        if endpoint not in allowed_endpoints:
            return redirect(url_for("setup"))
        return

    if g.get('current_user') is None and endpoint not in allowed_endpoints and endpoint not in _ASSISTANT_DOORS \
            and endpoint != "oauth_authorize":      # which asks for the sign-in itself
        wants_json = request.path.startswith("/api/") or request.path in {
            "/manage-case/upload",
            "/case-law/upload",
        }
        if wants_json:
            return jsonify({"ok": False, "msg": "Authentication required."}), 401
        flash("Please log in first.", "error")
        return redirect(url_for("login"))


# ---- Intern guard: interns may reach only a small allowlist of features --
# Interns get the home page, My Account, Chat and the PDF (bento)
# tools — nothing else.  This is a default-deny allowlist (rather than a
# decorator on every restricted route) so any route added later is
# automatically off-limits to interns unless it is explicitly listed here.
_INTERN_ALLOWED_ENDPOINTS = {
    "home",
    "account",
    # Interns can chat; services/chat.py keeps links and groups from them.
    "chat_page",
    "old_mail",
    "api_chat_updates",
    "api_chat_unread",
    "api_chat_people",
    "api_chat_search",
    "api_chat_messages",
    "api_chat_send",
    "api_chat_message",
    "api_chat_read",
    "api_chat_group",
    "api_chat_upload",
    "api_chat_file",
    "api_chat_picture",
    "api_chat_open_once",
    "bento_tools",
    "api_session_keepalive",
    "logout",
    "login",
    "setup",
    "forgot_password",
    "reset_password",
    "static",
    "ping",
    # Calendar is view-only for interns: the page + read APIs are allowed,
    # every write endpoint stays blocked by this default-deny guard.
    "calendar_page",
    "api_calendar_month",
    "api_calendar_day",
    "api_calendar_case_timeline",
}


@app.before_request
def _restrict_interns():
    if _is_static_request():
        return
    user = g.get("current_user")
    if user is None or user["role"] != "intern":
        return

    endpoint = request.endpoint or ""
    if endpoint in _INTERN_ALLOWED_ENDPOINTS:
        return

    wants_json = request.path.startswith("/api/") or request.path in {
        "/manage-case/upload",
        "/case-law/upload",
        "/search",
        "/case-law/search",
        "/create-case",
    }
    if wants_json:
        return jsonify({"ok": False, "msg": "Access denied for this account type."}), 403
    flash("You don't have access to that section.", "error")
    return redirect(url_for("home"))


# ════════════════════════════════════════════════════════════════════
# APP SETUP & BOOTSTRAP
# ════════════════════════════════════════════════════════════════════
#
# First-run setup wizard (/setup), case-law DB schema creation &
# migrations, setup-complete caching, and the one-time bootstrap
# hook that runs on the very first request.
# ════════════════════════════════════════════════════════════════════

# ---- Case-law DB paths ---------------------------------------------------
def _case_law_root() -> Path:
    """Return (and create) FS_ROOT/Case Law/ directory."""
    if not FS_ROOT:
        raise RuntimeError("Storage root is not configured yet")
    root = FS_ROOT / CASE_LAW_ROOT_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def _case_law_db_file() -> Path:
    """Path to the SQLite index file (FS_ROOT/case_law_index.db)."""
    ensure_root()
    root = FS_ROOT
    if not root:
        raise RuntimeError("Storage root is not configured yet")
    return root / CASE_LAW_DB_NAME


# ---- Setup-complete cache (avoids a DB hit on every request) -------------
_SETUP_CACHE = {"done": None, "checked_at": 0.0}
_SETUP_CACHE_TTL = 300.0  # re-check the DB every 5 minutes until setup is done


def _setup_complete_live() -> bool:
    """Authoritative check: FS_ROOT configured and at least one user exists.

    A database that cannot be read is an error, never "not set up yet": that
    would offer the setup page, and with it an administrator's account, to
    whoever asks at that moment.
    """
    return bool(config.FS_ROOT) and count_users() > 0


def _update_setup_cache(done: bool) -> bool:
    _SETUP_CACHE["done"] = bool(done)
    _SETUP_CACHE["checked_at"] = time.perf_counter()
    return bool(done)


def _setup_complete_cached() -> bool:
    now = time.perf_counter()
    if _SETUP_CACHE["done"] is True:
        return True
    if (now - _SETUP_CACHE["checked_at"]) < _SETUP_CACHE_TTL:
        return bool(_SETUP_CACHE["done"])
    return _update_setup_cache(_setup_complete_live())


# ---- Case-law SQLite schema & migrations ---------------------------------
def _ensure_case_law_schema(conn: sqlite3.Connection) -> None:
    """Create tables/FTS if missing, run column migrations, backfill citations."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_law (
            id INTEGER PRIMARY KEY,
            petitioner TEXT NOT NULL,
            respondent TEXT NOT NULL,
            citation TEXT NOT NULL,
            decision_year INTEGER NOT NULL,
            decision_month TEXT,
            primary_type TEXT NOT NULL,
            subtype TEXT NOT NULL,
            folder_rel TEXT NOT NULL,
            file_name TEXT NOT NULL,
            note_path_rel TEXT NOT NULL,
            note_text TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(petitioner, respondent, citation, primary_type, subtype, decision_year)
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS case_law_fts USING fts5(
            content,
            petitioner,
            respondent,
            citation,
            note,
            case_id UNINDEXED
        )
        """
    )

    # ── v2 migration: court/forum + structured citations ─────────────────
    for col, coldef in [
        ("court_type", "TEXT DEFAULT NULL"),
        ("court_name", "TEXT DEFAULT NULL"),
        ("court_abbrev", "TEXT DEFAULT NULL"),
        ("citation_display", "TEXT DEFAULT ''"),
    ]:
        try:
            conn.execute(f"ALTER TABLE case_law ADD COLUMN {col} {coldef}")
        except sqlite3.OperationalError:
            pass  # column already exists

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_law_citations (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES case_law(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL DEFAULT 0,
            journal TEXT NOT NULL,
            cite_year INTEGER NOT NULL,
            volume TEXT DEFAULT NULL,
            court_abbrev TEXT DEFAULT NULL,
            page_number TEXT NOT NULL,
            display_text TEXT NOT NULL,
            UNIQUE(case_id, journal, cite_year, page_number)
        )
        """
    )

    # Backfill citation_display from legacy citation column
    conn.execute("""
        UPDATE case_law SET citation_display = citation
        WHERE (citation_display IS NULL OR citation_display = '') AND citation != ''
    """)

    # One-time migration: try to parse legacy citations into structured rows
    _migrate_legacy_citations(conn)

    conn.commit()


# ---- Legacy citation parsing (one-time migration from free-text field) ---
_CITE_RE_INSC       = re.compile(r"\((\d{4})\)\s+INSC\s+(\d+)")
_CITE_RE_SCC        = re.compile(r"\((\d{4})\)\s+(\d+)\s+SCC\s+(\d+)")
_CITE_RE_SCC_ONLINE = re.compile(r"(\d{4})\s+SCC\s+OnLine\s+(\S+)\s+(\d+)")
_CITE_RE_SCR        = re.compile(r"\((\d{4})\)\s+(\d+)\s+SCR\s+(\d+)")
_CITE_RE_AIR        = re.compile(r"AIR\s+(\d{4})\s+(\S+)\s+(\d+)")


def _migrate_legacy_citations(conn: sqlite3.Connection) -> None:
    """Attempt to parse existing free-text citations into case_law_citations rows."""
    rows = conn.execute("""
        SELECT cl.id, cl.citation FROM case_law cl
        WHERE cl.citation != ''
          AND NOT EXISTS (
              SELECT 1 FROM case_law_citations clc WHERE clc.case_id = cl.id
          )
    """).fetchall()

    for row in rows:
        case_id, raw = row["id"], row["citation"]
        parsed = _parse_citation_text(raw)
        if parsed:
            journal, year, volume, court_ab, page = parsed
            display = format_citation(journal, year, volume, court_ab, page)
            try:
                conn.execute("""
                    INSERT INTO case_law_citations
                        (case_id, ordinal, journal, cite_year, volume, court_abbrev, page_number, display_text)
                    VALUES (?, 0, ?, ?, ?, ?, ?, ?)
                """, (case_id, journal, year, volume, court_ab, page, display))
                conn.execute(
                    "UPDATE case_law SET citation_display = ? WHERE id = ?",
                    (display, case_id),
                )
            except sqlite3.IntegrityError:
                pass  # already migrated


def _case_law_schema_ready(conn: sqlite3.Connection) -> bool:
    """Return True if all expected tables and columns already exist."""
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    if not {'case_law', 'case_law_fts', 'case_law_citations'}.issubset(tables):
        return False
    cols = {r[1] for r in conn.execute('PRAGMA table_info(case_law)').fetchall()}
    return {'court_type', 'court_name', 'court_abbrev', 'citation_display'}.issubset(cols)


def _init_case_law_db() -> None:
    """Run schema setup once in the main thread before workers start."""
    try:
        path = _case_law_db_file()
    except RuntimeError:
        return
    conn = sqlite3.connect(str(path), timeout=30)
    try:
        conn.execute('PRAGMA busy_timeout=30000')
        if _case_law_schema_ready(conn):
            return
        _ensure_case_law_schema(conn)
    except sqlite3.OperationalError as e:
        if 'locked' in str(e):
            log.warning("Case-law DB locked during schema init — skipping (schema likely already present)")
        else:
            raise
    finally:
        conn.close()


def get_case_law_db() -> sqlite3.Connection:
    """Return (or create) a per-request connection to the case-law SQLite DB."""
    if 'case_law_db' not in g:
        path = _case_law_db_file()
        conn = sqlite3.connect(str(path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=30000')
        conn.execute('PRAGMA foreign_keys = ON')
        g.case_law_db = conn
    return g.case_law_db


def _migrate_plaintext_smtp_password() -> None:
    """One-time migration: move any plaintext SMTP password to the encrypted store."""
    import logging
    plain_pw = settings_manager.get("smtp_password")
    if plain_pw and isinstance(plain_pw, str):
        try:
            settings_manager.set_secret("smtp_password", plain_pw)
            settings_manager.delete("smtp_password")
            logging.getLogger("caseorg.security").info(
                "Migrated plaintext SMTP password to encrypted store."
            )
        except RuntimeError:
            logging.getLogger("caseorg.security").warning(
                "Plaintext SMTP password exists but encryption key is unavailable. "
                "Set CASEORG_SECRET_KEY to complete migration."
            )


# ---- First-request bootstrap (run once on startup) -----------------------
def _bootstrap_app_state() -> None:
    """Initialise the app DB (run migrations) and migrate legacy SMTP passwords.

    The connection stays bound to the app context — the teardown hook closes
    it.  Closing it here would kill a connection the rest of the request (or,
    under pytest, the test's shared app context) is still using.
    """
    get_app_db()
    _migrate_plaintext_smtp_password()


_bootstrap_app_state_ran = False  # guard flag for the compat shim below

# Flask < 2.3 has before_first_request; Flask 3+ removed it — use a one-shot hook instead
if hasattr(app, 'before_first_request'):
    app.before_first_request(_bootstrap_app_state)
else:
    @app.before_request
    def _bootstrap_app_state_once():
        global _bootstrap_app_state_ran
        if _bootstrap_app_state_ran:
            return
        _bootstrap_app_state()
        _bootstrap_app_state_ran = True


def _default_fs_root_hint() -> str:
    """Platform-appropriate Storage Folder prefill for the setup wizard.

    Windows users get a sensible default instead of an empty field; on the
    service install (launcher --headless) the default must be writable by the
    service account, so it lives under ProgramData.  Linux keeps the empty
    field (deployments choose deliberate paths like /mnt/data).
    """
    if os.name == "nt":
        if os.environ.get("CASEORG_HEADLESS") == "1":
            program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
            return os.path.join(program_data, "CaseOrganizer", "Case Files")
        return os.path.join(os.path.expanduser("~"), "Documents", "Case Organizer Files")
    return ""


# ---- /setup — first-run wizard (FS_ROOT, SMTP config, admin account) -----
@app.route("/setup", methods=["GET", "POST"])
def setup():
    global FS_ROOT

    if is_initial_setup_complete():
        _update_setup_cache(True)
        return redirect(url_for("login"))

    prefill = load_installed_postfix_defaults()

    try:
        stored_password = settings_manager.get_secret("smtp_password", "")
    except RuntimeError:
        stored_password = ""

    existing_tls = settings_manager.get("smtp_use_tls", None)

    form_state = {
        "fs_root": config.FS_ROOT or _default_fs_root_hint(),
        "smtp_host": settings_manager.get("smtp_host", ""),
        "smtp_port": settings_manager.get("smtp_port", ""),
        "smtp_username": settings_manager.get("smtp_username", ""),
        "smtp_use_tls": bool(existing_tls if existing_tls is not None else prefill.get("smtp_use_tls", True)),
        "smtp_from_email": settings_manager.get("smtp_from_email", ""),
        "admin_email": "",
        "smtp_password": stored_password,
    }

    smtp_locked = bool(prefill)

    def _coalesce(value, fallback):
        return value if value not in ("", None) else fallback

    form_state["smtp_host"] = _coalesce(form_state["smtp_host"], prefill.get("smtp_host", ""))
    form_state["smtp_username"] = _coalesce(form_state["smtp_username"], prefill.get("smtp_username", ""))
    form_state["smtp_from_email"] = _coalesce(form_state["smtp_from_email"], prefill.get("smtp_from_email", ""))
    form_state["smtp_password"] = _coalesce(form_state["smtp_password"], prefill.get("smtp_password", ""))

    prefill_port = prefill.get("smtp_port")
    current_port = form_state["smtp_port"]
    if isinstance(current_port, int):
        current_port_str = str(current_port)
    elif current_port in (None, ""):
        current_port_str = ""
    else:
        current_port_str = str(current_port)
    if (not current_port_str) and prefill_port not in (None, ""):
        current_port_str = str(prefill_port)
    form_state["smtp_port"] = current_port_str

    if existing_tls is None and prefill.get("smtp_use_tls") is not None:
        form_state["smtp_use_tls"] = bool(prefill["smtp_use_tls"])


    if request.method == "POST":
        form_state.update({
            "fs_root": (request.form.get("fs_root") or "").strip(),
            "smtp_host": (request.form.get("smtp_host") or "").strip(),
            "smtp_port": request.form.get("smtp_port") or "",
            "smtp_username": (request.form.get("smtp_username") or "").strip(),
            "smtp_use_tls": request.form.get("smtp_use_tls") in {"1", "true", "on"},
            "smtp_from_email": (request.form.get("smtp_from_email") or "").strip(),
            "admin_email": (request.form.get("admin_email") or "").strip(),
        })
        form_state["smtp_port"] = str(form_state["smtp_port"] or "").strip()
        smtp_password = request.form.get("smtp_password") or ""
        admin_password = request.form.get("admin_password") or ""
        admin_password2 = request.form.get("admin_password2") or ""

        if not smtp_password:
            smtp_password = form_state.get("smtp_password", "")
        form_state["smtp_password"] = smtp_password
        form_state["smtp_use_tls"] = bool(form_state["smtp_use_tls"])

        errors = []

        if not form_state["fs_root"]:
            errors.append("Please provide a storage path for FS Root.")

        if not form_state["smtp_host"]:
            errors.append("SMTP host is required.")

        try:
            smtp_port_int = int(form_state["smtp_port"]) if form_state["smtp_port"] else 0
            if smtp_port_int <= 0:
                raise ValueError
        except ValueError:
            errors.append("Enter a valid SMTP port.")
            smtp_port_int = 0

        if not form_state["smtp_from_email"]:
            errors.append("Default from-address is required for outgoing email.")

        if not form_state["admin_email"]:
            errors.append("Administrator email is required.")

        password_error = password_policy_error(admin_password)
        if password_error:
            errors.append(f"Administrator password: {password_error}")
        elif admin_password != admin_password2:
            errors.append("Administrator password confirmation does not match.")

        fs_root_path: Optional[Path] = None
        if not errors:
            try:
                fs_root_path = Path(form_state["fs_root"]).expanduser().resolve()
                fs_root_path.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                log.error("Setup: failed to prepare storage directory: %s", exc, exc_info=True)
                errors.append("Failed to prepare the storage directory. Check the path and its permissions.")

        admin_id = None
        if not errors:
            try:
                if count_users():           # someone was quicker
                    return redirect(url_for("login"))
                config.save_fs_root(str(fs_root_path))
                FS_ROOT = fs_root_path

                settings_manager.set("smtp_host", form_state["smtp_host"])
                settings_manager.set("smtp_port", smtp_port_int)
                settings_manager.set("smtp_username", form_state["smtp_username"])
                settings_manager.set("smtp_use_tls", bool(form_state["smtp_use_tls"]))
                settings_manager.set("smtp_from_email", form_state["smtp_from_email"])

                if smtp_password:
                    try:
                        settings_manager.set_secret("smtp_password", smtp_password)
                    except RuntimeError:
                        flash(
                            "Unable to encrypt SMTP password. Ensure CASEORG_SECRET_KEY is set "
                            "or the master key file is accessible.",
                            "error",
                        )

                clear_email_cache()

                secret_key = settings_manager.get("flask_secret_key")
                if not secret_key:
                    secret_key = secrets.token_urlsafe(32)
                    settings_manager.set("flask_secret_key", secret_key)
                config.SECRET_KEY = secret_key
                app.secret_key = secret_key

                admin_id = create_user(form_state["admin_email"], admin_password, role="admin")
            except UserExistsError:
                errors.append("An account with that email already exists.")
            except Exception as exc:
                log.error("Setup: failed to finalise: %s", exc, exc_info=True)
                errors.append("Failed to finalise setup. Check the server log for details.")

        if errors:
            for err in errors:
                flash(err, "error")
        else:
            if admin_id is not None:
                user_row = get_user_by_id(admin_id)
                if user_row:
                    login_user_session(user_row)
            if smtp_password and not smtp_locked:
                port_value = form_state.get("smtp_port") or smtp_port_int or ""
                write_postfix_prefill_files(
                    form_state["smtp_host"],
                    port_value,
                    form_state.get("smtp_username", ""),
                    smtp_password,
                    bool(form_state.get("smtp_use_tls", True)),
                    form_state.get("smtp_from_email", ""),
                )
            _update_setup_cache(True)
            flash("Initial setup complete. You are signed in as the administrator.", "success")
            return redirect(url_for("home"))

    template = """
      <!doctype html>
      <title>Case Organizer – Setup</title>
      <link rel="stylesheet" href="{{ url_for('static', filename='css/style.css') }}">
      <div class="login-body">
        <div class="login-card">
          <h2>Initial Setup</h2>
          {% include '_flash.html' %}
          <form method="post" class="login-form">
            {{ csrf_input }}
            <label for="fs_root">Storage Folder</label>
            <input id="fs_root" name="fs_root" type="text" value="{{ state.fs_root }}" placeholder="/mnt/data/case-files" required>

            <h3>Outbound Email (SMTP)</h3>
            {% if smtp_locked %}
            <p class="setup-hint">
              These SMTP settings were captured during installation. To change them later, run
              <code>sudo dpkg-reconfigure case-organizer</code> after updating Postfix.
            </p>
            {% endif %}
            <label for="smtp_host">SMTP Host</label>
            <input id="smtp_host" name="smtp_host" type="text" value="{{ state.smtp_host }}" required{{ ' readonly' if smtp_locked else '' }}>

            <label for="smtp_port">SMTP Port</label>
            <input id="smtp_port" name="smtp_port" type="number" value="{{ state.smtp_port }}" required{{ ' readonly' if smtp_locked else '' }}>

            <label for="smtp_username">SMTP Username</label>
            <input id="smtp_username" name="smtp_username" type="text" value="{{ state.smtp_username }}"{{ ' readonly' if smtp_locked else '' }}>

            <label for="smtp_password">SMTP Password</label>
            <input id="smtp_password" name="smtp_password" type="password" autocomplete="new-password"{{ ' readonly' if smtp_locked else '' }}>

            {% if smtp_locked %}
            <label class="checkbox-inline locked-checkbox">
              <input type="checkbox" value="1" {% if state.smtp_use_tls %}checked{% endif %} disabled>
              Use TLS/STARTTLS
            </label>
            <input type="hidden" name="smtp_use_tls" value="{{ '1' if state.smtp_use_tls else '' }}">
            {% else %}
            <label class="checkbox-inline">
              <input type="checkbox" name="smtp_use_tls" value="1" {% if state.smtp_use_tls %}checked{% endif %}>
              Use TLS/STARTTLS
            </label>
            {% endif %}

            <label for="smtp_from_email">From Email</label>
            <input id="smtp_from_email" name="smtp_from_email" type="email" value="{{ state.smtp_from_email }}" required{{ ' readonly' if smtp_locked else '' }}>

            <h3>Administrator Account</h3>
            <label for="admin_email">Admin Email</label>
            <input id="admin_email" name="admin_email" type="email" value="{{ state.admin_email }}" required>

            <label for="admin_password">Password</label>
            <input id="admin_password" name="admin_password" type="password" autocomplete="new-password" required>

            <label for="admin_password2">Confirm Password</label>
            <input id="admin_password2" name="admin_password2" type="password" autocomplete="new-password" required>

            <button class="btn-primary" type="submit">Complete Setup</button>
          </form>
          <p class="login-foot">Settings stored in {{ settings_path }}</p>
        </div>
      </div>
    """

    return render_template_string(
        template,
        state=form_state,
        settings_path=str(settings_manager.paths.settings_file),
    )


# ════════════════════════════════════════════════════════════════════
# AUTHENTICATION ROUTES
# ════════════════════════════════════════════════════════════════════
#
# /login, /logout, /forgot-password, /reset-password/<token>, /account
# All templates have a render_template_string fallback in case the
# template file is missing (e.g. first deploy before static files).
# ════════════════════════════════════════════════════════════════════

def _guessed_at(conn, email: str) -> bool:
    """Too many tries at one account, from however many addresses.  Where its
    owner is signed in or was lately does not count, so that a stranger cannot
    lock them out."""
    user = get_user_by_email(email)
    if user and conn.execute("SELECT 1 FROM user_sessions WHERE user_id = ? AND ip_address = ?", (user["id"], client_ip())).fetchone():
        return False
    return is_rate_limited(conn, "login-account", window_seconds=3600, max_attempts=20, key=email[:200])


def _site_link(endpoint: str, **values: Any) -> str:
    """A full link for an email.  The address a request came to is written by
    whoever sent it, so only one an administrator has used is trusted."""
    known = settings_manager.get("site_addresses") or []
    here = request.host_url.rstrip("/")
    base = here if here in known or not known else known[-1]
    return base + url_for(endpoint, **values)


def _remember_address() -> None:
    known = settings_manager.get("site_addresses") or []
    here = request.host_url.rstrip("/")
    if here not in known:
        settings_manager.set("site_addresses", [*known, here][-8:])


# ---- POST /login — email + password authentication ----------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if is_initial_setup_complete() and g.get('current_user') is not None:
        flash("You are already signed in.", "info")
        return redirect(url_for("home"))

    email_value = ""
    if request.method == "POST":
        raw_email = request.form.get("email") or request.form.get("username") or ""
        email_value = normalize_ws(raw_email).lower()
        password = request.form.get("password") or ""

        conn = get_app_db()
        if is_rate_limited(conn, "login", window_seconds=300, max_attempts=5) or _guessed_at(conn, email_value):
            flash("Too many login attempts. Please wait a few minutes and try again.", "error")
        else:
            user = authenticate_user(email_value, password)
            if user:
                going_on, asked_at = session.get("after_login") or (None, 0)    # only oauth_authorize writes it
                record_success(conn, "login")
                record_success(conn, "login-account", key=email_value)
                login_user_session(user)
                mark_user_login(user["id"])
                if going_on and time.time() - asked_at < 900:       # an assistant sent them here to be allowed
                    return redirect(going_on)
                flash(f"Welcome back, {user['email']}", "success")
                return redirect(url_for("home"))
            flash("Invalid email or password.", "error")

    try:
        return render_template("login.html", email=email_value, username=email_value)
    except Exception:
        return render_template_string("""
            <!doctype html><title>Login</title>
            <h1>Case Organizer</h1>
            <form method="post">
              {{ csrf_input }}
              <input name="email" type="email" placeholder="Email" value="{{ email }}" required>
              <input name="password" type="password" placeholder="Password" required>
              <button>Sign In</button>
            </form>
            <p><a href="{{ url_for('forgot_password') }}">Forgot your password?</a></p>
        """, email=email_value)


# ---- POST /logout — destroy session and redirect to login ----------------
# POST-only (with CSRF token) so third-party pages cannot force-logout users
# via <img src="/logout">.
@app.post("/logout")
def logout():
    logout_user_session()
    flash("Logged out.", "info")
    response = redirect(url_for("login"))
    response.headers["Clear-Site-Data"] = '"cache"'       # nothing to go Back to on a shared computer
    return response


# ---- POST /forgot-password — send reset link via email -------------------
@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if not is_initial_setup_complete():
        return redirect(url_for("setup"))

    if request.method == "POST":
        conn = get_app_db()
        if is_rate_limited(conn, "forgot_password", window_seconds=600, max_attempts=3):
            flash("Too many reset requests. Please wait before trying again.", "error")
            return redirect(url_for("forgot_password"))

        # The answer, and how long it takes, must not tell who has an account.
        try:
            email_ready()
        except EmailConfigError:
            flash("Email is not configured. Contact an administrator to reset your password.", "error")
            return redirect(url_for("forgot_password"))
        email = normalize_ws(request.form.get("email") or "").lower()
        user = get_user_by_email(email)
        if user and user["is_active"]:
            token = create_password_reset_token(user["id"])
            reset_link = _site_link("reset_password", token=token)
            body = (
                "Hello,\n\n"
                "A password reset was requested for your Case Organizer account.\n"
                f"Use the following link to set a new password: {reset_link}\n\n"
                "If you did not request this change, you can ignore this email."
            )
            try:                        # a failure is written to the log
                send_email_async(user["email"], "Case Organizer password reset", body)
            except Exception as exc:
                log.error("Password reset email could not be queued: %s", exc, exc_info=True)

        flash("If that email is registered, reset instructions have been sent.", "info")
        return redirect(url_for("login"))

    try:
        return render_template("forgot_password.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Forgot Password</title>
            <h1>Reset your password</h1>
            <form method="post">
              {{ csrf_input }}
              <input name="email" type="email" placeholder="Email" required>
              <button>Send reset link</button>
            </form>
            <p><a href="{{ url_for('login') }}">Back to login</a></p>
        """)


# ---- POST /reset-password/<token> — consume token, set new password ------
@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token: str):
    if not token:
        flash("Reset token is required.", "error")
        return redirect(url_for("forgot_password"))

    reset_row = get_password_reset(token)
    if not reset_row:
        flash("This reset link is invalid or has expired.", "error")
        return redirect(url_for("forgot_password"))

    user = get_user_by_id(reset_row["user_id"])
    if not user or not user["is_active"]:
        flash("The account associated with this link is no longer available.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        conn = get_app_db()
        if is_rate_limited(conn, "reset_password", window_seconds=300, max_attempts=5):
            flash("Too many attempts. Please wait before trying again.", "error")
        else:
            password = request.form.get("password") or ""
            password2 = request.form.get("password2") or ""
            password_error = password_policy_error(password)
            if password_error:
                flash(password_error, "error")
            elif password != password2:
                flash("Passwords do not match.", "error")
            else:
                set_user_password(user["id"], password)
                invalidate_user_sessions(user["id"])
                consume_password_reset(reset_row["id"])
                mark_user_login(user["id"])
                login_user_session(user)
                flash("Password updated. You are now signed in.", "success")
                return redirect(url_for("home"))

    try:
        return render_template("reset_password.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Reset Password</title>
            <h1>Choose a new password</h1>
            <form method="post">
              {{ csrf_input }}
              <input name="password" type="password" placeholder="New password" required>
              <input name="password2" type="password" placeholder="Confirm password" required>
              <button>Update password</button>
            </form>
            <p><a href="{{ url_for('login') }}">Back to login</a></p>
        """)


# ---- POST /account — change display name, email or password --------------
@app.route("/account", methods=["GET", "POST"])
@require_login
def account():
    user = g.current_user

    if request.method == "POST":
        form_name = request.form.get("form_name") or ""

        if form_name in {"update_email", "update_password"} and is_rate_limited(
                get_app_db(), "account-password", window_seconds=300, max_attempts=10, key=str(user['id'])):
            flash("Too many attempts. Please wait a few minutes and try again.", "error")

        elif form_name == "update_display_name":
            try:
                name = set_display_name(user['id'], request.form.get("display_name") or "")
            except ValueError as exc:
                flash(str(exc), "error")
            else:
                g.current_user = get_user_by_id(user['id'])
                flash(f"You are now {name}." if name else "Your email address is shown again.", "success")

        elif form_name == "update_email":
            new_email = normalize_ws(request.form.get("new_email") or "").lower()
            current_password = request.form.get("current_password") or ""
            if not new_email:
                flash("Email cannot be empty.", "error")
            elif authenticate_user(user['email'], current_password) is None:
                flash("Current password is incorrect.", "error")
            else:
                try:
                    update_user_email(user['id'], new_email)
                    refreshed = get_user_by_id(user['id'])
                    if refreshed:
                        invalidate_user_sessions(user['id'])
                        login_user_session(refreshed)
                        g.current_user = refreshed
                    flash("Email updated.", "success")
                except EmailInUseError:
                    flash("That email is already registered.", "error")
                except Exception as exc:
                    log.error("Failed to update email for user %s: %s", user['id'], exc, exc_info=True)
                    flash("Failed to update email. Please try again.", "error")

        elif form_name == "update_password":
            current_password = request.form.get("current_password") or ""
            new_password = request.form.get("new_password") or ""
            confirm_password = request.form.get("confirm_password") or ""
            password_error = password_policy_error(new_password)
            if authenticate_user(user['email'], current_password) is None:
                flash("Current password is incorrect.", "error")
            elif password_error:
                flash(f"New password: {password_error}", "error")
            elif new_password != confirm_password:
                flash("Confirmation password does not match.", "error")
            else:
                set_user_password(user['id'], new_password)
                current_token = session.get('session_token')
                invalidate_user_sessions(user['id'], except_token=current_token)
                mark_user_login(user['id'])
                flash("Password updated successfully.", "success")
        elif form_name == "disconnect":
            conn = get_app_db()
            if oauth.end(conn, request.form.get("connection", 0, type=int), user["id"]):
                conn.commit()
                flash("Disconnected.", "success")
        else:
            flash("Unknown action submitted.", "error")

    try:
        return render_template("account.html", connections=oauth.connections(get_app_db(), user["id"]),
                               address=_own_address(), when=lambda t: datetime.fromtimestamp(t).strftime("%d %b %Y, %H:%M"))
    except Exception:
        return render_template_string("""
            <!doctype html><title>My Account</title>
            <h1>My Account</h1>
            <p>Email: {{ current_user.email }}</p>
        """)


# ════════════════════════════════════════════════════════════════════
# ASSISTANTS (ChatGPT, Claude)
# ════════════════════════════════════════════════════════════════════
#
# An assistant finds out how to sign in (.well-known), introduces itself,
# sends the person here to press Allow, and then calls /mcp.  Its tools do
# their work through this app's own routes, as that person.
# ════════════════════════════════════════════════════════════════════


def _own_address() -> str:
    """The address an assistant can use, or "" when this one will not do.  The
    Host header is written by whoever asks, so it has to be one an
    administrator has used."""
    here, known = request.host_url.rstrip("/"), settings_manager.get("site_addresses") or []
    own = request.host.rsplit(":", 1)[0] in {"localhost", "127.0.0.1"}
    return here if own or (request.is_secure and (here in known or not known)) else ""


def _oauth_reply(data: Dict[str, Any], status: int = 200):
    response = jsonify(data)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def _oauth_refusal(exc: oauth.OAuthError, status: int = 400):
    return _oauth_reply({"error": exc.code, "error_description": str(exc)}, status)


_NOT_HERE = oauth.OAuthError("invalid_request", "Use the secure (https) address of Case Organizer.")


@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
def oauth_about_app():
    base = _own_address()
    if not base:
        return _oauth_refusal(_NOT_HERE, 404)
    return _oauth_reply({"resource": base + "/mcp", "authorization_servers": [base], "scopes_supported": list(oauth.SCOPES),
                         "bearer_methods_supported": ["header"], "resource_name": "Case Organizer"})


@app.get("/.well-known/oauth-authorization-server")
def oauth_about_server():
    base = _own_address()
    if not base:
        return _oauth_refusal(_NOT_HERE, 404)
    return _oauth_reply({
        "issuer": base, "authorization_endpoint": base + "/oauth/authorize", "token_endpoint": base + "/oauth/token",
        "registration_endpoint": base + "/oauth/register", "revocation_endpoint": base + "/oauth/revoke",
        "response_types_supported": ["code"], "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"], "revocation_endpoint_auth_methods_supported": ["none"],
        # offline_access: a sign-in lasts without the person there.  It always does; ChatGPT looks for the word.
        "scopes_supported": [*oauth.SCOPES, "offline_access"], "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True})


@app.post("/oauth/register")
def oauth_register():
    conn = get_app_db()
    if is_rate_limited(conn, "oauth-register", window_seconds=3600, max_attempts=30):
        return _oauth_refusal(oauth.OAuthError("temporarily_unavailable", "Try again in an hour."), 429)
    try:
        made = oauth.register(conn, request.get_json(silent=True))
    except oauth.OAuthError as exc:
        return _oauth_refusal(exc)
    conn.commit()
    return _oauth_reply(made, 201)


@app.route("/oauth/authorize", methods=["GET", "POST"])
def oauth_authorize():
    """Where the person says yes."""
    asked, conn = request.args, get_app_db()
    client, back = asked.get("client_id", ""), asked.get("redirect_uri", "")
    base = _own_address()
    try:
        if not base:
            raise _NOT_HERE
        name = oauth.known(conn, client, back)
    except oauth.OAuthError as exc:         # never sent on to an address that is not known
        return render_template("connect.html", problem=str(exc)), 400

    def answer(**more: str):
        more = {k: v for k, v in {**more, "state": asked.get("state"), "iss": base}.items() if v}
        return redirect(f"{back}{'&' if '?' in back else '?'}{urlencode(more)}", code=303)

    if asked.get("response_type") != "code" or asked.get("code_challenge_method") != "S256" \
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", asked.get("code_challenge", "")):
        return answer(error="invalid_request")
    if asked.get("resource", base).rstrip("/") not in (base, base + "/mcp"):
        return answer(error="invalid_target")
    user = g.current_user
    if user is None:
        if request.method == "POST":
            return redirect(url_for("login"))
        session["after_login"] = [request.full_path, time.time()]
        flash(f"Sign in to connect {name}." if name != oauth.OWN else "Sign in to connect the program.", "info")
        return redirect(url_for("login"))
    if user["role"] == "intern":
        return render_template("connect.html", problem="Your account cannot connect an assistant."), 403
    if request.method == "POST":
        if request.form.get("answer") != "allow":
            for old in oauth.there_already(conn, user["id"], client):       # No means no, also to what it kept
                oauth.end(conn, old["id"], user["id"])
            conn.commit()
            return answer(error="access_denied")
        code = oauth.allow(conn, user["id"], client, back, asked["code_challenge"], write=request.form.get("may") == "write")
        conn.commit()
        log.info("Assistants: %s allowed for %s", name, user["email"])
        return answer(code=code)
    # The answer to the form leads to the assistant, which the page has to permit.
    at = urlsplit(back)
    g.form_may_lead_to = f"{at.scheme}://{at.netloc}"
    before = next(iter(oauth.there_already(conn, user["id"], client)), None)
    return render_template("connect.html", name=name, own=oauth.OWN, before=before, when=lambda t: datetime.fromtimestamp(t).strftime("%d %b %Y, %H:%M"), only_read=set(asked.get("scope", "").split()) - {"offline_access"} == {"read"})


@app.post("/oauth/token")
def oauth_token():
    conn, given, base = get_app_db(), request.form, _own_address()
    try:
        if not base:
            raise _NOT_HERE
        if given.get("resource", base).rstrip("/") not in (base, base + "/mcp"):
            raise oauth.OAuthError("invalid_target", "That is not this Case Organizer.")
        if given.get("grant_type") == "authorization_code":
            made = oauth.exchange(conn, given.get("code", ""), given.get("client_id", ""), given.get("redirect_uri", ""), given.get("code_verifier", ""))
        elif given.get("grant_type") == "refresh_token":
            made = oauth.refresh(conn, given.get("refresh_token", ""), given.get("client_id", ""))
        else:
            raise oauth.OAuthError("unsupported_grant_type", "Use authorization_code or refresh_token.")
    except oauth.OAuthError as exc:
        return _oauth_refusal(exc)
    conn.commit()
    return _oauth_reply(made)


@app.post("/oauth/revoke")
def oauth_revoke():
    conn = get_app_db()
    oauth.revoke(conn, request.form.get("token", ""))
    conn.commit()
    return _oauth_reply({})


def _acting_app(grant: Dict[str, Any]) -> mcp.App:
    """This app as services/mcp.py uses it: as the person of *grant*."""
    base = request.host_url
    signer = URLSafeTimedSerializer(app.secret_key, salt="assistant-file")

    def ask(method, path, *, query=None, body=None, form=None, file=None):
        given = {k: str(v) for k, v in (query or form or {}).items() if v not in (None, "")}
        made = EnvironBuilder(
            path=path, base_url=base, method=method, query_string=given if query else None, json=body,
            data={**(given if form else {}), file[0]: (file[1], file[2])} if file else given if form else None,
            headers={"Accept": "application/json"}, environ_base={"REMOTE_ADDR": request.remote_addr or "", _ACTING: grant["user_id"]})
        try:
            with app.app_context():         # a user and a database connection of its own
                reply = run_wsgi_app(app.wsgi_app, made.get_environ(), buffered=True)
        finally:
            made.close()
        try:
            found = json.loads(b"".join(reply[0]))
        except ValueError:
            found = None
        status = int(reply[1].split()[0])
        if status < 400 and isinstance(found, dict) and found.get("ok", True):
            return found
        why = isinstance(found, dict) and (found.get("msg") or found.get("error"))
        if not why:
            log.error("Assistants: %s %s answered %s", method, path, reply[1])
            raise mcp.ToolError("Case Organizer could not do that.")
        # What the page would show with the refusal: the twins of a file, a taken name.
        more = {k: v for k, v in found.items() if k not in {"ok", "msg", "error"} and v}
        raise mcp.ToolError(str(why) + (" " + json.dumps(more, ensure_ascii=False)[:2000] if more else ""))

    def link(what, rel):
        return base + "handoff/" + signer.dumps([grant["id"], what, rel])

    return mcp.App(ask, link)


@app.route("/mcp", methods=["GET", "POST", "DELETE"])
def assistant_calls():
    conn = get_app_db()
    kind, _, secret = request.headers.get("Authorization", "").partition(" ")
    grant = oauth.check(conn, secret.strip()) if kind.lower() == "bearer" else None
    conn.commit()                           # nothing is held while the tools use the database
    if grant is None:
        base = _own_address()
        body = request.get_json(silent=True) if request.method == "POST" and base and "Authorization" not in request.headers else None
        if isinstance(body, dict) and body.get("method") in mcp.BEFORE_SIGN_IN:
            # As OpenAI asks: a chat that cannot see the tools never offers the
            # sign-in.  Their names are told, and using any of them asks for it.
            status, found = mcp.answer(body, request.headers, None, write=True, base=base, note=None)
            return _oauth_reply(found, status) if found is not None else ("", status)
        reply = _oauth_reply({"error": "invalid_token" if secret else "unauthorized"}, 401)
        reply.headers["WWW-Authenticate"] = "Bearer " + ('error="invalid_token", ' if secret else "") + (
            f'resource_metadata="{base}/.well-known/oauth-protected-resource", ' if base else "") + 'scope="read write"'
        return reply
    if request.method != "POST":
        return _oauth_reply({"error": "Use POST."}, 405)
    request.from_stranger = False

    def note(what: str) -> None:
        oauth.note(conn, grant, what)
        conn.commit()
        log.info("Assistants: %s for user %s: %s", grant["name"], grant["user_id"], what)

    status, found = mcp.answer(request.get_json(silent=True), request.headers, _acting_app(grant),
                               write="write" in grant["scope"].split(), base=_own_address() or "", note=note)
    return _oauth_reply(found, status) if found is not None else ("", status)


@app.route("/handoff/<token>", methods=["GET", "PUT"])
def assistant_file(token: str):
    """One file, by a link that an assistant was given for some minutes."""
    wants = "get" if request.method in {"GET", "HEAD"} else "put"
    try:
        number, what, rel = URLSafeTimedSerializer(app.secret_key, salt="assistant-file").loads(
            token, max_age=600 if wants == "get" else 900)
    except (BadSignature, ValueError, TypeError):
        number, what, rel = 0, "", ""
    grant = oauth.live(get_app_db(), number) if what == wants else None
    if grant is None or not FS_ROOT:
        return jsonify({"ok": False, "msg": "This link is no longer good. Ask for a new one."}), 404
    if wants == "get":
        try:
            path, _ = case_files.resolve(FS_ROOT, rel, firm=True)
        except FilesError as exc:
            return jsonify({"ok": False, "msg": str(exc)}), exc.status
        if not path.is_file():
            return jsonify({"ok": False, "msg": "That file is no longer there."}), 404
        return send_file(path, as_attachment=True, download_name=path.name, max_age=0)
    if "write" not in grant["scope"].split():
        return jsonify({"ok": False, "msg": "This connection may only read."}), 403
    request.from_stranger = False
    folder, _, name = rel.rpartition("/")
    if (request.content_length or 0) > mcp.LARGEST_FILE:
        raise RequestEntityTooLarge()
    try:
        done = _acting_app(grant).ask("POST", "/api/files/upload", file=("file", request.stream, name), form={"rel": folder, "name": name})
    except mcp.ToolError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 409
    conn = get_app_db()
    oauth.note(conn, grant, f"Add a file to a folder: {done['rel']}")
    conn.commit()
    return jsonify({"ok": True, "file": done["rel"]})


@app.get("/account/plugin.zip")
@require_login
def account_plugin():
    """The one file to add to ChatGPT: how the office's work is done, and this
    server with its sign-in, which ChatGPT then has to go through."""
    base = _own_address()
    if g.current_user["role"] == "intern" or not base:
        flash("Open Case Organizer at its https address to download the plugin.", "error")
        return redirect(url_for("account"))
    # OpenAI's Codex layout: in its other one, with mcp.json, ChatGPT's desktop app
    # drops a server that says how to sign in, and calls the plugin connected.
    server = {"mcpServers": {"case-organizer": {
        "type": "streamable-http", "url": base + "/mcp", "extensions": {"com.openai": {"auth": {
            "type": "oauth", "authorizationUrl": base + "/oauth/authorize", "tokenUrl": base + "/oauth/token",
            "registrationUrl": base + "/oauth/register", "client": {"mode": "dcr"}, "resource": base + "/mcp",
            "authorizationServerBase": base, "baseScopes": list(oauth.SCOPES)}}}}}}
    data = BytesIO()
    folder = Path(app.root_path, app.template_folder, "plugin")
    files = {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}
    files["assets/icon.png"] = Path(app.static_folder, "img", "icon.png").read_bytes()
    files[".mcp.json"] = json.dumps(server, indent=2).encode()
    about = json.loads(files.pop("plugin.json"))
    about["interface"]["websiteURL"] = base
    # ChatGPT refuses a second plugin of the same name, even one it no longer shows.
    about["name"] += "-" + hashlib.sha256(repr((about, files)).encode()).hexdigest()[:6]
    files[".codex-plugin/plugin.json"] = json.dumps(about, indent=2).encode()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    data.seek(0)
    return send_file(data, mimetype="application/zip", as_attachment=True, download_name="case-organizer-plugin.zip", max_age=0)


# ════════════════════════════════════════════════════════════════════
# DASHBOARD
# ════════════════════════════════════════════════════════════════════
#
# The main landing page after login — search, create/manage case,
# upload case law.  All interactivity lives in main.js.
# ════════════════════════════════════════════════════════════════════


@app.route("/")
@require_login
def home():
    try:
        return render_template("index.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Home</title>
            <h1>Home (fallback)</h1>
            {% if current_user %}
              <p>Logged in as: {{ current_user.email }}</p>
            {% else %}
              <p>You are not signed in.</p>
            {% endif %}
            <p><a href="{{ url_for('logout') }}">Logout</a></p>
        """)


# ════════════════════════════════════════════════════════════════════
# CASE MANAGEMENT
# ════════════════════════════════════════════════════════════════════
#
# Helpers and routes for creating / uploading / searching / deleting
# ordinary case files.  Directory layout:
#   FS_ROOT / <year> / <month> / <Petitioner v. Respondent> / files…
#
# Routes: /create-case, /manage-case/upload, /static-serve, /search,
#         /api/delete-file, /api/years, /api/months, /api/cases,
#         /api/cases/search, /api/dir-tree
# ════════════════════════════════════════════════════════════════════

# ---- Path & naming helpers -----------------------------------------------
def case_dir(year: int, month_str: str, case_name: str) -> Path:
    """Build the case folder path: FS_ROOT/<year>/<month>/<case_name>."""
    return FS_ROOT / f"{year}" / month_str / case_name

def domain_code(domain: str) -> str:
    """Map 'Criminal'→'CRL', 'Civil'→'CIVIL', 'Commercial'→'COMM' for filenames."""
    d = (domain or "").strip().lower()
    if d == "criminal": return "CRL"
    if d == "civil":    return "CIVIL"
    if d == "commercial": return "COMM"
    return d.upper() if d else ""

def type_code(main_type: str) -> str:
    """Map full case type to abbreviated code, e.g. 'Writ Petition'→'WP'."""
    m = (main_type or "").strip().lower()
    # Extend this mapping as needed
    if m == "transfer petition":      return "TP"
    if m == "criminal revision":      return "CRL.REV."
    if m == "writ petition":          return "WP"
    if m == "bail application":       return "BAIL"
    if m == "orders" or m == "order": return "ORD"
    if m == "criminal miscellaneous": return "CRL.MISC."
    return (main_type or "").upper()

def build_filename(dt: datetime, main_type: str, domain: str, case_name: str, ext: str) -> str:
    """Compose standard case filename: (DDMMYYYY) TYPE DOMAIN Petitioner v. Respondent.ext"""
    # (DDMMYYYY) TYPE DOMAIN Petitioner v. Respondent.ext
    prefix = f"({ddmmyyyy(dt)}) {type_code(main_type)} {domain_code(domain)} {case_name}"
    return f"{prefix}.{ext}"

def build_case_name_from_parties(petitioner: str, respondent: str) -> str:
    """'Smith' + 'Jones' → 'Smith v. Jones' (used as directory name)."""
    pn = normalize_ws(petitioner)
    rn = normalize_ws(respondent)
    return f"{pn} v. {rn}" if pn and rn else ""


# ---- Text extraction for full-text search indexing -----------------------
def _guard_pdfminer() -> None:
    """Older pdfminer opens the character map a PDF names from any folder, as
    Python objects: a prepared file there would run as this app
    (CVE-2025-64512).  Only its own maps are let through."""
    from pdfminer.cmapdb import CMapDB

    if getattr(CMapDB, "_caseorg_guarded", False):
        return
    load = CMapDB._load_data.__func__

    def only_its_own(cls, name):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(name)):
            raise CMapDB.CMapNotFound(name)
        return load(cls, name)

    CMapDB._load_data = classmethod(only_its_own)
    CMapDB._caseorg_guarded = True


def extract_text_for_index(file_path: Path) -> str:
    """Extract plain text from PDF, DOCX, or TXT for the search index."""
    suffix = file_path.suffix.lower()
    try:
        if suffix == ".pdf":
            from pdfminer.high_level import extract_text  # type: ignore

            _guard_pdfminer()
            return extract_text(str(file_path))
        if suffix == ".txt":
            return file_path.read_text(encoding="utf-8", errors="ignore")
        if suffix == ".docx":
            from docx import Document  # type: ignore

            doc = Document(str(file_path))
            return "\n".join(p.text for p in doc.paragraphs)
    except Exception as exc:
        log.warning("case-law: Failed to extract text from %s: %s", file_path, exc)
    return ""


def make_note_json(payload: Dict[str, Any]) -> str:
    """
    Produce a human-readable JSON-like text with blank lines between sections.
    Valid JSON with extra blank lines (allowed) for easy reading in editors.
    """
    from collections import OrderedDict
    from json import dumps

    od = OrderedDict()
    # Parties
    od["Petitioner Name"] = payload.get("Petitioner Name", "")
    od["Petitioner Address"] = payload.get("Petitioner Address", "")
    od["Petitioner Contact"] = payload.get("Petitioner Contact", "")
    od["__BLANK1__"] = ""
    od["Respondent Name"] = payload.get("Respondent Name", "")
    od["Respondent Address"] = payload.get("Respondent Address", "")
    od["Respondent Contact"] = payload.get("Respondent Contact", "")
    od["__BLANK2__"] = ""
    od["Our Party"] = payload.get("Our Party", "")
    od["__BLANK3__"] = ""
    # Classification
    od["Case Category"] = payload.get("Case Category", "")
    od["__BLANK4__"] = ""
    # Courts
    od["Court of Origin"] = {
        "State":   payload.get("Origin State", ""),
        "District":payload.get("Origin District", ""),
        "Court/Forum": payload.get("Origin Court/Forum", ""),
    }
    od["__BLANK5__"] = ""
    od["Current Status"] = payload.get("Current Status", "Same as Original")
    od["Current Court/Forum"] = {
        "State":   payload.get("Current State", ""),
        "District":payload.get("Current District", ""),
        "Court/Forum": payload.get("Current Court/Forum", ""),
    }
    od["__BLANK6__"] = ""
    od["Additional Notes"] = payload.get("Additional Notes", "")

    s = dumps(od, indent=2, ensure_ascii=False)
    # Replace spacer keys with blank lines
    s = re.sub(r'\n\s+"__BLANK[0-9]+__":\s*"",\n', "\n\n", s)
    return s


# ---- Browse APIs for Manage Case ---------------------------------------
@app.get("/api/years")
@require_login_api
def api_years():
    years = []
    if FS_ROOT.exists():
        for p in FS_ROOT.iterdir():
            if p.is_dir() and re.fullmatch(r"\d{4}", p.name):
                years.append(p.name)
    years.sort()  # ascending "2024", "2025"
    return jsonify({"years": years})

@app.get("/api/months")
@require_login_api
def api_months():
    year = (request.args.get("year") or "").strip()
    months = []
    try:
        base = _safe_path(FS_ROOT / year, FS_ROOT)
    except ValueError:
        return jsonify({"months": []}), 400
    if year and base.exists() and base.is_dir():
        for m in base.iterdir():
            if m.is_dir():
                months.append(m.name)
    # order by calendar month if using Jan..Dec names
    order = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]
    months.sort(key=lambda x: order.index(x) if x in order else x)
    return jsonify({"months": months})

@app.get("/api/cases")
@require_login_api
def api_cases():
    year  = (request.args.get("year") or "").strip()
    month = (request.args.get("month") or "").strip()
    cases = []
    try:
        base = _safe_path(FS_ROOT / year / month, FS_ROOT)
    except ValueError:
        return jsonify({"cases": []}), 400
    if base.exists() and base.is_dir():
        for d in base.iterdir():
            if d.is_dir():
                cases.append(d.name)
    cases.sort(key=lambda s: s.lower())  # alphabetical by case name
    return jsonify({"cases": cases})


def _find_cases(text: str, folders: Iterable[Path], *, in_files: bool = False) -> List[Dict[str, str]]:
    """The cases among *folders* that hold every word of *text*, in any order.

    Looked for in the case's name, then in what is noted about it (numbers,
    court, judges, parties, applications), then in the names of its files.  The
    closest come first; "found" says what matched when it was not the name.
    """
    conn = get_app_db()
    whole = text.casefold()
    words = whole.split()
    by_number = court.find(conn, text) if words else {}
    noted = court.words(conn) if words else {}
    hits = []
    for folder in folders:
        parts = folder.parts[-3:]
        name, boxes = folder.name.casefold(), noted.get(parts, [])
        more = " ".join(boxes).casefold()
        found = by_number.get(parts, "")
        if found:
            rank = 0
        elif whole in name:
            rank = 1
        elif all(w in name for w in words):
            rank = 2
        elif all(w in name or w in more for w in words):
            left = [w for w in words if w not in name]
            rank, found = 3, short_excerpt(max(boxes, key=lambda b: sum(w in b.casefold() for w in left)), 60)
        elif in_files and len(whole) >= 3:
            left = [w for w in words if w not in name and w not in more]
            file = next((f.name for f in case_files.tree(folder) if all(w in f.name.casefold() for w in left)), None)
            if file is None:
                continue
            rank, found = 4, file
        else:
            continue
        hits.append((rank, folder, found))
    hits.sort(key=lambda h: h[0])           # keeps the order of *folders* within each rank
    return [{"case": folder.name, "year": folder.parts[-3], "month": folder.parts[-2],
             "rel": "/".join(folder.parts[-3:]), "path": str(folder), "found": found}
            for _, folder, found in hits]


@app.get("/api/cases/search")
@require_login_api
def api_case_search():
    query = normalize_ws(request.args.get("q", ""))
    if not query or not FS_ROOT.exists():
        return jsonify({"ok": True, "cases": []})
    return jsonify({"ok": True, "cases": _find_cases(query, case_files.cases(FS_ROOT))[:100]})


@app.post("/create-case")
@require_login
def create_case():
    form = request.form

    # Parties (authoritative for Case Name)
    pn = normalize_ws(form.get("Petitioner Name"))
    rn = normalize_ws(form.get("Respondent Name"))
    case_name = normalize_ws(form.get("Case Name"))  # UI may send it; we recompute to be safe
    auto_case_name = build_case_name_from_parties(pn, rn)
    if not auto_case_name:
        return jsonify({"ok": False, "msg": "Petitioner Name and Respondent Name are required to form Case Name."}), 400
    if not case_name:
        case_name = auto_case_name

    err = validate_fs_component(case_name)
    if err:
        return jsonify({"ok": False, "msg": f"Case Name: {err}"}), 400

    # Date (YYYY-MM-DD) or today
    date_str = normalize_ws(form.get("Date"))
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d") if date_str else datetime.now()
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid Date. Use YYYY-MM-DD."}), 400

    year = int(dt.strftime("%Y"))
    month = month_dir_name(dt)
    cdir = case_dir(year, month, case_name)
    try:
        cdir = _safe_path(cdir, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    # An existing case keeps its note; creating it again used to blank it.
    if cdir.exists() and any(cdir.iterdir()):
        return jsonify({"ok": False, "msg": "That case already exists for this month."}), 409
    cdir.mkdir(parents=True, exist_ok=True)

    # Note.json payload (Title Case keys with spaces)
    fields = [
        "Petitioner Name", "Petitioner Address", "Petitioner Contact",
        "Respondent Name", "Respondent Address", "Respondent Contact",
        "Our Party", "Case Category",
        "Origin State", "Origin District", "Origin Court/Forum",
        "Current Status",
        "Current State", "Current District", "Current Court/Forum",
        "Additional Notes",
    ]
    payload = {k: form.get(k, "") for k in fields}
    # Ensure consistency with Case Name used
    payload["Petitioner Name"] = pn
    payload["Respondent Name"] = rn

    note_text = make_note_json(payload)
    (cdir / "Note.json").write_text(note_text, encoding="utf-8")
    with case_files.Op(get_app_db(), FS_ROOT, g.current_user, "New case") as op:
        op.adopt(cdir)
        op.log(op.rel(cdir), "created")

    # year/month/case let the form file follow-up uploads (a brief attached
    # at creation) into the case it just made, without parsing the path.
    return jsonify({"ok": True, "path": str(cdir),
                    "year": str(year), "month": month, "case": case_name, "op": op.id})


# ---- Manage Case (Upload, Copy & Rename) --------------------------------

# ════════════════════════════════════════════════════════════════════
# CHUNKED UPLOADS
#
# Cloudflare rejects request bodies over 100 MB, so anything larger cannot be
# posted in one piece through the tunnel.  The client slices the file and sends
# the parts here; each part is appended to a spool file.  The assembled file is
# then handed back to the ordinary upload handlers as a FileStorage, so it goes
# through exactly the same extension whitelist, magic-byte check and naming
# rules as a direct upload — chunking is a transport detail, not a bypass.
# ════════════════════════════════════════════════════════════════════

CHUNK_DIR = UPLOAD_SPOOL_DIR / "chunks"
_CHUNK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# Well under Cloudflare's 100 MB body ceiling, leaving room for the form fields.
MAX_CHUNK_BYTES = int(os.environ.get("CASEORG_MAX_CHUNK_BYTES", str(16 * 1024 * 1024)))
MAX_ASSEMBLED_BYTES = int(os.environ.get("CASEORG_MAX_UPLOAD_BYTES", str(5 * 1024 * 1024 * 1024)))


def _chunk_path(upload_id: str) -> Path:
    """Spool path for an upload id, refusing anything that is not a plain token."""
    if not _CHUNK_ID_RE.match(upload_id or ""):
        raise ValueError("Invalid upload id")
    CHUNK_DIR.mkdir(parents=True, exist_ok=True)
    return _safe_path(CHUNK_DIR / f"{g.current_user['id']}-{upload_id}.part", CHUNK_DIR)


def _sweep_chunks() -> None:
    """Uploads given up more than a day ago."""
    for left in CHUNK_DIR.glob("*.part"):
        with suppress(OSError):
            if left.stat().st_mtime < time.time() - 86400:
                left.unlink()


@app.post("/api/upload/chunk")
@require_login_api
def api_upload_chunk():
    """Append one slice of a large file to its spool file."""
    upload_id = (request.form.get("upload_id") or "").strip()
    try:
        dest = _chunk_path(upload_id)
    except (ValueError, OSError):
        return jsonify({"ok": False, "msg": "Invalid upload id"}), 400

    part = request.files.get("chunk")
    if part is None:
        return jsonify({"ok": False, "msg": "No chunk supplied"}), 400

    try:
        index = int(request.form.get("index", "0"))
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid chunk index"}), 400

    # index 0 starts a fresh spool file so a retried upload cannot append to a
    # half-written one from a previous attempt.
    mode = "wb" if index == 0 else "ab"
    if index == 0:
        _sweep_chunks()
    written = 0
    try:
        with open(dest, mode) as fh:
            while True:
                block = part.stream.read(1024 * 1024)
                if not block:
                    break
                written += len(block)
                if written > MAX_CHUNK_BYTES:
                    raise ValueError("Chunk too large")
                if dest.stat().st_size + written > MAX_ASSEMBLED_BYTES:
                    raise ValueError("Upload exceeds the maximum size")
                fh.write(block)
    except ValueError as exc:
        with suppress(OSError):
            dest.unlink()
        return jsonify({"ok": False, "msg": str(exc)}), 413
    except OSError as exc:
        log.error("Chunk write failed: %s", exc)
        return jsonify({"ok": False, "msg": "Could not store the chunk."}), 500

    return jsonify({"ok": True, "received": dest.stat().st_size})


def _assembled_uploads(form) -> list:
    """Turn completed chunk spools named in the form into FileStorage objects.

    The form carries `chunked` as a JSON array of {id, filename}.  Returns an
    empty list when there are none, so callers can always concatenate.
    """
    raw = (form.get("chunked") or "").strip()
    if not raw:
        return []
    try:
        entries = json.loads(raw)
    except ValueError:
        return []

    out = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            path = _chunk_path(str(entry.get("id", "")))
        except (ValueError, OSError):
            continue
        if not path.is_file():
            continue
        name = secure_filename(str(entry.get("filename") or path.name))
        if not name:
            continue
        # Kept open for the caller; the handler saves from it, then it is removed.
        out.append(FileStorage(stream=open(path, "rb"), filename=name))
    return out


def _discard_assembled(form) -> None:
    """Remove spool files once their contents have been saved."""
    raw = (form.get("chunked") or "").strip()
    if not raw:
        return
    try:
        entries = json.loads(raw)
    except ValueError:
        return
    for entry in entries if isinstance(entries, list) else []:
        with suppress(ValueError, OSError):
            _chunk_path(str(entry.get("id", ""))).unlink()


@app.post("/manage-case/upload")
@require_login_api
def manage_case_upload():
    form = request.form

    # Locate existing case folder by Year + Month + Case Name
    year_sel  = (form.get("Year") or "").strip()
    month_sel = (form.get("Month") or "").strip()
    case_name = normalize_ws(form.get("Case Name"))
    if not (year_sel and month_sel and case_name):
        return jsonify({"ok": False, "msg": "Year, Month, and Case Name are required."}), 400

    # Classification that influences filename
    domain      = normalize_ws(form.get("Domain"))        # Criminal / Civil / Commercial / Case Law
    subcategory = normalize_ws(form.get("Subcategory"))   # optional subfolder
    if subcategory:
        subcategory = _folder_component(subcategory)
    main_type   = normalize_ws(form.get("Main Type"))     # OPTIONAL now

    if not domain:
        return jsonify({"ok": False, "msg": "Case Category (Domain) is required."}), 400

    # Date used for filename (only in the 'typed' scheme)
    date_str = normalize_ws(form.get("Date"))
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d") if date_str else datetime.now()
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid Date. Use YYYY-MM-DD."}), 400

    # Accept MULTIPLE files
    files = request.files.getlist("file") + _assembled_uploads(request.form)

    # A spool is as large as the upload itself, so leaving one behind costs real
    # disk — enough of them and the spool volume fills and every later upload
    # fails on write.  This handler has three success returns and a dozen error
    # ones, and relying on each to remember the cleanup already failed once, so
    # register it against the request instead: it runs however this ends,
    # including on an unhandled exception.
    if request.form.get("chunked"):
        @after_this_request
        def _drop_spools(response):
            _discard_assembled(request.form)
            return response

    if not files:
        return jsonify({"ok": False, "msg": "No files provided."}), 400

    try:
        cdir = _safe_path(FS_ROOT / year_sel / month_sel / case_name, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    if not cdir.exists():
        return jsonify({"ok": False, "msg": "Case directory does not exist. Create the case first."}), 400

    files = [f for f in files if f and f.filename]
    kind = domain.lower()

    # ---------- Brief: one PDF per case, Brief.pdf beside Note.json ----------
    # A fixed name, like Note.json's, so the case's brief is always findable.
    # The one it replaces is kept as a previous version.
    if kind == "brief":
        if len(files) != 1:
            return jsonify({"ok": False, "msg": "Choose one PDF for the brief."}), 400
        if not files[0].filename.lower().endswith(".pdf"):
            return jsonify({"ok": False, "msg": "The brief must be a PDF."}), 400
        dest = cdir / CASE_BRIEF_NAME
        try:
            done = case_files.receive(get_app_db(), FS_ROOT, g.current_user, files[0].save, dest, choice="version")
        except FilesError as exc:
            return jsonify({"ok": False, "msg": str(exc)}), 400
        except OSError as exc:
            log.error("Failed to save case brief: %s", exc, exc_info=True)
            return jsonify({"ok": False, "msg": "Failed to save the brief."}), 500
        return jsonify({"ok": True, "saved_as": [str(dest)], "replaced": done["replaced"], "op": done["op"]})

    # ---------- Where the files go, and what they are called ----------
    # Case Law, Legal Notices and Invoices have one folder each.  Criminal,
    # Civil and Commercial go to
    #   Case / <Subcategory> / [<Misc proceeding>] / [<Standard sub-folder>]
    # each part a single OS-safe folder, made on demand.
    own_folder = {"case law": "Case Laws", "legal notices": "Legal Notices", "invoices": "Invoices"}.get(kind)
    if own_folder:
        where = [own_folder]
    else:
        subfolder = _folder_component(form.get("Subfolder"))      # optional standard sub-folder
        if subfolder and subfolder not in STANDARD_SUBDIRS:
            return jsonify({"ok": False, "msg": "Invalid sub-folder."}), 400
        where = [p for p in (subcategory, _folder_component(form.get("Proceeding")), subfolder) if p]
    try:
        target_dir = _safe_path(cdir.joinpath(*where), FS_ROOT)
        if case_files.place(target_dir.relative_to(FS_ROOT.resolve()).parts) == "final":
            # A dropped folder keeps its shape inside one of the final folders.
            inner = [case_files.clean_name(p) for p in (form.get("Folder") or "").split("/") if p.strip()]
            target_dir = _safe_path(target_dir.joinpath(*filter(None, inner)), FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid subcategory/proceeding."}), 400

    # The file's own name stays, with the case's name after it.  A file that was
    # downloaded from the case has that already and does not get it twice.
    def has_case_name(stem: str) -> bool:
        own = re.sub(r"\s*\(\d+\)$|_\d+$", "", stem)
        return case_files.loose(own).endswith(f" - {case_files.loose(case_name)}")

    def filed_name(filename: str) -> str:
        stem, ext = Path(filename.replace("\\", "/")).stem.strip() or "file", case_files.extension(filename)
        if own_folder:              # the title as typed, or the file's own name
            return f"{main_type or stem}.{ext}"
        if main_type and subcategory.lower() != "primary documents":
            return build_filename(dt, main_type, domain, case_name, ext)
        return f"{stem}.{ext}" if has_case_name(stem) else f"{stem} - {case_name}.{ext}"

    def stored_name(name: str) -> str:
        if not name.isascii():      # secure_filename would drop every Hindi letter
            return case_files.clean_name(name).replace(" ", "_")
        return secure_filename(name) or "upload.bin"

    # What to do about a taken name, and about a file that is there already.
    choice, same = _files_choice(form.get("choice")), form.get("same")
    saved_paths: List[str] = []
    ready: List[Tuple[Path, str]] = []
    skipped: List[Dict[str, str]] = []
    try:
        for f in files:             # written aside and checked before anything is locked
            try:
                ready.append((case_files.intake(FS_ROOT, f.save, f.filename), filed_name(f.filename)))
            except FilesError as exc:
                skipped.append({"name": f.filename, "why": str(exc)})
        if not ready:
            return jsonify({"ok": False, "msg": skipped[0]["why"] if skipped else "No files provided.",
                            "skipped": skipped}), 400
        placed: List[Tuple[Path, Path, str]] = []
        twins, taken, used = [], [], set()
        for tmp, name in ready:
            twin = case_files.twin(target_dir, tmp)
            if twin and same == "skip":
                continue
            target = case_files.namesake(target_dir, name) or target_dir / stored_name(name)
            if twin and same != "both":
                twins.append(twin.name)
            elif not twin and choice == "ask" and target.exists():
                taken.append({"name": target.name, "dir": target.is_dir()})
            # Two files of one upload that get the same name are both kept.
            placed.append((tmp, target, "both" if target in used else same if twin else choice))
            used.add(target)
        if twins or taken:
            raise FilesError("Already in this folder: " + ", ".join(twins or [t["name"] for t in taken]), 409,
                             **({"twins": twins} if twins else {"conflicts": taken}))
        with case_files.Op(get_app_db(), FS_ROOT, g.current_user, "Upload",
                           extend=form.get("op", type=int)) as op:
            for tmp, target, how in placed:
                rel = case_files.put(op, tmp, target, how)["rel"]
                if rel:
                    saved_paths.append(str(op.path(rel)))
    except FilesError as exc:
        return jsonify({"ok": False, "msg": str(exc), **exc.extra}), exc.status
    except OSError as exc:
        log.error("Failed to save uploaded file: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Failed to save the uploaded file."}), 500
    finally:
        for tmp, _ in ready:
            case_files.discard(tmp)

    return jsonify({"ok": True, "saved_as": saved_paths, "skipped": skipped, "op": op.id,
                    "folder": target_dir.relative_to(FS_ROOT.resolve()).as_posix()})


# ---- Case briefs ----------------------------------------------------------
# Each case may hold one brief, a PDF at <case>/Brief.pdf beside Note.json.
# It is uploaded, replaced and deleted from Manage Case (File Category ->
# Brief) and previewed from the Brief button there.  The Note is untouched.
CASE_BRIEF_NAME = "Brief.pdf"


def _case_brief_dir(year: Any, month: Any, case: Any) -> Path:
    """The validated directory of an existing case; raises ValueError."""
    year, month, case = (normalize_ws(v) for v in (year, month, case))
    for label, component in (("Year", year), ("Month", month), ("Case", case)):
        err = validate_fs_component(component)
        if err:
            raise ValueError(f"{label}: {err}")
    if not re.fullmatch(r"\d{4}", year):
        raise ValueError("Invalid year")
    cdir = _safe_path(FS_ROOT / year / month / case, FS_ROOT)
    if not cdir.is_dir():
        raise ValueError("Case not found")
    return cdir


@app.get("/api/case-brief")
@require_login_api
def api_case_brief_status():
    args = request.args
    try:
        cdir = _case_brief_dir(args.get("year"), args.get("month"), args.get("case"))
    except (ValueError, OSError) as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    path = cdir / CASE_BRIEF_NAME
    if not path.is_file():
        return jsonify({"ok": True, "exists": False})
    stat = path.stat()
    return jsonify({"ok": True, "exists": True, "size": stat.st_size,
                    "mtime": int(stat.st_mtime), "name": f"Brief - {cdir.name}.pdf"})


@app.get("/api/case-brief/file")
@require_login_api
def api_case_brief_file():
    args = request.args
    try:
        cdir = _case_brief_dir(args.get("year"), args.get("month"), args.get("case"))
    except (ValueError, OSError):
        return jsonify({"ok": False, "msg": "Case not found."}), 404
    path = cdir / CASE_BRIEF_NAME
    if not path.is_file():
        return jsonify({"ok": False, "msg": "This case has no brief."}), 404
    download = args.get("download") in {"1", "true", "yes"}
    resp = send_file(path, mimetype="application/pdf", as_attachment=download,
                     download_name=f"Brief - {cdir.name}.pdf", conditional=True)
    # Replacing a brief keeps its name, so make the browser revalidate rather
    # than show the previous version from cache.
    resp.cache_control.no_cache = True
    return resp


@app.post("/api/case-brief/delete")
@require_login_api
def api_case_brief_delete():
    data = request.get_json(silent=True) or {}
    try:
        cdir = _case_brief_dir(data.get("year"), data.get("month"), data.get("case"))
    except (ValueError, OSError) as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    path = cdir / CASE_BRIEF_NAME
    if not path.is_file():
        return jsonify({"ok": False, "msg": "This case has no brief."}), 404
    try:
        _bin_item(path)
    except OSError as exc:
        log.error("Failed to delete case brief: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Could not delete the brief."}), 500
    log.info("Brief deleted for %s by %s", cdir.name, g.current_user["email"])
    return jsonify({"ok": True})


# ---- Directory templates -------------------------------------------------

@app.post("/api/case-template")
@require_login_api
def api_case_template():
    """Pre-create the standard sub-folders under a case's subcategory.

    Folders otherwise only appear as a side effect of uploading into them, so
    a freshly opened case has no shape until the first file lands.  This lays
    the whole structure out up front and creates nothing else — no file is
    written.  Idempotent, so running it twice is harmless.

    The path is built exactly as :func:`manage_case_upload` builds it, via the
    shared :func:`_folder_component`, so an upload afterwards lands in these
    folders rather than near-miss siblings.
    """
    data = request.get_json(silent=True) or {}
    year = normalize_ws(data.get("year"))
    month = normalize_ws(data.get("month"))
    case_name = normalize_ws(data.get("case"))
    if not (year and month and case_name):
        return jsonify({"ok": False, "msg": "Year, Month, and Case Name are required."}), 400

    # Validate each component before joining: this is what stops "../.." long
    # before _safe_path would have to catch it.
    for label, component in (("Year", year), ("Month", month), ("Case Name", case_name)):
        err = validate_fs_component(component)
        if err:
            return jsonify({"ok": False, "msg": f"{label}: {err}"}), 400

    try:
        cdir = _safe_path(FS_ROOT / year / month / case_name, FS_ROOT)
    except (ValueError, OSError):
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    if not cdir.is_dir():
        return jsonify({"ok": False, "msg": "Case directory does not exist. Create the case first."}), 400

    subcategory = _folder_component(data.get("subcategory"))
    if not subcategory:
        return jsonify({"ok": False, "msg": "Choose a subcategory first."}), 400
    proceeding = _folder_component(data.get("proceeding"))

    base = cdir / subcategory
    if proceeding:
        base = base / proceeding
    try:
        base = _safe_path(base, FS_ROOT)
    except (ValueError, OSError):
        return jsonify({"ok": False, "msg": "Invalid subcategory/proceeding."}), 400

    created: List[str] = []
    existed: List[str] = []
    try:
        base.mkdir(parents=True, exist_ok=True)
        for name in STANDARD_SUBDIRS:
            sub = _safe_path(base / name, FS_ROOT)
            if sub.is_dir():
                existed.append(name)
            else:
                sub.mkdir(exist_ok=True)
                created.append(name)
    except (OSError, ValueError) as exc:
        log.error("Failed to create directory template: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Failed to create the folders."}), 500

    return jsonify({
        "ok": True,
        # Relative, so the UI can show it verbatim without leaking the layout.
        "base": base.relative_to(FS_ROOT.resolve()).as_posix(),
        "created": created,
        "existed": existed,
    })


# ---- Safe file serving (whitelist FS_ROOT) ------------------------------

@app.get("/static-serve")
@require_login
def static_serve():
    raw = request.args.get("path", "")
    try:
        path = _safe_path(Path(raw), FS_ROOT)
    except (ValueError, OSError):
        return "Not found", 404
    if not path.is_file():
        return "Not found", 404
    return _files_send(path, path.name)


# ---- Search -------------------------------------------------------------

@app.get("/search")
@require_login_api
def search():
    """
    Query params:
      q: free text (matches relative path)
      year: '2025'
      month: 'Jan' | 'Feb' | ...
      party: fragment to match in Case folder name (Petitioner v. Respondent)
      domain: 'Criminal' | 'Civil' | 'Commercial'
      subcategory: subfolder name e.g. 'Transfer Petitions', 'Orders/Judgments', 'Primary Documents'
      type: ignored for folder-driven search (still accepted but not required)
    Behavior:
      - If domain is given but subcategory is empty => return empty result set (force specificity).
      - If subcategory is provided => enumerate case dirs and list files found under that subfolder only.
      - Otherwise (no domain/subcategory) => fallback to broad scan with q/party/year/month filters.
    """
    q        = normalize_ws(request.args.get("q"))
    year     = normalize_ws(request.args.get("year"))
    month    = normalize_ws(request.args.get("month"))
    party    = normalize_ws(request.args.get("party"))
    domain   = normalize_ws(request.args.get("domain"))        # used only to require subcat if provided
    subcat   = normalize_ws(request.args.get("subcategory"))
    # ftype kept for backward compat but not used in folder mode
    # ftype    = normalize_ws(request.args.get("type"))

    results = []
    if not FS_ROOT.exists():
        return jsonify({"results": results})

    # Helper: yield candidate month directories given year/month filters
    def month_dirs():
        root = FS_ROOT
        years = [FS_ROOT / year] if year else [d for d in root.iterdir() if d.is_dir()]
        for y in years:
            if not y.is_dir():
                continue
            # Only consider 4-digit year directories (skip "Case Law" etc.)
            if not re.fullmatch(r"\d{4}", y.name):
                continue
            months = [y / month] if month else [d for d in y.iterdir() if d.is_dir()]
            for m in months:
                if m.is_dir():
                    yield m  # e.g., fs-files/2025/Jan

    # HARD RULE: if domain is given but subcategory is missing -> force empty
    if domain and not subcat:
        return jsonify({"results": []})

    # FOLDER-DRIVEN SEARCH when subcategory is present
    if subcat:
        subcat_lower = subcat.lower()

        for mdir in month_dirs():
            # case directories: fs-files/YYYY/Mon/<Case Name>
            for case_dir_path in mdir.iterdir():
                if not case_dir_path.is_dir():
                    continue

                case_name = case_dir_path.name  # "Petitioner v. Respondent"

                # party filter against case folder name
                if party and party.lower() not in case_name.lower():
                    continue

                # locate a child directory whose name matches subcategory (case-insensitive)
                target = None
                for child in case_dir_path.iterdir():
                    if child.is_dir() and child.name.lower() == subcat_lower:
                        target = child
                        break
                if target is None:
                    continue  # this case has no such subcategory folder

                # list allowed files inside that subcategory folder (non-recursive)
                for name in sorted(os.listdir(target)):
                    p = target / name
                    if not p.is_file():
                        continue
                    if case_files.name_problem(name):
                        continue

                    rel = p.relative_to(FS_ROOT)
                    # optional q filter against relative path text
                    if q and (q.lower() not in str(rel).lower()):
                        continue

                    results.append({
                        "file": name,
                        "path": str(p),
                        "rel":  str(rel),
                    })

        return jsonify({"results": results})

    # FALLBACK: no subcategory -> return matching case FOLDERS (not individual files)
    folders = [
        case for mdir in month_dirs() for case in sorted(mdir.iterdir(), key=lambda p: p.name.lower())
        if case.is_dir() and not case.name.startswith(".") and party.casefold() in case.name.casefold()
    ]
    return jsonify({"mode": "cases", "results": _find_cases(q, folders, in_files=True)[:200]})


# ---- delete-file --------------------------------

def _in_case_tree(path: Path) -> bool:
    """True for anything under a year folder of FS_ROOT."""
    rel = path.relative_to(FS_ROOT.resolve())
    return bool(rel.parts) and re.fullmatch(r"\d{4}", rel.parts[0]) is not None


def _bin_item(path: Path) -> Dict[str, Any]:
    rel = path.relative_to(FS_ROOT.resolve()).as_posix()
    done = case_files.delete(get_app_db(), FS_ROOT, g.current_user, [rel])
    _files_done("to the bin", rel)
    return done



@app.post("/api/delete-file")
@require_admin_api
def api_delete_file():
    """
    Delete a file under FS_ROOT, given JSON:
      {"path": "/full/path/inside/FS_ROOT/.."}
    """
    try:
        data = request.get_json(silent=True) or {}
        raw = (data.get("path") or "").strip()
        if not raw:
            return jsonify({"ok": False, "msg": "Missing 'path'"}), 400

        try:
            target = _safe_path(Path(raw), FS_ROOT)
        except ValueError:
            return jsonify({"ok": False, "msg": "Not found"}), 404
        if not target.is_file():
            return jsonify({"ok": False, "msg": "Not a file"}), 400

        if _in_case_tree(target):
            return jsonify({"ok": True, "op": _bin_item(target)["op"]})
        target.unlink()
        return jsonify({"ok": True})
    except FilesError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), exc.status
    except FileNotFoundError:
        return jsonify({"ok": False, "msg": "File not found"}), 404
    except Exception as e:
        log.error("Delete failed: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Delete failed."}), 500


# ---- Rename case directory ------------------------------------

@app.post("/api/rename-case")
@require_admin_api
def api_rename_case():
    data = request.get_json(silent=True) or {}
    raw_path = (data.get("path") or "").strip()
    new_name = normalize_ws(data.get("new_name") or "")

    # Alternative addressing by calendar coordinates, used by the note editor
    # (which knows a case as year/month/name, not as an absolute path).  Each
    # component is validated before it is joined; _safe_path re-checks below.
    if not raw_path:
        parts = [(data.get(k) or "").strip() for k in ("year", "month", "case")]
        if all(parts):
            for part in parts:
                err = validate_fs_component(part)
                if err:
                    return jsonify({"ok": False, "msg": err}), 400
            raw_path = str(FS_ROOT.joinpath(*parts))

    if not raw_path or not new_name:
        return jsonify({"ok": False, "msg": "Missing 'path' or 'new_name'"}), 400

    err = validate_fs_component(new_name)
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    try:
        source = _safe_path(Path(raw_path), FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400

    if not source.is_dir():
        return jsonify({"ok": False, "msg": "Case directory not found"}), 404

    try:
        rel = source.relative_to(FS_ROOT.resolve())
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    if len(rel.parts) < 3:
        return jsonify({"ok": False, "msg": "Cannot rename top-level directories"}), 403

    target = source.parent / new_name
    try:
        _safe_path(target, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid new name"}), 400

    if target.exists():
        return jsonify({"ok": False, "msg": "A case with that name already exists"}), 409

    # Hearings, invoices, stars and versions follow, or nothing changes at all.
    if len(rel.parts) == 3:
        try:
            case_files.rename(get_app_db(), FS_ROOT, g.current_user, rel.as_posix(), new_name)
        except FilesError as exc:
            return jsonify({"ok": False, "msg": str(exc)}), exc.status
        except (OSError, sqlite3.Error) as exc:
            log.error("Rename failed for %s: %s", rel, exc, exc_info=True)
            return jsonify({"ok": False, "msg": "Rename failed."}), 500
    else:
        source.rename(target)

    return jsonify({"ok": True, "new_path": str(target)})


# ---- Delete item (file or directory) --------------------------

@app.post("/api/delete-item")
@require_admin_api
def api_delete_item():
    """
    Delete a file or directory under FS_ROOT, given JSON:
      {"path": "/full/path/inside/FS_ROOT/.."}
      OR
      {"rel": "relative/path/under/FS_ROOT"}
    Directories are removed recursively.  Year and month directories
    (depth < 3) are protected from deletion.
    """
    try:
        data = request.get_json(silent=True) or {}
        raw = (data.get("path") or "").strip()
        rel_raw = (data.get("rel") or "").strip()
        if not raw and not rel_raw:
            return jsonify({"ok": False, "msg": "Missing 'path' or 'rel'"}), 400

        try:
            if raw:
                target = _safe_path(Path(raw), FS_ROOT)
            else:
                target = _safe_path(FS_ROOT / rel_raw, FS_ROOT)
        except ValueError:
            return jsonify({"ok": False, "msg": "Not found"}), 404

        # Prevent deleting FS_ROOT itself, year dirs, or month dirs
        try:
            rel = target.relative_to(FS_ROOT.resolve())
            depth = len(rel.parts)
        except ValueError:
            return jsonify({"ok": False, "msg": "Invalid path"}), 400
        if depth < 3:
            return jsonify({"ok": False, "msg": "Cannot delete top-level directories"}), 403

        if not target.exists():
            return jsonify({"ok": False, "msg": "Not found"}), 404

        # Case files go to the bin, a deleted case with its hearings.  Other
        # folders (case law from the search page) are still removed outright.
        if _in_case_tree(target):
            return jsonify({"ok": True, "op": _bin_item(target)["op"]})
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

        return jsonify({"ok": True})
    except FilesError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), exc.status
    except FileNotFoundError:
        return jsonify({"ok": False, "msg": "Not found"}), 404
    except Exception as e:
        log.error("Delete failed: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Delete failed."}), 500


# ════════════════════════════════════════════════════════════════════
# CALENDAR / COURT-EVENT TRACKER
# ════════════════════════════════════════════════════════════════════
#
# Hearing/listing dates, filing deadlines, appearance records, and misc
# deadlines per case.  Events reference cases by the filesystem path
# triple (year, month, case_name) — see services/calendar_events.py.
# Interns get read-only access (the write endpoints are simply not in
# _INTERN_ALLOWED_ENDPOINTS, so the intern guard 403s them).
# ════════════════════════════════════════════════════════════════════

_CAL_MONTH_NAMES = {
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
}


def _valid_iso_date(value: Any) -> bool:
    try:
        datetime.strptime(value or "", "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


def _valid_hhmm(value: str) -> bool:
    try:
        datetime.strptime(value or "", "%H:%M")
        return True
    except ValueError:
        return False


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _validate_reminders(raw):
    """Return (list of clean reminder specs, error message or None)."""
    if raw is None:
        return [], None
    if not isinstance(raw, list):
        return [], "Invalid reminders"
    out = []
    for r in raw:
        if not isinstance(r, dict):
            return [], "Invalid reminder"
        kind = r.get("kind")
        if kind not in rem.VALID_REMINDER_KINDS:
            return [], "Invalid reminder kind"
        spec = {"kind": kind}
        if kind == "at_time":
            at = (r.get("at_time") or "").strip()
            if not _valid_hhmm(at):
                return [], "Reminder time must be HH:MM"
            spec["at_time"] = at
        elif kind == "repeating":
            rep = r.get("repeat_every")
            if rep not in rem.VALID_REPEAT_EVERY:
                return [], "Invalid reminder repeat interval"
            try:
                lead = int(r.get("lead_minutes"))
            except (TypeError, ValueError):
                return [], "Invalid reminder lead time"
            if lead < 0:
                return [], "Invalid reminder lead time"
            spec["repeat_every"] = rep
            spec["lead_minutes"] = lead
        out.append(spec)
    return out, None


def _validate_case_triple(year: str, month: str, case_name: str,
                          must_exist: bool = False) -> Optional[str]:
    """Return an error message, or None when the triple is acceptable."""
    if not re.fullmatch(r"\d{4}", year or ""):
        return "Invalid year"
    if (month or "") not in _CAL_MONTH_NAMES:
        return "Invalid month"
    if not (case_name or "").strip():
        return "Missing case name"
    if validate_fs_component(case_name):
        return "Invalid case name"
    if must_exist and not (FS_ROOT / year / month / case_name).is_dir():
        return "Case directory not found"
    return None


def _validate_assignee_ids(raw_ids) -> tuple[list, Optional[str]]:
    """Assignees must be active admin/user accounts (never interns)."""
    ids = []
    for raw in (raw_ids or []):
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            return [], "Invalid assignee id"
        user = get_user_by_id(uid)
        if not user or not user["is_active"] or user["role"] == "intern":
            return [], f"Invalid assignee: {raw}"
        ids.append(uid)
    return ids, None


def _validate_participants(raw) -> tuple[list, Optional[str]]:
    participants = []
    for p in (raw or []):
        if not isinstance(p, dict):
            return [], "Invalid participant entry"
        display_name = normalize_ws(p.get("display_name") or "")
        user_id = p.get("user_id")
        if user_id is not None:
            user = get_user_by_id(user_id)
            if not user:
                return [], f"Unknown participant user: {user_id}"
            display_name = display_name or user["email"]
        if not display_name:
            return [], "Participant name is required"
        participants.append({"user_id": user_id, "display_name": display_name})
    return participants, None


@app.get("/calendar")
@require_login
def calendar_page():
    return render_template(
        "calendar.html",
        hearing_purposes=cal.HEARING_PURPOSES,
    )


@app.get("/api/calendar/events")
@require_login_api
def api_calendar_month():
    try:
        year = int(request.args.get("year", ""))
        month = int(request.args.get("month", ""))
        if not (1 <= month <= 12 and 1900 <= year <= 2200):
            raise ValueError
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid year/month"}), 400
    events = cal.events_for_month(get_app_db(), year, month)
    return jsonify({"ok": True, "events": events})


@app.get("/api/calendar/day")
@require_login_api
def api_calendar_day():
    date_iso = (request.args.get("date") or "").strip()
    if not _valid_iso_date(date_iso):
        return jsonify({"ok": False, "msg": "Invalid date"}), 400
    return jsonify({"ok": True, "date": date_iso, **cal.day_agenda(get_app_db(), date_iso)})


@app.get("/api/calendar/case-timeline")
@require_login_api
def api_calendar_case_timeline():
    year = (request.args.get("year") or "").strip()
    month = (request.args.get("month") or "").strip()
    case_name = (request.args.get("case") or "").strip()
    err = _validate_case_triple(year, month, case_name)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    events = cal.case_timeline(get_app_db(), year, month, case_name)
    case_exists = (FS_ROOT / year / month / case_name).is_dir() if FS_ROOT else False
    return jsonify({"ok": True, "events": events, "case_exists": case_exists})


@app.get("/api/calendar/assignable-users")
@require_login_api
def api_calendar_assignable_users():
    users = [
        {"id": u["id"], "email": u["email"], "name": u["display_name"] or u["email"]}
        for u in list_users()
        if u["is_active"] and u["role"] in ("admin", "user")
    ]
    return jsonify({"ok": True, "users": users})


def _event_payload_error(data: dict, *, creating: bool) -> Optional[str]:
    if creating:
        if (data.get("event_type") or "") not in cal.VALID_EVENT_TYPES:
            return "Invalid event type"
    if any(isinstance(data.get(k), (dict, list)) for k in ("status", "title", "purpose", "outcome", "notes", "order_text", "by_whom")):
        return "Each box takes plain text"
    if "status" in data and data["status"] not in cal.VALID_STATUSES:
        return "Invalid status"
    for key in ("event_date", "filed_on", "recur_until"):
        if data.get(key) and not _valid_iso_date(data[key]):
            return f"Invalid {key}"
    if (creating or "event_date" in data) and not data.get("event_date"):
        return "Missing event_date"
    # Timing: an explicitly timed event needs a valid start; end must be valid
    # and not before start.
    for key in ("start_time", "end_time"):
        if data.get(key) and not _valid_hhmm(data[key]):
            return f"Invalid {key}"
    if "all_day" in data and not _as_bool(data.get("all_day"), True):
        if not (data.get("start_time") and _valid_hhmm(data["start_time"])):
            return "A timed event needs a start time"
        if data.get("end_time") and data["end_time"] < data["start_time"]:
            return "End time cannot be before start time"
    # Recurrence
    freq = data.get("recur_freq")
    if freq not in (None, "") and freq not in cal.VALID_RECUR_FREQ:
        return "Invalid recurrence"
    if data.get("recur_interval") is not None:
        try:
            if int(data["recur_interval"]) < 1:
                return "Invalid recurrence interval"
        except (TypeError, ValueError):
            return "Invalid recurrence interval"
    return None


@app.post("/api/calendar/events")
@require_login_api
def api_calendar_create_event():
    data = request.get_json(silent=True) or {}
    year = str(data.get("case_year") or "").strip()
    month = str(data.get("case_month") or "").strip()
    case_name = normalize_ws(data.get("case_name") or "")

    err = (_validate_case_triple(year, month, case_name, must_exist=True)
           or _event_payload_error(data, creating=True))
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    assignee_ids, err = _validate_assignee_ids(data.get("assignee_ids"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    participants, err = _validate_participants(data.get("participants"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    reminders, err = _validate_reminders(data.get("reminders"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    conn = get_app_db()
    try:
        event_id = cal.create_event(
            conn,
            event_type=data["event_type"],
            case_year=year,
            case_month=month,
            case_name=case_name,
            event_date=data["event_date"],
            title=normalize_ws(data.get("title") or ""),
            purpose=normalize_ws(data.get("purpose") or "") or None,
            status=data.get("status", "pending"),
            outcome=(data.get("outcome") or "").strip() or None,
            filed_on=data.get("filed_on") or None,
            notes=(data.get("notes") or "").strip() or None,
            created_by=g.current_user["id"],
            all_day=_as_bool(data.get("all_day"), True),
            start_time=(data.get("start_time") or None),
            end_time=(data.get("end_time") or None),
            recur_freq=(data.get("recur_freq") or None),
            recur_interval=int(data.get("recur_interval") or 1),
            recur_until=(data.get("recur_until") or None),
            continuing=_as_bool(data.get("continuing"), False),
            assignee_ids=assignee_ids,
            participants=participants,
            by_whom=court.tidy(data.get("by_whom")) or None,
            **court.tidy_hearing(data),
        )
        if reminders:
            rem.replace_reminders(conn, event_id, reminders, created_by=g.current_user["id"])
        conn.commit()
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    return jsonify({"ok": True, "event": cal.get_event(conn, event_id)})


@app.get("/api/calendar/events/<int:event_id>")
@require_login_api
def api_calendar_event(event_id: int):
    event = cal.get_event(get_app_db(), event_id)
    if event is None:
        return jsonify({"ok": False, "msg": "Event not found"}), 404
    return jsonify({"ok": True, "event": event})


@app.route("/api/calendar/events/<int:event_id>", methods=["PUT"])
@require_login_api
def api_calendar_update_event(event_id: int):
    data = request.get_json(silent=True) or {}
    err = _event_payload_error(data, creating=False)
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    conn = get_app_db()
    before = cal.get_event(conn, event_id)
    if before is None:
        return jsonify({"ok": False, "msg": "Event not found"}), 404

    try:
        data.update(court.tidy_hearing(data))
        cal.update_event(conn, event_id, data)

        # Adjourning: record what it was adjourned TO. The schema already
        # defines related_event_id on a hearing as "the next hearing this one
        # was adjourned to", so the follow-up is a real entry on the calendar
        # rather than a date buried in this row.
        adjourned_to = (data.get("adjourned_to") or "").strip()
        if data.get("status") == "adjourned" and adjourned_to:
            if not _valid_iso_date(adjourned_to):
                return jsonify({"ok": False, "msg": "Invalid adjourned-to date"}), 400
            existing = cal.get_event(conn, event_id)
            follow_up = cal.create_event(
                conn,
                event_type=existing["event_type"],
                case_year=existing["case_year"],
                case_month=existing["case_month"],
                case_name=existing["case_name"],
                event_date=adjourned_to,
                title=existing.get("title") or "",
                purpose=existing.get("purpose"),
                assignee_ids=[a["user_id"] for a in (existing.get("assignees") or [])],
            )
            cal.update_event(conn, event_id, {"related_event_id": follow_up})
        if "assignee_ids" in data:
            assignee_ids, err = _validate_assignee_ids(data.get("assignee_ids"))
            if err:
                return jsonify({"ok": False, "msg": err}), 400
            cal.set_assignees(conn, event_id, assignee_ids)
        if "participants" in data:
            participants, err = _validate_participants(data.get("participants"))
            if err:
                return jsonify({"ok": False, "msg": err}), 400
            cal.set_participants(conn, event_id, participants)
        if "reminders" in data:
            reminders, err = _validate_reminders(data.get("reminders"))
            if err:
                return jsonify({"ok": False, "msg": err}), 400
            rem.replace_reminders(conn, event_id, reminders, created_by=g.current_user["id"])
        else:
            # timing/recurrence may have changed — keep any reminders in step
            rem.recompute_event_reminders(conn, event_id)
        conn.commit()
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    event = cal.get_event(conn, event_id)
    _move_order(conn, before, event)
    return jsonify({"ok": True, "event": event})


@app.route("/api/calendar/events/<int:event_id>", methods=["DELETE"])
@require_login_api
def api_calendar_delete_event(event_id: int):
    conn = get_app_db()
    # Snapshot first so the client can offer an undo. Returned to the caller
    # rather than held server-side: no expiry to manage, and it survives a
    # restart of the app between the delete and the undo.
    snapshot = cal.snapshot_event(conn, event_id)
    if not cal.delete_event(conn, event_id):
        return jsonify({"ok": False, "msg": "Event not found"}), 404
    conn.commit()
    return jsonify({"ok": True, "undo": snapshot})


@app.post("/api/calendar/events/restore")
@require_login_api
def api_calendar_restore_event():
    """Put back an event from the snapshot returned by DELETE (undo)."""
    data = request.get_json(silent=True) or {}
    snap = data.get("undo")
    if not isinstance(snap, dict):
        return jsonify({"ok": False, "msg": "Nothing to restore"}), 400
    conn = get_app_db()
    try:
        event_id = cal.restore_event(conn, snap)
    except Exception as exc:                       # malformed snapshot
        log.warning("Event restore failed: %s", exc)
        return jsonify({"ok": False, "msg": "Could not restore that entry."}), 400
    if event_id is None:
        return jsonify({"ok": False, "msg": "Could not restore that entry."}), 400
    with suppress(Exception):
        rem.recompute_event_reminders(conn, event_id)
    conn.commit()
    return jsonify({"ok": True, "event": cal.get_event(conn, event_id)})


@app.post("/api/calendar/events/<int:event_id>/mark-filed")
@require_login_api
def api_calendar_mark_filed(event_id: int):
    data = request.get_json(silent=True) or {}
    filed_on = (data.get("filed_on") or date.today().isoformat()).strip()
    if not _valid_iso_date(filed_on):
        return jsonify({"ok": False, "msg": "Invalid filed_on"}), 400
    conn = get_app_db()
    try:
        if not cal.mark_filed(conn, event_id, filed_on):
            return jsonify({"ok": False, "msg": "Event not found"}), 404
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    conn.commit()
    return jsonify({"ok": True, "event": cal.get_event(conn, event_id)})


@app.post("/api/calendar/events/<int:event_id>/mark-complete")
@require_login_api
def api_calendar_mark_complete(event_id: int):
    data = request.get_json(silent=True) or {}
    completed_at = (data.get("completed_at") or datetime.now().isoformat(timespec="minutes")).strip()
    # accept an ISO date or an ISO datetime (validate the date part)
    if not _valid_iso_date(completed_at[:10]):
        return jsonify({"ok": False, "msg": "Invalid completed_at"}), 400
    conn = get_app_db()
    prev = conn.execute(
        "SELECT status, completed_at FROM case_events WHERE id = ?", (event_id,)
    ).fetchone()
    try:
        if not cal.mark_complete(conn, event_id, completed_at):
            return jsonify({"ok": False, "msg": "Event not found"}), 404
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    rem.recompute_event_reminders(conn, event_id)
    conn.commit()
    return jsonify({
        "ok": True,
        "event": cal.get_event(conn, event_id),
        # What it was before, so the client can offer "Undo".
        "undo": {"status": prev["status"] if prev else "pending"},
    })


@app.get("/api/calendar/events/<int:event_id>/reminders")
@require_login_api
def api_calendar_list_reminders(event_id: int):
    conn = get_app_db()
    if cal.get_event(conn, event_id) is None:
        return jsonify({"ok": False, "msg": "Event not found"}), 404
    return jsonify({"ok": True, "reminders": rem.reminders_for_event(conn, event_id)})


@app.post("/api/calendar/events/<int:event_id>/reminders")
@require_login_api
def api_calendar_create_reminder(event_id: int):
    data = request.get_json(silent=True) or {}
    specs, err = _validate_reminders([data])
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    conn = get_app_db()
    if cal.get_event(conn, event_id) is None:
        return jsonify({"ok": False, "msg": "Event not found"}), 404
    try:
        rem.create_reminder(conn, event_id=event_id, created_by=g.current_user["id"], **specs[0])
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    conn.commit()
    return jsonify({"ok": True, "reminders": rem.reminders_for_event(conn, event_id)})


@app.delete("/api/calendar/reminders/<int:reminder_id>")
@require_login_api
def api_calendar_delete_reminder(reminder_id: int):
    conn = get_app_db()
    if not rem.delete_reminder(conn, reminder_id):
        return jsonify({"ok": False, "msg": "Reminder not found"}), 404
    conn.commit()
    return jsonify({"ok": True})


@app.post("/api/calendar/record-appearance")
@require_login_api
def api_calendar_record_appearance():
    data = request.get_json(silent=True) or {}
    year = (data.get("case_year") or "").strip()
    month = (data.get("case_month") or "").strip()
    case_name = normalize_ws(data.get("case_name") or "")

    err = _validate_case_triple(year, month, case_name)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    appearance_date = (data.get("appearance_date") or "").strip()
    if not _valid_iso_date(appearance_date):
        return jsonify({"ok": False, "msg": "Invalid appearance_date"}), 400
    next_date = (data.get("next_date") or "").strip() or None
    if next_date and not _valid_iso_date(next_date):
        return jsonify({"ok": False, "msg": "Invalid next_date"}), 400

    participants, err = _validate_participants(data.get("participants"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    if not participants:
        return jsonify({"ok": False, "msg": "At least one participant is required"}), 400
    assignee_ids, err = _validate_assignee_ids(data.get("assignee_ids"))
    if err:
        return jsonify({"ok": False, "msg": err}), 400

    hearing_event_id = data.get("hearing_event_id")
    conn = get_app_db()
    if hearing_event_id is not None:
        hearing = cal.get_event(conn, int(hearing_event_id))
        if hearing is None or hearing["event_type"] != "hearing":
            return jsonify({"ok": False, "msg": "Hearing event not found"}), 404

    result = cal.record_appearance(
        conn,
        case_year=year,
        case_month=month,
        case_name=case_name,
        appearance_date=appearance_date,
        participants=participants,
        outcome=(data.get("outcome") or "").strip() or None,
        notes=(data.get("notes") or "").strip() or None,
        hearing_event_id=int(hearing_event_id) if hearing_event_id is not None else None,
        next_date=next_date,
        next_purpose=normalize_ws(data.get("next_purpose") or "") or None,
        assignee_ids=assignee_ids,
        created_by=g.current_user["id"],
    )
    conn.commit()
    return jsonify({"ok": True, **result})


# ---- Case page ------------------------------------------------------------

def _case_from(source) -> tuple:
    """(year, month, name) of a case that is on the disk, or CourtError."""
    case = tuple(court.tidy(source.get(k)) for k in ("year", "month", "case"))
    err = _validate_case_triple(*case, must_exist=True)
    if err:
        raise court.CourtError(err)
    return case


def _case_note(folder: Path) -> Dict[str, Any]:
    """What Create Case wrote down.  A note edited into something else is not an error."""
    try:
        note = json.loads((folder / "Note.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


@app.get("/case")
@require_login
def case_page():
    try:
        case = _case_from(request.args)
    except court.CourtError:
        flash("That case is no longer there. It may have been renamed or deleted.", "error")
        return redirect(url_for("home"))
    return render_template("case.html", case=case)


def _case_api(view):
    """Answers for the case page: what the person can put right comes back as 400."""
    @wraps(view)
    @require_login_api
    def wrapped(*args, **kw):
        try:
            return jsonify({"ok": True, **view(get_app_db(), *args, **kw)})
        except (court.CourtError, FilesError) as exc:
            get_app_db().rollback()
            missing = "not found" in str(exc) or "no longer there" in str(exc)
            return jsonify({"ok": False, "msg": str(exc)}), 404 if missing else 400
        except OverflowError:                       # an id no database could have given
            return jsonify({"ok": False, "msg": "That is no longer there."}), 404
    return wrapped


def _case_body() -> Dict[str, Any]:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise court.CourtError("Nothing was sent.")
    return data


def _case_kind(kind: str) -> str:
    if kind not in court.KINDS or kind == "reports":
        abort(404)
    return kind


def _case_court(note: Dict[str, Any]) -> str:
    """The court chosen when the case was created."""
    for key in ("Current Court/Forum", "Court of Origin"):
        name = note[key].get("Court/Forum") if isinstance(note.get(key), dict) else ""
        if name:
            return str(name)
    return ""


@app.get("/api/case")
@_case_api
def api_case(conn):
    case = _case_from(request.args)
    folder = FS_ROOT.joinpath(*case)
    note = _case_note(folder)
    today = date.today().isoformat()
    events = cal.case_timeline(conn, *case)
    upcoming = court.next_hearings(conn, today, case)
    own = court.details(conn, case)
    names = {p.name: p for p in case_files.tree(folder)}
    hearings = [e for e in events if e["event_type"] == "hearing"][::-1]
    for h in hearings:
        order = names.get(_order_name(h["event_date"], case[2]))
        h["order_rel"] = order.relative_to(FS_ROOT.resolve()).as_posix() if order else ""
    chain = court.chain(conn, case)
    for link in chain:
        there = (link["link_year"], link["link_month"], link["link_name"])
        link["ours"] = all(there) and FS_ROOT.joinpath(*there).is_dir()
    brief = folder / CASE_BRIEF_NAME
    return {
        "year": case[0], "month": case[1], "case": case[2], "rel": "/".join(case), "today": today,
        "category": note.get("Case Category") or "", "our_party": note.get("Our Party") or "",
        "note": str(note.get("Additional Notes") or ""),
        "court": {**(own or dict.fromkeys(court.COURT_FIELDS, "")), "court": (own or {}).get("court") or _case_court(note),
                  "judges": court.judges((own or {}).get("bench"))},
        "parties": court.rows(conn, "parties", case),
        "applications": court.rows(conn, "applications", case),
        "links": chain,
        "steps": court.steps(conn, case),
        "hearings": hearings,
        "next_hearing": upcoming[0] if upcoming else None,
        "files": case_files.recent(conn, FS_ROOT, g.current_user, limit=4, only=folder),
        "brief": int(brief.stat().st_mtime) if brief.is_file() else None,
        "reports": reports.listing(conn, FS_ROOT, case),
    }


@app.post("/api/case/<kind>")
@_case_api
def api_case_save(conn, kind: str):
    """Add or change what is noted: court, parties, applications or links.
    With an "id" only the boxes that are sent are changed."""
    kind, data = _case_kind(kind), _case_body()
    case = _case_from(data)
    if kind == "links" and any(data.get(k) for k in ("link_year", "link_month", "link_name")):
        other = _case_from({k: court.tidy(data.get(f)) for k, f in
                            (("year", "link_year"), ("month", "link_month"), ("case", "link_name"))})
        if other == case:
            raise court.CourtError("A case cannot come before itself.")
    row_id = data.get("id")
    if row_id is not None and type(row_id) is not int:      # or it would be added a second time
        raise court.CourtError("The id must be a number.")
    row = court.save(conn, kind, case, data, row_id)
    conn.commit()
    return {"row": row}


@app.route("/api/case/<kind>/<int:row_id>", methods=["DELETE"])
@_case_api
def api_case_remove(conn, kind: str, row_id: int):
    row = court.remove(conn, _case_kind(kind), row_id)
    if row is None:
        raise court.CourtError("That is no longer there.")
    conn.commit()
    return {"undo": row}


@app.post("/api/case/<kind>/restore")
@_case_api
def api_case_restore(conn, kind: str):
    """Undo a deletion, from what it returned."""
    court.restore(conn, _case_kind(kind), _case_body().get("undo"))
    conn.commit()
    return {}


@app.post("/api/case/hearing/<int:event_id>/after")
@_case_api
def api_after_hearing(conn, event_id: int):
    """What happened at a hearing, what has to be done now, and the next date."""
    data, hearing = _case_body(), cal.get_event(conn, event_id)
    if hearing is None or hearing["event_type"] != "hearing":
        raise court.CourtError("That hearing is no longer there.")
    next_date = str(data.get("next_date") or "")
    if next_date and not _valid_iso_date(next_date):
        raise court.CourtError("The next date is not a real date.")
    if next_date and next_date <= hearing["event_date"]:
        raise court.CourtError("The next date must be after this hearing.")
    order = str(data.get("order_text") or "").replace("\r", "").strip()
    if len(order) > 20000:
        raise court.CourtError("The order is too long. Attach it, and paste only the directions.")
    steps = []
    if not isinstance(data.get("steps") or [], list):
        raise court.CourtError("Send what has to be done as a list.")
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            raise court.CourtError("Nothing was sent.")
        what, who, due = (court.tidy(step.get(k)) for k in ("what", "who", "due"))
        old = step.get("id")
        if old:
            there = cal.get_event(conn, old) if isinstance(old, int) else None
            if there is None or there["related_event_id"] != event_id:
                raise court.CourtError("Something that had to be done is no longer there. Open the hearing again.")
            if not what:
                raise court.CourtError(f"Write what has to be done, instead of “{there['title']}”.")
        if not what:
            continue
        due = due or next_date
        if not _valid_iso_date(due):
            raise court.CourtError(f"Enter a date for “{what}”, or a next date.")
        steps.append({"id": old, "what": what, "who": who, "due": due})
    next_id = cal.after_hearing(
        conn, hearing, outcome=court.tidy(data.get("outcome"), 1000), order_text=order, steps=steps,
        next_date=next_date or None, next_purpose=court.tidy(data.get("next_purpose")) or None,
        created_by=g.current_user["id"])
    rem.recompute_event_reminders(conn, event_id)
    if next_id:
        rem.recompute_event_reminders(conn, next_id)
    for step in steps:
        if step["id"]:
            rem.recompute_event_reminders(conn, step["id"])
    conn.commit()
    return {"next_hearing_id": next_id}


def _order_name(day: str, case_name: str) -> str:
    return f"Order dated {reports.dmy(day)} - {case_name[:150].rstrip()}.pdf"


def _move_order(conn, before, after) -> None:
    """The PDF of an order is named after the hearing, so it follows its date."""
    if before["event_type"] != "hearing" or before["event_date"] == after["event_date"]:
        return
    case = (before["case_year"], before["case_month"], before["case_name"])
    if not all(case) or FS_ROOT is None:
        return
    name = _order_name(before["event_date"], case[2])
    found = next((p for p in case_files.tree(FS_ROOT.joinpath(*case)) if p.name == name), None)
    if found:
        try:
            case_files.rename(conn, FS_ROOT, g.current_user, found.relative_to(FS_ROOT.resolve()).as_posix(),
                              _order_name(after["event_date"], case[2]))
        except case_files.FilesError as exc:          # one is already there for that date
            app.logger.info("Order of %s kept its name: %s", before["event_date"], exc)


@app.post("/api/case/hearing/<int:event_id>/order")
@_case_api
def api_hearing_order(conn, event_id: int):
    """Keep the PDF of an order in the case, and read its words."""
    hearing, upload = cal.get_event(conn, event_id), request.files.get("file")
    if hearing is None or hearing["event_type"] != "hearing":
        raise court.CourtError("That hearing is no longer there.")
    if upload is None or not (upload.filename or "").lower().endswith(".pdf"):
        raise court.CourtError("Choose the PDF of the order.")
    case = _case_from({"year": hearing["case_year"], "month": hearing["case_month"], "case": hearing["case_name"]})
    folder = FS_ROOT.resolve().joinpath(*case)
    kept = [p for p in folder.rglob("Judgments & Orders") if p.is_dir()]
    name = _order_name(hearing["event_date"], case[2])
    target = (kept[0] if len(kept) == 1 else folder / "Judgments & Orders") / name
    done = case_files.receive(conn, FS_ROOT, g.current_user, upload.save, target, choice="version")
    text = extract_text_for_index(FS_ROOT / done["rel"])
    text = re.sub(r"[ \t\xa0]+", " ", text.replace("\f", "\n"))
    return {"rel": done["rel"], "text": re.sub(r" ?\n(?: ?\n)+", "\n\n", text).strip()[:20000]}


# ---- Office report --------------------------------------------------------

@app.get("/report")
@require_login
def report_page():
    try:
        case = _case_from(request.args)
    except court.CourtError:
        flash("That case is no longer there. It may have been renamed or deleted.", "error")
        return redirect(url_for("home"))
    return render_template("report.html", case=case)


@app.get("/api/report")
@_case_api
def api_report(conn):
    """The report as the case stands now, or with *id* one made before."""
    case = _case_from(request.args)
    row = request.args.get("id", type=int) and court.get(conn, "reports", request.args.get("id", type=int))
    if row and (row["case_year"], row["case_month"], row["case_name"]) == case:
        data = json.loads(row["data"])
    else:
        data = reports.draft(conn, case, court_name=_case_court(_case_note(FS_ROOT.joinpath(*case))))
    return {"report": data, "fields": reports.fields(), "earlier": reports.earlier(conn, case)}


@app.post("/api/report")
@_case_api
def api_report_save(conn):
    """Make the PDF.  "report" may hold any of the fields; the case fills in the rest."""
    data = _case_body()
    case, given = _case_from(data), data.get("report") or {}
    if not isinstance(given, dict):
        raise court.CourtError("Nothing was sent.")
    return reports.save(conn, FS_ROOT, g.current_user, case, given, font=_register_times_new_roman(),
                        court_name=_case_court(_case_note(FS_ROOT.joinpath(*case))))


@app.get("/api/hearings/next")
@require_login_api
def api_next_hearings():
    """The home page's list.  Cases whose folder is gone are left out."""
    limit = min(max(request.args.get("limit", 5, type=int), 1), 50)
    found = []
    for h in court.next_hearings(get_app_db(), date.today().isoformat()):
        if FS_ROOT.joinpath(h["case_year"], h["case_month"], h["case_name"]).is_dir():
            found.append(h)
    return jsonify({"ok": True, "hearings": found[:limit], "total": len(found)})


@app.post("/api/calendar/send-test-digest")
@require_admin_api
def api_calendar_send_test_digest():
    try:
        result = send_daily_digest(force=True)
    except EmailConfigError as exc:
        return jsonify({"ok": False, "msg": f"SMTP is not configured: {exc}"}), 400
    return jsonify({"ok": True, **result})


# ---- Directory Search --------------------------

@app.get("/api/dir-tree")
@require_login_api
def api_dir_tree():
    """
    List directory contents starting from FS_ROOT.
    Query param:
      path: relative path under FS_ROOT (optional)
    Returns:
      { "dirs": [names], "files": [ {name, path} ] }
    """
    rel = (request.args.get("path") or "").strip()
    base = FS_ROOT
    try:
        if rel:
            try:
                base = _safe_path(FS_ROOT / rel, FS_ROOT)
            except ValueError:
                return jsonify({"dirs": [], "files": []})
        if not base.exists() or not base.is_dir():
            return jsonify({"dirs": [], "files": []})

        dirs = []
        files = []
        for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                dirs.append(entry.name)
            elif entry.is_file():
                if case_files.name_problem(entry.name) is None:
                    files.append({"name": entry.name, "path": str(entry)})
        return jsonify({"dirs": dirs, "files": files})
    except Exception as e:
        log.error("Directory listing failed: %s", e, exc_info=True)
        return jsonify({"dirs": [], "files": [], "error": "Unable to list directory."}), 500


# ════════════════════════════════════════════════════════════════════
# FILES PAGE
# ════════════════════════════════════════════════════════════════════
#
# A Drive-like view of FS_ROOT/<YYYY>/<Mmm>/<case>/…  Everything it does is
# in services/files.py, which decides what may go where; these routes only
# pass requests to it.  Folders with their own pages (Case Law, Invoices,
# Letterheads …) can be looked at and downloaded here, never changed.
# Interns are kept out by _INTERN_ALLOWED_ENDPOINTS.
# ════════════════════════════════════════════════════════════════════

def _files_api(handler):
    """Signed-in JSON route; what services/files.py refuses becomes the reply."""
    @wraps(handler)
    @require_login_api
    def wrapper(*args, **kwargs):
        if not FS_ROOT or not FS_ROOT.is_dir():
            return jsonify({"ok": False, "msg": "File storage is not set up yet."}), 503
        try:
            result = handler(*args, **kwargs)
        except FilesError as exc:
            return jsonify({"ok": False, "msg": str(exc), **exc.extra}), exc.status
        except OSError as exc:
            log.error("Files: %s failed: %s", request.path, exc, exc_info=True)
            return jsonify({"ok": False, "msg": "The disk refused that. Nothing was changed."}), 500
        return jsonify({"ok": True, **result}) if isinstance(result, dict) else result
    return wrapper


def _files_done(action: str, what: Any) -> None:
    log.info("Files: %s by %s: %s", action, g.current_user["email"], what)


def _files_body() -> Dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _files_text(data: Dict[str, Any], key: str) -> str:
    return normalize_ws(str(data.get(key) or ""))


def _files_rels(data: Dict[str, Any], key: str = "rels") -> List[str]:
    value = data.get(key)
    if not isinstance(value, list) or len(value) > 5000 or not all(isinstance(v, str) for v in value):
        raise FilesError("Nothing is selected.")
    return value


def _files_choice(value: Any) -> str:
    return value if value in {"version", "both", "skip"} else "ask"


def _files_send(path: Path, name: str):
    """Show what a browser can show safely; download everything else."""
    ext = case_files.extension(name)
    download = request.args.get("download") in {"1", "true", "yes"} or ext not in case_files.SHOWN_INLINE
    kind = "text/plain; charset=utf-8" if ext in {"txt", "json", "csv"} else None
    resp = send_file(path, mimetype=kind, as_attachment=download, download_name=name, conditional=True)
    # The same name can hold a newer version a minute later, and these are
    # client papers: only this browser keeps a copy, and it asks first.
    resp.cache_control.public = None
    resp.cache_control.private = True
    resp.cache_control.no_cache = True
    return resp


@app.get("/files")
@require_login
def files_page():
    return render_template("files.html", accepted=sorted(case_files.FILE_TYPES))


@app.get("/api/files/list")
@_files_api
def api_files_list():
    return case_files.listing(get_app_db(), FS_ROOT, g.current_user, request.args.get("path", ""))


@app.get("/api/files/overview")
@_files_api
def api_files_overview():
    return case_files.overview(get_app_db(), FS_ROOT, g.current_user)


@app.get("/api/files/search")
@_files_api
def api_files_search():
    return case_files.search(get_app_db(), FS_ROOT, g.current_user, request.args.get("q", "")[:200])


@app.get("/api/files/recent")
@_files_api
def api_files_recent():
    return {"items": case_files.recent(get_app_db(), FS_ROOT, g.current_user)}


@app.get("/api/files/starred")
@_files_api
def api_files_starred():
    return {"items": case_files.starred(get_app_db(), FS_ROOT, g.current_user)}


@app.get("/api/files/bin")
@_files_api
def api_files_bin():
    return {"items": case_files.bin_list(get_app_db(), g.current_user)}


@app.get("/api/files/details")
@_files_api
def api_files_details():
    return case_files.details(get_app_db(), FS_ROOT, g.current_user, request.args.get("rel", ""))


@app.get("/api/files/open")
@_files_api
def api_files_open():
    path, _ = case_files.resolve(FS_ROOT, request.args.get("rel", ""), firm=True)
    if not path.is_file():
        raise FilesError("That file is no longer there.", 404)
    return _files_send(path, path.name)


@app.get("/api/files/text")
@_files_api
def api_files_text():
    """The words of a file, page by page, scans included (services/pages.py)."""
    path, _ = case_files.resolve(FS_ROOT, request.args.get("rel", ""), firm=True)
    if not path.is_file():
        raise FilesError("That file is no longer there.", 404)
    try:
        return pages.read(path, request.args.get("from", 1, type=int), request.args.get("count", 10, type=int),
                          extract_text_for_index)
    except ValueError as exc:
        raise FilesError(str(exc))


@app.post("/api/files/star")
@_files_api
def api_files_star():
    data = _files_body()
    case_files.set_star(get_app_db(), FS_ROOT, g.current_user, _files_rels(data), bool(data.get("on")))
    return {}


@app.post("/api/files/new-folder")
@_files_api
def api_files_new_folder():
    data = _files_body()
    done = case_files.new_folder(get_app_db(), FS_ROOT, g.current_user,
                                 str(data.get("rel") or ""), _files_text(data, "name"))
    _files_done("new folder", done["rel"])
    return done


@app.post("/api/files/rename")
@_files_api
def api_files_rename():
    data = _files_body()
    done = case_files.rename(get_app_db(), FS_ROOT, g.current_user,
                             str(data.get("rel") or ""), _files_text(data, "name"))
    _files_done("rename", (data.get("rel"), done["rel"]))
    return done


@app.post("/api/files/transfer")
@_files_api
def api_files_transfer():
    """Move, or with ``copy`` copy, a selection into a folder."""
    data = _files_body()
    copying = bool(data.get("copy"))
    done = case_files.transfer(get_app_db(), FS_ROOT, g.current_user, _files_rels(data),
                               str(data.get("dest") or ""), copy=copying, choice=_files_choice(data.get("choice")))
    _files_done("copy" if copying else "move", (data["rels"], done["done"]))
    return done


@app.post("/api/files/delete")
@_files_api
def api_files_delete():
    data = _files_body()
    done = case_files.delete(get_app_db(), FS_ROOT, g.current_user, _files_rels(data))
    _files_done("to the bin", data["rels"])
    return done


@app.post("/api/files/restore")
@_files_api
def api_files_restore():
    data = _files_body()
    done = case_files.restore(get_app_db(), FS_ROOT, g.current_user, _files_rels(data, "tokens"),
                              _files_choice(data.get("choice")))
    _files_done("restore", done["done"])
    return done


@app.post("/api/files/purge")
@_files_api
def api_files_purge():
    """Delete chosen bin items for good, or with ``all`` empty the bin."""
    data = _files_body()
    tokens = None if data.get("all") is True else _files_rels(data, "tokens")
    count = case_files.purge(get_app_db(), FS_ROOT, g.current_user, tokens)
    _files_done("deleted for good", f"{count} item(s)")
    return {"count": count}


@app.post("/api/files/undo")
@_files_api
def api_files_undo():
    data = _files_body()
    redo = bool(data.get("redo"))
    try:
        op_id = int(data.get("op"))
    except (TypeError, ValueError):
        raise FilesError("There is nothing to undo.")
    kind = case_files.undo(get_app_db(), FS_ROOT, g.current_user, op_id, redo=redo)
    _files_done("redo" if redo else "undo", kind)
    return {"kind": kind}


@app.post("/api/files/check")
@_files_api
def api_files_check():
    """Before an upload: what would be refused, and which names are taken."""
    data = _files_body()
    return case_files.upload_check(FS_ROOT, str(data.get("rel") or ""), _files_rels(data, "names"))


@app.post("/api/files/upload")
@_files_api
def api_files_upload():
    """One file into one folder.  ``name`` is its path within a dropped folder.

    One at a time, so each can be shown, stopped and tried again by itself;
    ``op`` ties them together so the whole drop is undone as one.
    """
    form = request.form
    sent = request.files.getlist("file") + _assembled_uploads(form)
    if form.get("chunked"):
        @after_this_request
        def _drop_spools(response):
            _discard_assembled(form)
            return response
    if len(sent) != 1:
        raise FilesError("Send one file at a time.")
    target, _ = case_files.upload_target(FS_ROOT, form.get("rel", ""), form.get("name") or sent[0].filename or "")
    done = case_files.receive(get_app_db(), FS_ROOT, g.current_user, sent[0].save, target,
                              choice=_files_choice(form.get("choice")), extend=form.get("op", type=int))
    _files_done("upload", done["rel"])
    return done


@app.get("/api/files/versions")
@_files_api
def api_files_versions():
    return {"versions": case_files.versions(get_app_db(), FS_ROOT, g.current_user, request.args.get("rel", ""))}


@app.get("/api/files/version")
@_files_api
def api_files_version():
    return _files_send(*case_files.version_file(get_app_db(), FS_ROOT, request.args.get("id", 0, type=int)))


@app.post("/api/files/version")
@_files_api
def api_files_use_version():
    try:
        version_id = int(_files_body().get("id"))
    except (TypeError, ValueError):
        raise FilesError("That version is no longer there.", 404)
    done = case_files.use_version(get_app_db(), FS_ROOT, g.current_user, version_id)
    _files_done("earlier version", done["rel"])
    return done


@app.post("/api/files/close-names")
@_files_api
def api_files_close_names():
    """Folders that look like another spelling of the one about to be made.

    With ``among``, which of those names look like it instead: the correct
    names an old folder could be merged into.
    """
    data = _files_body()
    if "among" in data:
        return {"names": case_files.close_names(_files_text(data, "name"), _files_rels(data, "among"))}
    return {"names": case_files.close_folders(FS_ROOT, str(data.get("rel") or ""),
                                              _folder_component(_files_text(data, "name")))}


@app.post("/api/files/merge")
@_files_api
def api_files_merge():
    """Without ``stamp``: the list of what would move.  With it: do it."""
    data = _files_body()
    rel, name = str(data.get("rel") or ""), _files_text(data, "name")
    if not data.get("stamp"):
        return case_files.merge_plan(FS_ROOT, g.current_user, rel, name)
    done = case_files.merge(get_app_db(), FS_ROOT, g.current_user, rel, name, str(data["stamp"]))
    _files_done("merge", (rel, done["rel"]))
    return done


@app.post("/api/files/combine")
@_files_api
def api_files_combine():
    """Join PDFs and pictures, in the order given, into one new PDF."""
    from services import pdf_tools          # optional PDF packages, loaded when needed

    data = _files_body()
    rels = _files_rels(data)
    paths = [case_files.resolve(FS_ROOT, rel)[0] for rel in rels]
    if len(paths) < 2:
        raise FilesError("Choose at least two files.")
    if not all(p.is_file() for p in paths):
        raise FilesError("One of those files is no longer there.", 409)
    name = case_files.clean_name(re.sub(r"\.pdf$", "", _files_text(data, "name"), flags=re.I))
    if not name:
        raise FilesError("Give the new file a name.")
    folder, parts = case_files.destination(FS_ROOT, str(data.get("dest") or ""))
    if case_files.place(parts) in {"root", "year", "month", "case"}:
        raise FilesError("Choose a folder inside the case.")
    position = _page_number_position(data.get("numbers"))

    def save(tmp: Path) -> None:
        try:
            pdf_tools.combine(paths, tmp)
            if position:
                tmp.write_bytes(_add_page_numbers(BytesIO(tmp.read_bytes()), position).getvalue())
        except ValueError as exc:
            raise FilesError(str(exc))

    done = case_files.receive(get_app_db(), FS_ROOT, g.current_user, save, folder / f"{name}.pdf",
                              choice=_files_choice(data.get("choice")), kind="Combine")
    _files_done("combine", (rels, done["rel"]))
    return done


@app.route("/api/files/zip", methods=["GET", "POST"])
@_files_api
def api_files_zip():
    """A folder or a selection as one ZIP, sent while it is being made."""
    rels = [r for r in request.values.getlist("rel") if r.strip()]
    name, members = case_files.zip_members(FS_ROOT, rels)
    _files_done(f"ZIP of {len(members)} file(s)", rels)
    resp = Response(case_files.zip_stream(members), mimetype="application/zip")
    resp.headers.set("Content-Disposition", "attachment", filename=f"{secure_filename(name) or 'files'}.zip")
    resp.cache_control.no_store = True
    return resp


# Pictures of first pages are kept outside FS_ROOT, so they never show up in a case.
_FILES_THUMB_DIR = UPLOAD_SPOOL_DIR.parent / "files-thumbs"
_FILES_THUMB_WIDTH = 320


@app.get("/api/files/thumb")
@_files_api
def api_files_thumb():
    path, parts = case_files.resolve(FS_ROOT, request.args.get("rel", ""), firm=True)
    if not path.is_file():
        raise FilesError("That file is no longer there.", 404)
    ext = case_files.extension(path.name)
    kind = "pdf" if ext == "pdf" else "image" if ext in {"png", "jpg", "jpeg", "gif", "webp"} else None
    # Named after the file and its time, so a new version gets a new picture.
    key = hashlib.sha256(f"{'/'.join(parts)}:{path.stat().st_mtime_ns}".encode()).hexdigest()[:32]
    thumb = kind and _get_or_create_thumbnail(path, _FILES_THUMB_DIR, key, kind, width=_FILES_THUMB_WIDTH)
    if not thumb:
        raise FilesError("No picture for this file.", 415)
    resp = send_file(thumb, mimetype="image/png", conditional=True)
    resp.cache_control.public = None
    resp.cache_control.private = True
    resp.cache_control.max_age = STATIC_MAX_AGE
    return resp


# ════════════════════════════════════════════════════════════════════
# CASE LAW
# ════════════════════════════════════════════════════════════════════
#
# Upload, search, edit, and manage case-law judgements.  Each upload
# is indexed in case_law_index.db (SQLite + FTS5).  Directory layout:
#   FS_ROOT/Case Law/<Primary>/<SubType>/<Petitioner v Respondent>/
#
# Helpers: display-name builder, court/citation normalisation,
#          FTS boolean-query rewriter, index refresh.
# Routes: /case-law/upload, /case-law/search, /case-law/<id>/…
# ════════════════════════════════════════════════════════════════════

# ---- Display-name & normalisation helpers --------------------------------
def build_case_law_display_name(petitioner: str, respondent: str, citation: str) -> str:
    return f"{petitioner} vs {respondent} [{citation}]"


def normalize_primary_type(value: str) -> Optional[str]:
    candidate = normalize_ws(value)
    for option in CASE_LAW_PRIMARY_TYPES:
        if candidate.lower() == option.lower():
            return option
    return None


def normalize_case_type(primary: str, value: str) -> Optional[str]:
    pool = CASE_LAW_CASE_TYPES.get(primary)
    if not pool:
        return None
    candidate = normalize_ws(value)
    for option in pool:
        if candidate.lower() == option.lower():
            return option
    return None


# ── Court / Citation helpers ──────────────────────────────────────────────────

def normalize_court_type(value: str) -> Optional[str]:
    v = normalize_ws(value)
    for ct in COURT_TYPES:
        if v.lower() == ct.lower():
            return ct
    return None


def normalize_court_name(court_type: str, value: str) -> Optional[str]:
    v = normalize_ws(value)
    if court_type in TOP_COURTS:
        expected = TOP_COURTS[court_type][0]
        if not v or v.lower() == expected.lower():
            return expected
        return None
    if court_type == "High Court":
        for hc_name, _abbr, _hist in HIGH_COURTS:
            if v.lower() == hc_name.lower():
                return hc_name
        return None
    return None


def get_court_abbrev(court_type: str, court_name: str) -> str:
    if court_type in TOP_COURTS:
        return TOP_COURTS[court_type][1]
    return _COURT_ABBREV_MAP.get(court_name, "")


def format_citation(journal: str, year: int, volume: Optional[str],
                    court_abbrev: Optional[str], page: str) -> str:
    cfg = CITATION_JOURNAL_CONFIG.get(journal)
    if not cfg:
        return f"{journal} {year} {page}"
    return cfg["format"].format(
        year=year,
        volume=volume or "",
        court_abbrev=court_abbrev or "",
        page=page,
    ).strip()


def build_citation_display(citations: list) -> str:
    parts = []
    for c in citations:
        parts.append(format_citation(
            c.get("journal", ""),
            c.get("year", 0),
            c.get("volume"),
            c.get("court_abbrev"),
            c.get("page", ""),
        ))
    return "; ".join(parts) if parts else ""


def validate_citations(citations_data: list) -> tuple:
    """Validate list of citation dicts.
    Returns (ok: bool, error: str, normalized: list[dict])."""
    if not citations_data:
        return False, "At least one citation is required.", []
    normalized = []
    for i, c in enumerate(citations_data):
        journal = normalize_ws(c.get("journal", ""))
        if journal not in CITATION_JOURNALS:
            return False, f"Citation {i+1}: invalid journal '{journal}'.", []
        try:
            year = int(c.get("year", 0))
        except (ValueError, TypeError):
            return False, f"Citation {i+1}: year must be a number.", []
        if year < 1800 or year > datetime.now().year + 1:
            return False, f"Citation {i+1}: year looks invalid.", []
        volume = normalize_ws(c.get("volume", "") or "")
        court_ab = normalize_ws(c.get("court_abbrev", "") or "")
        page = normalize_ws(c.get("page", "") or "")
        cfg = CITATION_JOURNAL_CONFIG.get(journal, {})
        if cfg.get("has_volume") and not volume:
            return False, f"Citation {i+1}: volume is required for {journal}.", []
        if cfg.get("has_court_abbrev") and not court_ab:
            return False, f"Citation {i+1}: court abbreviation is required for {journal}.", []
        if not page:
            return False, f"Citation {i+1}: page/entry number is required.", []
        display = format_citation(journal, year, volume, court_ab, page)
        normalized.append({
            "journal": journal, "year": year, "volume": volume or None,
            "court_abbrev": court_ab or None, "page": page,
            "display": display, "ordinal": i,
        })
    return True, "", normalized


def save_citations(conn: sqlite3.Connection, case_id: int, citations: list) -> str:
    """Replace all citations for a case. Returns the display string."""
    conn.execute("DELETE FROM case_law_citations WHERE case_id = ?", (case_id,))
    for c in citations:
        conn.execute("""
            INSERT INTO case_law_citations
                (case_id, ordinal, journal, cite_year, volume, court_abbrev, page_number, display_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (case_id, c["ordinal"], c["journal"], c["year"],
              c.get("volume"), c.get("court_abbrev"), c["page"], c["display"]))
    display = build_citation_display(citations)
    conn.execute(
        "UPDATE case_law SET citation_display = ?, citation = ? WHERE id = ?",
        (display, display, case_id),
    )
    return display


def load_citations(conn: sqlite3.Connection, case_id: int) -> list:
    rows = conn.execute(
        "SELECT * FROM case_law_citations WHERE case_id = ? ORDER BY ordinal",
        (case_id,),
    ).fetchall()
    return [
        {
            "journal": r["journal"],
            "year": r["cite_year"],
            "volume": r["volume"],
            "court_abbrev": r["court_abbrev"],
            "page": r["page_number"],
            "display": r["display_text"],
            "ordinal": r["ordinal"],
        }
        for r in rows
    ]


# ---- Error / serialisation helpers ----------------------------------------
def case_law_error(message: str, status: int = 400):
    return jsonify({"ok": False, "msg": message}), status


def extract_note_summary(content: str) -> str:
    raw = content or ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            for key in ("Note", "note", "Summary", "summary", "Additional Notes", "additional_notes"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    except json.JSONDecodeError:
        pass
    return raw.strip()


def fetch_case_law_record(conn: sqlite3.Connection, case_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM case_law WHERE id = ?", (case_id,)).fetchone()


def case_law_file_path(row: sqlite3.Row) -> Path:
    try:
        full = _safe_path(FS_ROOT / row["folder_rel"] / row["file_name"], FS_ROOT)
    except ValueError:
        raise RuntimeError("Resolved file path escapes storage root")
    return full


def case_law_folder_path(row: sqlite3.Row) -> Path:
    try:
        folder = _safe_path(FS_ROOT / row["folder_rel"], FS_ROOT)
    except ValueError:
        raise RuntimeError("Resolved folder path escapes storage root")
    return folder


def case_law_note_path(row: sqlite3.Row) -> Path:
    try:
        note = _safe_path(FS_ROOT / row["note_path_rel"], FS_ROOT)
    except ValueError:
        raise RuntimeError("Resolved note path escapes storage root")
    return note


def serialize_case_law(row: sqlite3.Row, text_preview: str = "") -> Dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "petitioner": row["petitioner"],
        "respondent": row["respondent"],
        "citation": row["citation"],
        "citation_display": row["citation_display"] if "citation_display" in keys else row["citation"],
        "court_type": row["court_type"] if "court_type" in keys else None,
        "court_name": row["court_name"] if "court_name" in keys else None,
        "court_abbrev": row["court_abbrev"] if "court_abbrev" in keys else None,
        "decision_year": row["decision_year"],
        "decision_month": row["decision_month"],
        "primary_type": row["primary_type"],
        "case_type": row["case_type"],
        "folder": row["folder_rel"],
        "file_name": row["file_name"],
        "note_path": row["note_path_rel"],
        "note_preview": short_excerpt(row["note_text"], collapse_whitespace=False),
        "text_preview": short_excerpt(text_preview),
        "download_url": url_for("case_law_download", case_id=row["id"]),
        "note_url": url_for("case_law_note", case_id=row["id"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _parse_citation_text(raw: str) -> Optional[tuple]:
    """Try to match a citation string against known Indian legal citation formats.
    Returns (journal, year, volume, court_abbrev, page) or None."""
    m = _CITE_RE_SCC_ONLINE.search(raw)
    if m:
        return ("SCC Online", int(m.group(1)), None, m.group(2), m.group(3))
    m = _CITE_RE_SCC.search(raw)
    if m:
        return ("SCC", int(m.group(1)), m.group(2), None, m.group(3))
    m = _CITE_RE_SCR.search(raw)
    if m:
        return ("SCR", int(m.group(1)), m.group(2), None, m.group(3))
    m = _CITE_RE_INSC.search(raw)
    if m:
        return ("INSC", int(m.group(1)), None, None, m.group(2))
    m = _CITE_RE_AIR.search(raw)
    if m:
        return ("AIR", int(m.group(1)), m.group(2), m.group(2), m.group(3))
    return None


# ---- FTS5 index maintenance ----------------------------------------------
def refresh_case_law_index(
    conn: sqlite3.Connection,
    case_id: int,
    judgement_text: str,
    petitioner: str,
    respondent: str,
    citation: str,
    note_text: str,
) -> None:
    conn.execute("DELETE FROM case_law_fts WHERE rowid = ?", (case_id,))
    conn.execute(
        """
        INSERT INTO case_law_fts(rowid, content, petitioner, respondent, citation, note, case_id)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (
            case_id,
            judgement_text or "",
            petitioner,
            respondent,
            citation,
            note_text or "",
            case_id,
        ),
    )


_FTS_MAX_QUERY_LEN = 500
_FTS_MAX_NEAR_DISTANCE = 50
_FTS_TOKEN_RE = re.compile(r'"[^"]*"|\S+')
_FTS_NEAR_RE = re.compile(r"NEAR/(\d+)", re.IGNORECASE)


def _fts5_quote_term(token: str) -> str:
    """Wrap a term/phrase in double quotes so FTS5 operator characters
    (*, ^, :, parentheses, NEAR) inside it are treated as literal text."""
    if len(token) >= 2 and token.startswith('"') and token.endswith('"'):
        token = token[1:-1]
    token = token.replace('"', " ").strip()
    return f'"{token}"' if token else ""


def normalize_boolean_query(raw: str) -> str:
    """Convert a human-typed search query into safe FTS5 boolean syntax.

    Supports quoted phrases, AND/OR/NOT, and infix ``term NEAR/n term``.
    Every bare term is double-quoted so user input can never inject FTS5
    operator syntax; the result is always a syntactically valid MATCH
    expression (term, then operators only *between* terms).
    """
    query = normalize_ws(raw)[:_FTS_MAX_QUERY_LEN]
    if not query:
        return ""

    tokens = _FTS_TOKEN_RE.findall(query)
    parts: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]

        near = _FTS_NEAR_RE.fullmatch(token)
        if near and parts and parts[-1].startswith('"') and i + 1 < len(tokens):
            right = _fts5_quote_term(tokens[i + 1])
            if right:
                distance = min(int(near.group(1)), _FTS_MAX_NEAR_DISTANCE)
                left = parts.pop()
                parts.append(f"NEAR({left} {right}, {distance})")
                i += 2
                continue

        upper = token.upper()
        if upper in ("AND", "OR", "NOT"):
            parts.append(upper)
        else:
            quoted = _fts5_quote_term(token)
            if quoted:
                parts.append(quoted)
        i += 1

    # Enforce term (operator term)* shape: drop leading/trailing operators
    # and collapse runs of operators so the query cannot raise a syntax error.
    result: list[str] = []
    pending_op: Optional[str] = None
    for part in parts:
        if part in ("AND", "OR", "NOT"):
            if result:
                pending_op = part
        else:
            if result and pending_op:
                result.append(pending_op)
            result.append(part)
            pending_op = None
    return " ".join(result)


# ---- Case Law Upload & Search -------------------------------------------


# ---- POST /case-law/upload — accept judgement PDF, index, create Note.json
@app.post("/case-law/upload")
@require_login_api
def case_law_upload():
    if not FS_ROOT:
        return case_law_error("Storage root is not configured yet.")

    ensure_root()

    form = request.form
    petitioner = normalize_ws(form.get("petitioner") or "")
    respondent = normalize_ws(form.get("respondent") or "")
    decision_year_raw = normalize_ws(form.get("decision_year") or "")
    primary_raw = normalize_ws(form.get("primary_type") or "")
    case_type_raw = normalize_ws(form.get("case_type") or form.get("subtype") or "")
    note_text = (form.get("note") or "").strip()

    if not petitioner:
        return case_law_error("Petitioner name is required.")
    if not respondent:
        return case_law_error("Respondent name is required.")

    # ── Court / Forum validation ──
    court_type_raw = normalize_ws(form.get("court_type") or "")
    court_name_raw = normalize_ws(form.get("court_name") or "")
    if not court_type_raw:
        return case_law_error("Court/Forum selection is required.")
    court_type = normalize_court_type(court_type_raw)
    if not court_type:
        return case_law_error("Invalid court type.")
    court_name = normalize_court_name(court_type, court_name_raw)
    if not court_name:
        return case_law_error("Invalid court name for the selected court type.")
    court_ab = get_court_abbrev(court_type, court_name)

    # ── Structured citations ──
    citations_raw = form.get("citations_json") or "[]"
    try:
        citations_data = json.loads(citations_raw)
    except json.JSONDecodeError:
        return case_law_error("Invalid citations data.")
    ok, err, citations = validate_citations(citations_data)
    if not ok:
        return case_law_error(err)
    citation_display = build_citation_display(citations)

    try:
        decision_year = int(decision_year_raw)
    except ValueError:
        return case_law_error("Decision year must be a number.")

    current_year = datetime.now().year
    if decision_year < 1800 or decision_year > current_year + 1:
        return case_law_error("Decision year looks invalid.")

    decision_month = ""

    primary = normalize_primary_type(primary_raw)
    if not primary:
        return case_law_error("Primary classification must be Civil, Criminal, or Commercial.")

    case_type = normalize_case_type(primary, case_type_raw)
    if not case_type:
        return case_law_error("Please select a valid case type for the chosen classification.")

    if not note_text:
        return case_law_error("An additional note is required for case law entries.")

    upload = request.files.get("file")
    if not upload or upload.filename == "":
        return case_law_error("Attach the judgment file to upload.")

    upload_err = validate_upload(upload)
    if upload_err:
        return case_law_error(upload_err)

    ext = upload.filename.rsplit(".", 1)[1].lower()

    conn = get_case_law_db()
    existing = conn.execute(
        """
        SELECT id FROM case_law
        WHERE petitioner = ? AND respondent = ? AND citation = ?
          AND primary_type = ? AND subtype = ? AND decision_year = ?
        """,
        (petitioner, respondent, citation_display, primary, case_type, decision_year),
    ).fetchone()
    if existing:
        return case_law_error("A case law record with the same metadata already exists.", 409)

    display_name = build_case_law_display_name(petitioner, respondent, citation_display)
    safe_case_name = sanitize_case_law_component(display_name) or f"Case Law {decision_year}"

    case_law_root = _case_law_root()
    primary_segment = sanitize_case_law_component(primary, replacement="-") or "General"
    type_segment = sanitize_case_law_component(case_type, replacement="-") or "General"
    base_dir = case_law_root / primary_segment / type_segment / str(decision_year)
    base_dir.mkdir(parents=True, exist_ok=True)

    case_dir = ensure_unique_path(base_dir / safe_case_name)
    case_dir.mkdir(exist_ok=False)

    tmp_name = secure_filename(f"upload_{datetime.now().timestamp()}_{upload.filename}")
    tmp_path = case_dir / tmp_name
    upload.save(tmp_path)

    target_file = case_dir / f"{safe_case_name}.{ext}"
    target_file = ensure_unique_path(target_file)
    tmp_path.rename(target_file)

    cite_list_json = [
        {
            "Journal": c["journal"], "Year": c["year"],
            "Volume": c.get("volume") or "",
            "Court Abbreviation": c.get("court_abbrev") or "",
            "Page": c["page"], "Display": c["display"],
        }
        for c in citations
    ]
    note_payload = {
        "Petitioner": petitioner,
        "Respondent": respondent,
        "Court Type": court_type,
        "Court Name": court_name,
        "Citations": cite_list_json,
        "Citation": citation_display,
        "Decision Year": decision_year,
        "Primary Type": primary,
        "Case Type": case_type,
        "Note": note_text,
        "Saved At": datetime.now().isoformat(timespec="seconds"),
    }
    note_json = json.dumps(note_payload, indent=2)

    note_file = case_dir / "note.json"
    note_file.write_text(note_json, encoding="utf-8")

    judgement_text = extract_text_for_index(target_file)
    folder_rel = str(case_dir.relative_to(FS_ROOT))
    note_rel = str(note_file.relative_to(FS_ROOT))

    try:
        cur = conn.execute(
            """
            INSERT INTO case_law (
                petitioner, respondent, citation, citation_display,
                court_type, court_name, court_abbrev,
                decision_year, decision_month,
                primary_type, subtype, folder_rel, file_name, note_path_rel, note_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                petitioner,
                respondent,
                citation_display,
                citation_display,
                court_type,
                court_name,
                court_ab,
                decision_year,
                decision_month,
                primary,
                case_type,
                folder_rel,
                target_file.name,
                note_rel,
                note_text,
            ),
        )
        case_id = cur.lastrowid
        save_citations(conn, case_id, citations)
        refresh_case_law_index(
            conn,
            case_id,
            judgement_text,
            petitioner,
            respondent,
            citation_display,
            note_json,
        )
        conn.commit()
    except Exception as exc:
        shutil.rmtree(case_dir, ignore_errors=True)
        raise exc

    return jsonify({
        "ok": True,
        "case_id": case_id,
        "folder": folder_rel,
        "file": target_file.name,
        "note": note_rel,
    })


# ---- GET /case-law/search — FTS5 full-text + faceted search --------------
@app.get("/case-law/search")
@require_login_api
def case_law_search():
    if not FS_ROOT:
        return jsonify({"results": [], "filters": {}})

    conn = get_case_law_db()
    params: list[Any] = []
    where: list[str] = []
    join_fts = False

    text_query_raw = request.args.get("text") or ""
    text_query = normalize_ws(text_query_raw)
    if text_query:
        fts_query = normalize_boolean_query(text_query)
        if not fts_query:
            return jsonify({"results": []})
        join_fts = True
        where.append("c.id IN (SELECT rowid FROM case_law_fts WHERE case_law_fts MATCH ?)")
        params.append(fts_query)

    party_raw = normalize_ws(request.args.get("party") or "")
    party_mode = normalize_ws(request.args.get("party_mode") or "either")
    if party_raw:
        like = f"%{party_raw.lower()}%"
        if party_mode == "petitioner":
            where.append("LOWER(c.petitioner) LIKE ?")
            params.append(like)
        elif party_mode == "respondent":
            where.append("LOWER(c.respondent) LIKE ?")
            params.append(like)
        else:
            where.append("(LOWER(c.petitioner) LIKE ? OR LOWER(c.respondent) LIKE ?)")
            params.extend([like, like])

    citation_raw = normalize_ws(request.args.get("citation") or "")
    if citation_raw:
        where.append("LOWER(c.citation) LIKE ?")
        params.append(f"%{citation_raw.lower()}%")

    # Structured citation search (from Citation tab)
    cite_journal = normalize_ws(request.args.get("cite_journal") or "")
    cite_year_raw = normalize_ws(request.args.get("cite_year") or "")
    cite_volume = normalize_ws(request.args.get("cite_volume") or "")
    cite_page = normalize_ws(request.args.get("cite_page") or "")
    if cite_journal or cite_year_raw or cite_page:
        cite_where: list[str] = []
        cite_params: list[Any] = []
        if cite_journal:
            cite_where.append("cc.journal = ?")
            cite_params.append(cite_journal)
        if cite_year_raw:
            try:
                cite_where.append("cc.cite_year = ?")
                cite_params.append(int(cite_year_raw))
            except ValueError:
                return jsonify({"results": [], "error": "Invalid citation year."}), 400
        if cite_volume:
            cite_where.append("cc.volume = ?")
            cite_params.append(cite_volume)
        if cite_page:
            cite_where.append("cc.page_number = ?")
            cite_params.append(cite_page)
        sub = "SELECT cc.case_id FROM case_law_citations cc WHERE " + " AND ".join(cite_where)
        where.append(f"c.id IN ({sub})")
        params.extend(cite_params)

    year_raw = normalize_ws(request.args.get("year") or "")
    if year_raw:
        try:
            year_val = int(year_raw)
        except ValueError:
            return jsonify({"results": [], "error": "Invalid year filter supplied."}), 400
        where.append("c.decision_year = ?")
        params.append(year_val)

    primary_raw = normalize_ws(request.args.get("primary_type") or "")
    if primary_raw:
        primary = normalize_primary_type(primary_raw)
        if not primary:
            return jsonify({"results": [], "error": "Invalid primary classification."}), 400
        where.append("c.primary_type = ?")
        params.append(primary)

    case_type_raw = normalize_ws(request.args.get("case_type") or "")
    if case_type_raw and primary_raw:
        primary = normalize_primary_type(primary_raw)
        case_type = normalize_case_type(primary or "", case_type_raw)
        if not case_type:
            return jsonify({"results": [], "error": "Invalid case type supplied."}), 400
        where.append("c.subtype = ?")
        params.append(case_type)

    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        limit = 50
    limit = max(1, min(limit, 200))

    select_fields = [
        "c.id",
        "c.petitioner",
        "c.respondent",
        "c.citation",
        "c.citation_display",
        "c.court_type",
        "c.court_name",
        "c.court_abbrev",
        "c.decision_year",
        "c.decision_month",
        "c.primary_type",
        "c.subtype AS case_type",
        "c.folder_rel",
        "c.file_name",
        "c.note_path_rel",
        "c.note_text",
        "c.created_at",
        "c.updated_at",
    ]

    select_fields.append("'' AS fts_content")

    sql = "SELECT " + ", ".join(select_fields) + " FROM case_law c"

    if where:
        sql += " WHERE " + " AND ".join(where)

    sql += " ORDER BY c.decision_year DESC, c.created_at DESC LIMIT ?"
    params.append(limit)

    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        # Defensive: a malformed FTS5 expression must not produce a 500.
        log.warning("Case law search query rejected: %r", text_query_raw)
        return jsonify({"results": [], "filters": {}})
    results = [
        serialize_case_law(row, row["fts_content"]) for row in rows
    ]

    years = [r[0] for r in conn.execute("SELECT DISTINCT decision_year FROM case_law ORDER BY decision_year DESC").fetchall()]
    return jsonify({
        "results": results,
        "filters": {
            "years": years,
            "primary_types": list(CASE_LAW_PRIMARY_TYPES),
            "case_types": CASE_LAW_CASE_TYPES,
        },
    })


# ---- DELETE /case-law/<id> — remove record, files, and FTS entry ---------
@app.delete("/case-law/<int:case_id>")
@require_admin_api
def case_law_delete(case_id: int):
    if not FS_ROOT:
        return case_law_error("Storage root is not configured yet.")

    conn = get_case_law_db()
    row = fetch_case_law_record(conn, case_id)
    if not row:
        return case_law_error("Case law entry not found.", 404)

    try:
        folder_path = case_law_folder_path(row)
    except Exception as exc:
        log.error("Invalid case law folder for id %s: %s", case_id, exc, exc_info=True)
        return case_law_error("Invalid case law folder.", 500)

    try:
        if folder_path.exists():
            shutil.rmtree(folder_path)
    except FileNotFoundError:
        pass
    except Exception as exc:
        log.error("Failed to remove case law files for id %s: %s", case_id, exc, exc_info=True)
        return case_law_error("Failed to remove case files.", 500)

    try:
        conn.execute("DELETE FROM case_law WHERE id = ?", (case_id,))
        conn.execute("DELETE FROM case_law_fts WHERE rowid = ?", (case_id,))
        conn.commit()
    except Exception as exc:
        log.error("Failed to remove case law DB record %s: %s", case_id, exc, exc_info=True)
        return case_law_error("Failed to remove the database record.", 500)

    return jsonify({"ok": True, "deleted_id": case_id})


# ---- GET /case-law/<id>/download — stream the judgement file -------------
@app.get("/case-law/<int:case_id>/download")
@require_login
def case_law_download(case_id: int):
    if not FS_ROOT:
        return "Not found", 404

    conn = get_case_law_db()
    row = fetch_case_law_record(conn, case_id)
    if not row:
        return "Not found", 404

    try:
        file_path = case_law_file_path(row)
    except Exception:
        return "Not found", 404

    if not file_path.exists():
        return "Not found", 404

    return send_file(file_path, as_attachment=True)


# ---- GET|POST /case-law/<id>/note — read or update Note.json -------------
@app.route("/case-law/<int:case_id>/note", methods=["GET", "POST"])
@require_login_api
def case_law_note(case_id: int):
    if not FS_ROOT:
        return case_law_error("Storage root is not configured yet.")

    conn = get_case_law_db()
    row = fetch_case_law_record(conn, case_id)
    if not row:
        return case_law_error("Case law record not found.", 404)

    try:
        note_path = case_law_note_path(row)
    except Exception:
        return case_law_error("Invalid note path for this record."), 400

    if request.method == "GET":
        content = note_path.read_text(encoding="utf-8") if note_path.exists() else ""
        return jsonify({
            "ok": True,
            "content": content,
            "summary": row["note_text"],
        })

    data = request.get_json(silent=True) or {}
    content = data.get("content", "")

    parsed_payload: Optional[Dict[str, Any]] = None
    if isinstance(content, str) and content.strip():
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                parsed_payload = parsed
        except json.JSONDecodeError:
            parsed_payload = None

    current_primary = row["primary_type"]
    current_case_type = row["subtype"]

    primary_raw = None
    case_type_raw = None
    if parsed_payload is not None:
        primary_raw = parsed_payload.get("Primary Type") or parsed_payload.get("primary_type")
        case_type_raw = (
            parsed_payload.get("Case Type")
            or parsed_payload.get("Subtype")
            or parsed_payload.get("case_type")
        )

    primary_final = normalize_primary_type(primary_raw) if primary_raw else current_primary
    if not primary_final:
        return case_law_error("Invalid primary classification.", 400)

    case_type_candidate = case_type_raw or current_case_type
    case_type_final = normalize_case_type(primary_final, case_type_candidate or "")
    if not case_type_final:
        return case_law_error("Invalid case type for the selected classification.", 400)

    if parsed_payload is not None:
        parsed_payload["Primary Type"] = primary_final
        parsed_payload["Case Type"] = case_type_final
        content = json.dumps(parsed_payload, indent=2)

    summary = extract_note_summary(content)

    note_path.parent.mkdir(parents=True, exist_ok=True)
    note_path.write_text(content, encoding="utf-8")

    judgement_row = conn.execute("SELECT content FROM case_law_fts WHERE rowid = ?", (case_id,)).fetchone()
    judgement_text = judgement_row["content"] if judgement_row else ""

    refresh_case_law_index(
        conn,
        case_id,
        judgement_text,
        row["petitioner"],
        row["respondent"],
        row["citation"],
        content,
    )

    conn.execute(
        """
        UPDATE case_law
        SET note_text = ?,
            primary_type = ?,
            subtype = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (summary, primary_final, case_type_final, case_id),
    )
    conn.commit()

    return jsonify({"ok": True, "summary": summary})


# ---- Court / Citation metadata API --------------------------------

# ---- GET /case-law/courts — JSON list of courts for the form dropdowns ---
@app.get("/case-law/courts")
@require_login_api
def case_law_courts():
    """Return all court/forum and citation journal metadata for the frontend."""
    return jsonify({
        "court_types": list(COURT_TYPES),
        "top_courts": {k: {"name": v[0], "abbrev": v[1]} for k, v in TOP_COURTS.items()},
        "high_courts": [
            {"name": n, "abbrev": a, "historical": h}
            for n, a, h in HIGH_COURTS
        ],
        "journals": list(CITATION_JOURNALS),
        "journal_config": CITATION_JOURNAL_CONFIG,
    })


# ---- GET /case-law/<id>/detail — full record JSON for the edit modal -----
@app.get("/case-law/<int:case_id>/detail")
@require_login_api
def case_law_detail(case_id: int):
    """Return full case data including structured citations for the edit form."""
    if not FS_ROOT:
        return case_law_error("Storage root is not configured yet.")

    conn = get_case_law_db()
    row = conn.execute(
        "SELECT *, subtype AS case_type FROM case_law WHERE id = ?",
        (case_id,),
    ).fetchone()
    if not row:
        return case_law_error("Case law record not found.", 404)

    result = serialize_case_law(row)
    result["citations"] = load_citations(conn, case_id)

    # Also return note content from file
    try:
        npath = case_law_note_path(row)
        result["note_content"] = npath.read_text(encoding="utf-8") if npath.exists() else ""
    except Exception:
        result["note_content"] = ""

    return jsonify({"ok": True, "case": result})


# ---- PUT|POST /case-law/<id>/edit — update metadata, rename folder/file --
@app.route("/case-law/<int:case_id>/edit", methods=["PUT", "POST"])
@require_login_api
def case_law_edit(case_id: int):
    """Edit all metadata for a case law entry (except the judgment file)."""
    if not FS_ROOT:
        return case_law_error("Storage root is not configured yet.")

    conn = get_case_law_db()
    row = fetch_case_law_record(conn, case_id)
    if not row:
        return case_law_error("Case law record not found.", 404)

    data = request.get_json(silent=True) or {}

    petitioner = normalize_ws(data.get("petitioner") or "")
    respondent = normalize_ws(data.get("respondent") or "")
    if not petitioner:
        return case_law_error("Petitioner name is required.")
    if not respondent:
        return case_law_error("Respondent name is required.")

    # Court / forum
    court_type_raw = normalize_ws(data.get("court_type") or "")
    court_name_raw = normalize_ws(data.get("court_name") or "")
    court_type = normalize_court_type(court_type_raw) if court_type_raw else None
    court_name = normalize_court_name(court_type, court_name_raw) if court_type else None
    court_ab = get_court_abbrev(court_type, court_name) if court_type and court_name else None

    # Decision year
    try:
        decision_year = int(data.get("decision_year", 0))
    except (ValueError, TypeError):
        return case_law_error("Decision year must be a number.")
    current_year = datetime.now().year
    if decision_year < 1800 or decision_year > current_year + 1:
        return case_law_error("Decision year looks invalid.")

    # Classification
    primary_raw = normalize_ws(data.get("primary_type") or "")
    primary = normalize_primary_type(primary_raw)
    if not primary:
        return case_law_error("Primary classification must be Civil, Criminal, or Commercial.")

    case_type_raw = normalize_ws(data.get("case_type") or "")
    case_type = normalize_case_type(primary, case_type_raw)
    if not case_type:
        return case_law_error("Please select a valid case type for the chosen classification.")

    note_text = (data.get("note") or "").strip()

    # Citations
    citations_data = data.get("citations")
    if citations_data and isinstance(citations_data, list) and len(citations_data) > 0:
        ok, err, citations = validate_citations(citations_data)
        if not ok:
            return case_law_error(err)
        citation_display = build_citation_display(citations)
    else:
        citations = []
        citation_display = row["citation"]

    # Update DB row
    conn.execute("""
        UPDATE case_law SET
            petitioner = ?, respondent = ?, citation = ?,
            citation_display = ?, decision_year = ?,
            primary_type = ?, subtype = ?,
            court_type = ?, court_name = ?, court_abbrev = ?,
            note_text = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (petitioner, respondent, citation_display, citation_display,
          decision_year, primary, case_type,
          court_type, court_name, court_ab,
          note_text, case_id))

    if citations:
        save_citations(conn, case_id, citations)

    # Rewrite note.json
    try:
        npath = case_law_note_path(row)
        cite_list_json = [
            {
                "Journal": c["journal"], "Year": c["year"],
                "Volume": c.get("volume") or "",
                "Court Abbreviation": c.get("court_abbrev") or "",
                "Page": c["page"], "Display": c["display"],
            }
            for c in citations
        ]
        note_payload = {
            "Petitioner": petitioner,
            "Respondent": respondent,
            "Court Type": court_type or "",
            "Court Name": court_name or "",
            "Citations": cite_list_json,
            "Citation": citation_display,
            "Decision Year": decision_year,
            "Primary Type": primary,
            "Case Type": case_type,
            "Note": note_text,
            "Saved At": datetime.now().isoformat(timespec="seconds"),
        }
        npath.parent.mkdir(parents=True, exist_ok=True)
        npath.write_text(json.dumps(note_payload, indent=2), encoding="utf-8")
    except Exception:
        pass  # DB is source of truth

    # Refresh FTS
    fts_row = conn.execute(
        "SELECT content FROM case_law_fts WHERE rowid = ?", (case_id,)
    ).fetchone()
    judgement_text = fts_row["content"] if fts_row else ""
    refresh_case_law_index(
        conn, case_id, judgement_text,
        petitioner, respondent, citation_display, note_text,
    )

    conn.commit()

    updated_row = conn.execute(
        "SELECT *, subtype AS case_type FROM case_law WHERE id = ?",
        (case_id,),
    ).fetchone()
    result = serialize_case_law(updated_row)
    result["citations"] = load_citations(conn, case_id)
    return jsonify({"ok": True, "case": result})


# ---- API: fetch Note.json content (for modal) --------------------------
# ---- Note.json CRUD for ordinary cases (non-case-law) --------------------
@app.route("/api/note/<year>/<month>/<case_name>", methods=["POST"])
@require_login_api
def api_update_note(year, month, case_name):
    try:
        cdir = _safe_path(FS_ROOT / year / month / case_name, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    note_path = cdir / "Note.json"

    if not note_path.exists():
        template = make_note_json({})
        return jsonify({"ok": False, "msg": "Note.json not found", "template": template}), 404

    data = request.get_json(silent=True) or {}
    content = data.get("content", "")
    try:
        note_path.write_text(content, encoding="utf-8")
        return jsonify({"ok": True})
    except Exception as e:
        log.error("Note write failed: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Write failed."}), 500


# ---- API: Create Note.json --------------------------------
@app.post("/api/create-note")
@require_login_api
def api_create_note():
    data = request.get_json(silent=True) or {}
    case_path = (data.get("case_path") or "").strip()
    if case_path:
        parts = Path(case_path).parts
        if len(parts) < 3:
            return jsonify({"ok": False, "msg": "Invalid case_path"}), 400
        year, month, case = parts[-3], parts[-2], parts[-1]
    else:
        year  = (data.get("year") or "").strip()
        month = (data.get("month") or "").strip()
        case  = normalize_ws(data.get("case") or "")

    if not (year and month and case):
        return jsonify({"ok": False, "msg": "Year, month, and case are required"}), 400

    try:
        cdir = _safe_path(FS_ROOT / year / month / case, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    if not cdir.exists():
        return jsonify({"ok": False, "msg": "Case folder not found"}), 404

    note_file = cdir / "Note.json"
    if note_file.exists():
        return jsonify({"ok": False, "msg": "Note.json already exists"}), 400

    content = data.get("content") or ""

    payload: Dict[str, Any] = {}
    if content.strip():
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                payload = parsed
            else:
                payload = {"Additional Notes": content}
        except json.JSONDecodeError:
            payload = {"Additional Notes": content}

    try:
        text_out = make_note_json(payload)
        note_file.write_text(text_out, encoding="utf-8")
        return jsonify({"ok": True, "path": str(note_file)})
    except Exception as e:
        log.error("Note write failed: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Write failed."}), 500

@app.route("/api/note/<year>/<month>/<case_name>", methods=["GET", "POST"])
@require_login_api
def api_note(year, month, case_name):
    try:
        cdir = _safe_path(FS_ROOT / year / month / case_name, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid path"}), 400
    note_path = cdir / "Note.json"
    if not note_path.exists():
        template = make_note_json({})
        return jsonify({"ok": False, "msg": "Note.json not found", "template": template}), 404

    if request.method == "GET":
        content = note_path.read_text(encoding="utf-8")
        return jsonify({"ok": True, "content": content, "template": make_note_json({})})

    data = request.get_json(silent=True) or {}
    content = data.get("content", "")
    try:
        note_path.write_text(content, encoding="utf-8")
        return jsonify({"ok": True})
    except Exception as e:
        log.error("Note write failed: %s", e, exc_info=True)
        return jsonify({"ok": False, "msg": "Write failed."}), 500


# ════════════════════════════════════════════════════════════════════
# CHAT
# ════════════════════════════════════════════════════════════════════
#
# Messages between the people of the office (it was Mail until 4.13).
# Who may read and write what is decided in services/chat.py; an open
# page asks /api/chat/updates every few seconds for what has changed.
# ════════════════════════════════════════════════════════════════════

_CHAT_HERE: Dict[int, float] = {}       # user id → when a page they were looking at last asked
_CHAT_AWAY_SECONDS = 90


def _chat_api(view):
    """Signed-in JSON route; what services/chat.py refuses becomes the reply."""
    @wraps(view)
    @require_login_api
    def wrapped(*args, **kw):
        conn = get_app_db()
        try:
            found = view(conn, *args, **kw)
            return jsonify({"ok": True, **found}) if isinstance(found, dict) else found
        except (ChatError, FilesError, court.CourtError) as exc:
            conn.rollback()
            return jsonify({"ok": False, "msg": str(exc)}), getattr(exc, "status", 400)
        except OverflowError:                   # an id no database could have given
            conn.rollback()
            return jsonify({"ok": False, "msg": "That is no longer there."}), 404
    return wrapped


def _chat_number(name: str) -> int:
    return max(request.args.get(name, 0, type=int), 0)


def _chat_email(conn, chat_id: int, message_id: int) -> None:
    """Tell those who are away, once until they have read the chat."""
    now = time.monotonic()
    here = [uid for uid, at in _CHAT_HERE.items() if now - at < _CHAT_AWAY_SECONDS]
    addresses = chat.to_email(conn, chat_id, message_id, here)
    conn.commit()
    if not addresses:
        return
    by = chat.name_of(conn, g.current_user["id"])
    body = "\n".join([
        f"{by} has written to you in Case Organizer.", "",
        f"Read it here: {_site_link('chat_page', chat=chat_id)}", "",
        "This is an automated notification from Case Organizer.",
    ])
    for address in addresses:
        try:
            send_email_async(address, normalize_ws(f"New message from {by}"), body)
        except EmailConfigError:                # no email is set up: the chat works without it
            return
        except Exception as exc:
            log.warning("Chat notification could not be queued: %s", exc)


@app.get("/chat")
@require_login
def chat_page():
    return render_template("chat.html", largest_file=chat_files.LARGEST)


@app.get("/messages")
@app.get("/messages/<int:mail_id>")
@require_login
def old_mail(mail_id: int = 0):
    """Links in emails sent before Mail became Chat."""
    with suppress(OverflowError):
        found = chat.of_mail(get_app_db(), g.current_user, mail_id)
        if found:
            return redirect(url_for("chat_page", chat=found["chat"], message=found["id"]))
    return redirect(url_for("chat_page"))


@app.get("/api/chat/updates")
@_chat_api
def api_chat_updates(conn):
    """The list of chats and, for an open *chat*, its messages changed after *since*."""
    me = g.current_user
    if request.args.get("here") == "1":
        _CHAT_HERE[me["id"]] = time.monotonic()
    rev = chat.rev(conn)                        # read first: anything newer comes again next time
    found = {"rev": rev, "chats": chat.chats(conn, me)}
    if _chat_number("chat") in {c["id"] for c in found["chats"]}:
        found["messages"] = chat.with_links(conn, FS_ROOT, chat.changes(conn, me, _chat_number("chat"), _chat_number("since")))
    return found


@app.get("/api/chat/unread")
@_chat_api
def api_chat_unread(conn):
    return {"unread": g.unread_count}


@app.get("/api/chat/people")
@_chat_api
def api_chat_people(conn):
    return {"people": [p for p in chat.people(conn) if p["id"] != g.current_user["id"]]}


@app.get("/api/chat/search")
@_chat_api
def api_chat_search(conn):
    return {"messages": chat.with_links(conn, FS_ROOT, chat.search(conn, g.current_user, request.args.get("q", "")))}


@app.get("/api/chat/<int:chat_id>/messages")
@_chat_api
def api_chat_messages(conn, chat_id: int):
    rev = chat.rev(conn)
    found = chat.messages(conn, g.current_user, chat_id, before=_chat_number("before"), around=_chat_number("around"))
    return {"rev": rev, **found, "messages": chat.with_links(conn, FS_ROOT, found["messages"])}


@app.post("/api/chat/send")
@_chat_api
def api_chat_send(conn):
    """Write in a "chat", or "to" a person.  "files" are numbers from /api/chat/upload,
    "reply_to" is a message of the same chat; "once" for photos to be viewed one time.  "links": [{"kind": "case" | "file", "rel"} | {"kind": "hearing", "event_id"}]"""
    data, me = _case_body(), g.current_user
    links = chat.check_links(conn, FS_ROOT, me, data.get("links"))
    sent = chat.send(conn, me, chat_id=data.get("chat"), to=data.get("to"), body=data.get("body"), links=links,
                     sent=data.get("files"), reply_to=data.get("reply_to"), once=data.get("once", False))
    conn.commit()
    chat.with_links(conn, FS_ROOT, [sent["message"]])
    _chat_email(conn, sent["chat"], sent["message"]["id"])
    return sent


@app.route("/api/chat/message/<int:message_id>", methods=["PUT", "DELETE"])
@_chat_api
def api_chat_message(conn, message_id: int):
    if request.method == "DELETE":
        gone = chat.delete(conn, g.current_user, message_id)
        conn.commit()
        chat_files.erase(FS_ROOT, gone)
        return {}
    changed = chat.edit(conn, g.current_user, message_id, _case_body().get("body"))
    conn.commit()
    return {"message": chat.with_links(conn, FS_ROOT, [changed])[0]}


@app.post("/api/chat/upload")
@_chat_api
def api_chat_upload(conn):
    """Take in one file for a message that is being written; "seconds" for a voice message."""
    sent = request.files.getlist("file")
    if len(sent) != 1:
        raise FilesError("Send one file at a time.")
    seconds = request.form.get("seconds", type=float)
    found = chat_files.receive(conn, FS_ROOT, g.current_user, sent[0].save, sent[0].filename or "",
                               None if seconds is None or seconds != seconds else round(min(max(seconds, 0), 36000), 1))
    conn.commit()
    return {"file": found}


@app.route("/api/chat/file/<int:file_id>", methods=["GET", "DELETE"])
@_chat_api
def api_chat_file(conn, file_id: int):
    """Open a file of a message, or take one out of a message not yet sent."""
    if request.method == "DELETE":
        gone = chat_files.drop(conn, g.current_user, file_id)
        conn.commit()
        chat_files.erase(FS_ROOT, gone)
        return {}
    row = chat_files.find(conn, g.current_user, file_id)
    path = chat_files.place(FS_ROOT, row["token"])
    if not path.is_file():
        raise FilesError("That file is no longer there.", 404)
    return _files_send(path, row["name"])


@app.post("/api/chat/file/<int:file_id>/open")
@_chat_api
def api_chat_open_once(conn, file_id: int):
    """A photo to be viewed once: this one time, and no copy kept by the browser."""
    data, name, gone = chat.open_once(conn, FS_ROOT, g.current_user, file_id)
    conn.commit()
    chat_files.erase(FS_ROOT, gone)
    resp = send_file(BytesIO(data), download_name=name)
    resp.headers["Cache-Control"] = "no-store, private"
    return resp


@app.get("/api/chat/file/<int:file_id>/picture")
@_chat_api
def api_chat_picture(conn, file_id: int):
    """A photo made small for the chat."""
    row = chat_files.find(conn, g.current_user, file_id)
    path = chat_files.place(FS_ROOT, row["token"])
    small = row["width"] and path.is_file() and _get_or_create_thumbnail(path, path.parent, row["token"], "image", width=640)
    if not small:
        raise FilesError("No picture for this file.", 404)
    return _files_send(small, "picture.png")


@app.route("/api/chat/message/<int:message_id>/todo", methods=["POST", "PUT"])
@_chat_api
def api_chat_todo(conn, message_id: int):
    """Make a message a to-do of a case: "what", "who" (a user) and "due"; or (PUT) tick it: "done"."""
    data, me = _case_body(), g.current_user
    if request.method == "PUT":
        chat.tick_todo(conn, me, message_id, data.get("done"))
    else:
        chat.make_todo(conn, me, message_id, _case_from(data), data.get("what"), data.get("who"), data.get("due"))
    conn.commit()
    return {}


@app.post("/api/chat/<int:chat_id>/read")
@_chat_api
def api_chat_read(conn, chat_id: int):
    upto = _case_body().get("upto")
    if type(upto) is not int:
        raise ChatError("Say which message was read.")
    chat.mark_read(conn, g.current_user, chat_id, upto)
    conn.commit()
    return {}


@app.post("/api/chat/groups")
@_chat_api
def api_chat_new_group(conn):
    data = _case_body()
    chat_id = chat.new_group(conn, g.current_user, data.get("name"), data.get("people"))
    conn.commit()
    return {"chat": chat_id}


@app.route("/api/chat/groups/<int:chat_id>", methods=["PUT", "DELETE"])
@_chat_api
def api_chat_group(conn, chat_id: int):
    """Change the name and people of a group, or (DELETE) leave it."""
    if request.method == "DELETE":
        chat.leave(conn, g.current_user, chat_id)
        conn.commit()
        chat_files.sweep(conn, FS_ROOT, now=True)       # the last one out takes the files along
    else:
        data = _case_body()
        chat.edit_group(conn, g.current_user, chat_id, data.get("name"), data.get("people"))
    conn.commit()
    return {}


# ════════════════════════════════════════════════════════════════════
# INVOICES
# ════════════════════════════════════════════════════════════════════
#
# PDF invoice generation via ReportLab, auto-incrementing invoice
# numbers, and storage in FS_ROOT/Invoices/
# (and a copy in the case's own Invoices folder).
#
# Helpers: services/invoices.py (rules, PDFs), _invoice_target_path,
#          _save_invoice_file, _compute_next_invoice_number, etc.
# Routes: /invoice (page), /invoice/save, /api/invoices/...
# ════════════════════════════════════════════════════════════════════

# ---- PDF generation (ReportLab) ------------------------------------------
# With no letterhead chosen the sheet is probably headed paper, so the room its
# header and footer need is still left free (mm).
_INVOICE_BLANK_BAND = (48.0, 25.0)
_INVOICE_BAND_GAP_MM = 6.0


def _invoice_band(letterhead_id: Any) -> tuple[float, float]:
    """(top, bottom) in mm that keep clear of the letterhead's own printing."""
    measured = _measure_letterhead_margins(letterhead_id)
    if not measured:
        return _INVOICE_BLANK_BAND
    return (max(measured["header_mm"], 14.0) + _INVOICE_BAND_GAP_MM,
            max(measured["footer_mm"], 12.0) + _INVOICE_BAND_GAP_MM)


def _render_invoice(data: Dict[str, Any]) -> bytes:
    """The invoice as a PDF on its letterhead."""
    lid = data.get("letterhead_id")
    return _apply_letterhead_to_pdf(inv.invoice_pdf(data, *_invoice_band(lid)),
                                    _resolve_letterhead_path(lid)).getvalue()


# ---- Invoice metadata & numbering helpers --------------------------------
INVOICE_NUMBER_PAD = 5


class InvoiceNumberConflict(Exception):
    """Raised when the chosen invoice number is already taken."""
    """Raised when trying to reuse an existing invoice number."""


class InvoiceStorageError(Exception):
    """Raised when saving the invoice PDF to disk fails."""
    """Raised when an invoice cannot be written to disk."""


def _format_invoice_number_value(value: int) -> str:
    return str(max(value, 0)).zfill(INVOICE_NUMBER_PAD)


def _parse_invoice_number(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def _get_invoice_counter(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", ("invoice_next_number",)
    ).fetchone()
    if not row:
        return 1
    try:
        value = int(row["value"])
    except (TypeError, ValueError):
        value = 1
    return max(value, 1)


def _set_invoice_counter(conn: sqlite3.Connection, value: int) -> None:
    value = max(int(value), 1)
    conn.execute(
        """
        INSERT INTO app_settings(key, value, protected)
        VALUES('invoice_next_number', ?, 0)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(value),),
    )


def _compute_next_invoice_number(conn: sqlite3.Connection) -> int:
    counter = _get_invoice_counter(conn)
    row = conn.execute(
        """
        SELECT invoice_number
        FROM invoices
        WHERE invoice_number GLOB '[0-9]*'
        ORDER BY CAST(invoice_number AS INTEGER) DESC
        LIMIT 1
        """
    ).fetchone()
    if row:
        highest = _parse_invoice_number(row["invoice_number"])
        if highest is not None and highest >= counter:
            counter = highest + 1
    return counter


def _suggest_invoice_number(conn: sqlite3.Connection) -> str:
    return _format_invoice_number_value(_compute_next_invoice_number(conn))


def _reserve_invoice_number(conn: sqlite3.Connection) -> str:
    next_value = _compute_next_invoice_number(conn)
    _set_invoice_counter(conn, next_value + 1)
    return _format_invoice_number_value(next_value)


def _ensure_counter_after_use(conn: sqlite3.Connection, used_number: Optional[int]) -> None:
    if used_number is None:
        return
    current = _get_invoice_counter(conn)
    desired = used_number + 1
    if desired > current:
        _set_invoice_counter(conn, desired)


# ---- Invoice file storage ------------------------------------------------
def _invoice_target_path(
    invoice_number: str,
    case_year: Optional[str],
    case_month: Optional[str],
    case_name: Optional[str],
) -> tuple[Path, Optional[Path]]:
    if FS_ROOT is None:
        raise InvoiceStorageError("File storage root is not configured.")

    main_invoices_dir = FS_ROOT / "Invoices"
    main_invoices_dir.mkdir(parents=True, exist_ok=True)

    case_year = (case_year or "").strip()
    case_month = (case_month or "").strip()
    case_name = (case_name or "").strip()

    case_invoices_dir: Optional[Path] = None
    if case_year and case_month and case_name:
        try:
            base_dir = _safe_path(FS_ROOT / case_year / case_month / case_name, FS_ROOT)
        except ValueError:
            raise InvoiceStorageError("Invalid case path.")
        if not base_dir.exists():
            raise InvoiceStorageError("Case directory not found on disk.")
        case_invoices_dir = base_dir / "Invoices"
        case_invoices_dir.mkdir(parents=True, exist_ok=True)
    else:
        case_invoices_dir = None

    safe_number = re.sub(r"[^a-zA-Z0-9_-]", "_", invoice_number).strip("_") or "invoice"
    base_filename = f"Invoice_{safe_number}"

    def choose_filename() -> str:
        attempt = 0
        while True:
            if attempt == 0:
                candidate = f"{base_filename}.pdf"
            elif attempt == 1:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                candidate = f"{base_filename}_{ts}.pdf"
            else:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                candidate = f"{base_filename}_{ts}_{secrets.token_hex(2)}.pdf"
            primary_exists = (main_invoices_dir / candidate).exists()
            case_exists = bool(case_invoices_dir and (case_invoices_dir / candidate).exists())
            if not primary_exists and not case_exists:
                return candidate
            attempt += 1

    final_filename = choose_filename()
    primary_path = main_invoices_dir / final_filename
    case_path = case_invoices_dir / final_filename if case_invoices_dir else None
    return primary_path, case_path


def _write_invoice_pdf(path: Path, pdf_bytes: bytes) -> None:
    """Write a PDF in one step, so a failure never leaves half a file."""
    spare = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        spare.write_bytes(pdf_bytes)
        os.replace(spare, path)
    except OSError as exc:
        with suppress(OSError):
            spare.unlink()
        log.error("Unable to write invoice PDF: %s", exc, exc_info=True)
        raise InvoiceStorageError("Unable to write the PDF to storage.") from exc


def _invoice_case_dir(row) -> Optional[Path]:
    """The invoice's case folder, or None when it has none or it is gone."""
    if not (FS_ROOT and row["case_year"] and row["case_month"] and row["case_name"]):
        return None
    try:
        path = _safe_path(FS_ROOT / row["case_year"] / row["case_month"] / row["case_name"], FS_ROOT)
    except ValueError:
        return None
    return path if path.is_dir() else None


def _save_invoice_file(conn: sqlite3.Connection, invoice_id: int, before=None) -> bytes:
    """(Re)draw an invoice and put it on disk; returns the PDF.

    An edited invoice is drawn again.  The file on disk is replaced
    only if it is still exactly what was last written: one that someone changed
    by hand, or that predates 4.11, is left alone and the new one goes beside
    it.  *before* is the row as it was, when the edit may have moved the case.
    """
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    data = inv.load_payload(row)
    pdf_bytes = _render_invoice(data)
    written = inv.load_payload(before or row).get("file_sha")
    before = before or row

    def ours(path: Optional[Path]) -> bool:
        try:
            return bool(written and path and path.is_file()
                        and hashlib.sha256(path.read_bytes()).hexdigest() == written)
        except OSError:
            return False

    if FS_ROOT is None:
        raise InvoiceStorageError("File storage root is not configured.")
    old_name = Path(row["file_path"]).name if row["file_path"] else ""
    old_main = FS_ROOT / "Invoices" / old_name if old_name else None
    old_case_dir, case_dir_now = _invoice_case_dir(before), _invoice_case_dir(row)
    old_copy = old_case_dir / "Invoices" / old_name if old_case_dir and old_name else None
    new_copy = case_dir_now / "Invoices" / old_name if case_dir_now and old_name else None

    if ours(old_main) and (new_copy is None or not new_copy.exists() or ours(new_copy)):
        main, copy = old_main, new_copy
        if copy:
            copy.parent.mkdir(parents=True, exist_ok=True)
    else:
        where = (row["case_year"], row["case_month"], row["case_name"]) if case_dir_now else (None, None, None)
        main, copy = _invoice_target_path(row["invoice_number"], *where)
        g.invoice_files += [path for path in (main, copy) if path]
    stale = old_copy if old_copy and old_copy != copy and ours(old_copy) else None

    for path in filter(None, (main, copy)):
        _write_invoice_pdf(path, pdf_bytes)
    if stale:
        with suppress(OSError):
            stale.unlink()
    data["file_sha"] = hashlib.sha256(pdf_bytes).hexdigest()
    conn.execute("UPDATE invoices SET file_path = ?, payload_json = ? WHERE id = ?",
                 (main.relative_to(FS_ROOT).as_posix(), json.dumps(data, ensure_ascii=False), invoice_id))
    return pdf_bytes


def _invoice_case(payload: Dict[str, Any]) -> tuple[str, str, str]:
    """The (year, month, case) chosen on the form; all three or none."""
    parts = tuple(str(payload.get(k) or "").strip() for k in ("case_year", "case_month", "case_name"))
    if not all(parts):
        return ("", "", "")
    if any(p in {'.', '..'} or '/' in p or '\\' in p for p in parts):
        raise ValueError("Invalid case.")
    if not _safe_path(FS_ROOT.joinpath(*parts), FS_ROOT).is_dir():
        raise ValueError("That case folder was not found.")
    return parts


def _invoice_write(action):
    """Run *action(conn)* in one transaction, turning failures into JSON."""
    conn = get_app_db()
    g.invoice_files = []        # new files, taken back if the entry is not saved
    try:
        with conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            response = action(conn)
        g.invoice_files = []
        return response
    except InvoiceNumberConflict:
        return jsonify({"ok": False, "msg": "Invoice number already exists."}), 409
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    except InvoiceStorageError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 500
    except LookupError:
        return jsonify({"ok": False, "msg": "Invoice not found."}), 404
    except Exception:
        log.exception("Invoice could not be saved")
        return jsonify({"ok": False, "msg": "The invoice could not be saved."}), 500
    finally:
        for path in g.invoice_files:
            with suppress(OSError):
                path.unlink()


def _invoice_row(conn: sqlite3.Connection, invoice_id: int):
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not row:
        raise LookupError(invoice_id)
    return row


def _invoice_json(row) -> Dict[str, Any]:
    """Everything the Manage Invoices list and the edit form need."""
    made_here = '"signatory"' in (row["payload_json"] or "")      # False before 4.11
    data = inv.load_payload(row)
    code = inv.currency_code(data["currency"])
    return {
        "id": row["id"], "number": row["invoice_number"], "invoice_date": data.get("invoice_date") or "",
        "file": Path(row["file_path"]).name, "older": not made_here,
        "case_year": row["case_year"] or "", "case_month": row["case_month"] or "", "case_name": row["case_name"] or "",
        "total_text": f"{code} {inv.money(inv.total_of(data), code)}",
        **{k: data.get(k) for k in ("signatory", "client", "items", "currency", "payment", "notes", "letterhead_id")},
    }


# ---- GET /invoice — New Invoice and Manage Invoices ------------------------
@app.route("/invoice", methods=["GET"])
@require_login
def invoice_form():
    case = {k: (request.args.get(k) or "").strip() for k in ("year", "month", "case")}
    return render_template("invoice.html", case_context=case if all(case.values()) else None)


# ---- POST /invoice/save — create an invoice, store it, return the PDF ------
@app.post("/invoice/save")
@require_login
def invoice_save():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "msg": "Invalid invoice payload."}), 400
    if FS_ROOT is None:
        return jsonify({"ok": False, "msg": "File storage root is not configured."}), 500
    user_id = g.current_user["id"]

    def create(conn):
        data = inv.clean_invoice(payload)
        case = _invoice_case(payload)
        number = normalize_ws(str(payload.get("invoice_number") or ""))[:40]
        if number:
            if conn.execute("SELECT 1 FROM invoices WHERE invoice_number = ?", (number,)).fetchone():
                raise InvoiceNumberConflict
            _ensure_counter_after_use(conn, _parse_invoice_number(number))
        else:
            number = _reserve_invoice_number(conn)
        data.update(invoice_number=number, case_year=case[0], case_month=case[1], case_name=case[2])
        invoice_id = conn.execute(
            "INSERT INTO invoices (invoice_number, case_year, case_month, case_name, file_path, payload_json,"
            " generated_by) VALUES (?, ?, ?, ?, '', ?, ?)",
            (number, case[0] or None, case[1] or None, case[2] or None,
             json.dumps(data, ensure_ascii=False), user_id)).lastrowid
        pdf_bytes = _save_invoice_file(conn, invoice_id)
        path = _invoice_row(conn, invoice_id)["file_path"]
        response = send_file(BytesIO(pdf_bytes), mimetype="application/pdf", as_attachment=True,
                             download_name=Path(path).name)
        response.headers["X-Invoice-Id"] = str(invoice_id)
        return response

    return _invoice_write(create)


# ---- Manage Invoices -------------------------------------------------------
@app.get("/api/invoices")
@require_login_api
def api_invoices():
    """Every invoice, newest first, with the choices the form offers."""
    rows = [_invoice_json(r) for r in get_app_db().execute("SELECT * FROM invoices ORDER BY id DESC")]

    def known(kind: str) -> list:
        """People from earlier invoices, latest details first, one per name."""
        seen: Dict[str, Dict[str, str]] = {}
        for r in rows:
            if not r["older"]:
                seen.setdefault(r[kind]["name"].casefold(), r[kind])
        return sorted(seen.values(), key=lambda p: p["name"].casefold())

    return jsonify({
        "ok": True, "invoices": rows, "currency": inv.CURRENCY,
        "modes": [{"name": name, "fields": [{"key": k, "label": label} for k, label in fields]}
                  for name, fields in inv.MODES.items()],
        "signatories": known("signatory"), "clients": known("client"),
    })


@app.post("/api/invoices/<int:invoice_id>")
@require_login_api
def api_invoice_update(invoice_id: int):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "msg": "Invalid invoice payload."}), 400

    def update(conn):
        row = _invoice_row(conn, invoice_id)
        data = inv.clean_invoice(payload)
        case = _invoice_case(payload)
        data.update(invoice_number=row["invoice_number"], case_year=case[0], case_month=case[1], case_name=case[2])
        conn.execute(
            "UPDATE invoices SET payload_json = ?, case_year = ?, case_month = ?, case_name = ? WHERE id = ?",
            (json.dumps(data, ensure_ascii=False), case[0] or None, case[1] or None, case[2] or None, invoice_id))
        _save_invoice_file(conn, invoice_id, before=row)
        return jsonify({"ok": True})

    return _invoice_write(update)


@app.get("/api/invoices/<int:invoice_id>/pdf")
@require_login_api
def api_invoice_pdf(invoice_id: int):
    """The stored PDF, or a fresh drawing if the file is no longer there."""
    row = get_app_db().execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Invoice not found."}), 404
    path = None
    if FS_ROOT and row["file_path"]:
        with suppress(ValueError):
            path = _safe_path(FS_ROOT / row["file_path"], FS_ROOT)
    source = path if path and path.is_file() else BytesIO(_render_invoice(inv.load_payload(row)))
    return send_file(source, mimetype="application/pdf", as_attachment=request.args.get("download") == "1",
                     download_name=Path(row["file_path"]).name or f"Invoice_{invoice_id}.pdf")


# ---- GET /api/invoices/next-number — suggest next sequential number ------
@app.get("/api/invoices/next-number")
@require_login_api
def api_invoice_next_number():
    conn = get_app_db()
    try:
        suggestion = _suggest_invoice_number(conn)
    except Exception as exc:  # pragma: no cover - defensive
        log.error("Unable to determine next invoice number: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Unable to determine the next invoice number."}), 500
    return jsonify({"ok": True, "invoice_number": suggestion})


# ════════════════════════════════════════════════════════════════════
# LETTERHEADS
# ════════════════════════════════════════════════════════════════════
#
# Admin-uploaded A4 letterheads (PNG/JPG image or PDF) stamped behind
# every page of generated invoices and certificates.  Stored in
# FS_ROOT/Letterheads/.
#
# Routes: /api/letterheads, /api/letterheads/upload,
#         /api/letterheads/<id>, /api/letterheads/<id>/image
# ════════════════════════════════════════════════════════════════════

_LETTERHEAD_EXTENSIONS = {"png", "jpg", "jpeg", "pdf"}
_LETTERHEAD_MAX_BYTES = 5 * 1024 * 1024  # 5 MB


def _letterhead_kind(filename: str) -> str:
    """Return 'pdf' for PDF letterheads, otherwise 'image'."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return "pdf" if ext == "pdf" else "image"


def _letterheads_dir() -> Path:
    """Return (and lazily create) the FS_ROOT/Letterheads directory."""
    d = FS_ROOT / "Letterheads"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- Thumbnail rendering (shared by letterheads + vakalatnamas) ----------
# Letterhead images, letterhead PDFs and Vakalatnama PDFs are all A4 sized.
# We render a small PNG preview (cached on disk) so the UI can show an
# actual thumbnail instead of a generic file-type icon.

_THUMB_WIDTH = 1240  # px (A4 @ ~150 DPI); height follows the source aspect ratio


def _render_pdf_first_page_png(pdf_path: Path, dest: Path, width: int = _THUMB_WIDTH) -> bool:
    """Render the first page of a PDF to *dest* (PNG) via poppler's pdftoppm.

    Returns True on success.  Degrades gracefully (returns False) when
    poppler is unavailable or rendering fails.
    """
    import subprocess

    exe = shutil.which("pdftoppm")
    if not exe:
        return False
    # With -singlefile, pdftoppm writes "<prefix>.png"; pass the dest path
    # without its .png suffix as the prefix so output lands exactly on dest.
    prefix = dest.with_suffix("")
    try:
        subprocess.run(
            [
                exe, "-png", "-singlefile",
                "-f", "1", "-l", "1",
                "-scale-to-x", str(width), "-scale-to-y", "-1",
                str(pdf_path), str(prefix),
            ],
            check=True, timeout=30,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        return False
    return dest.exists()


def _render_image_thumbnail(img_path: Path, dest: Path, width: int = _THUMB_WIDTH) -> bool:
    """Resize a raster image down to *width* px and save as PNG at *dest*."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return False
    try:
        with Image.open(img_path, formats=case_files.PICTURES) as im:
            im.draft("RGB", (width * 2, width * 2))         # a large photo is not unpacked whole
            im = ImageOps.exif_transpose(im).convert("RGB")          # a phone held sideways
            if im.width > width:
                ratio = width / float(im.width)
                height = max(1, int(im.height * ratio))
                im = im.resize((width, height), Image.LANCZOS)
            im.save(str(dest), "PNG")
        return dest.exists()
    except Exception:
        return False


def _get_or_create_thumbnail(source_path: Path, thumbs_dir: Path,
                             item_id: int, kind: str,
                             width: int = _THUMB_WIDTH) -> Optional[Path]:
    """Return a cached PNG thumbnail for *source_path*, generating it if
    missing or stale.  *kind* is 'pdf' or 'image'.  Returns None if the
    thumbnail could not be produced.

    The render width is encoded in the cache filename so changing the
    target resolution automatically invalidates older, lower-res caches.
    """
    try:
        thumbs_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    dest = thumbs_dir / f"{item_id}_w{width}.png"
    try:
        if dest.exists() and dest.stat().st_mtime >= source_path.stat().st_mtime:
            return dest
    except OSError:
        pass
    ok = (_render_pdf_first_page_png(source_path, dest, width)
          if kind == "pdf"
          else _render_image_thumbnail(source_path, dest, width))
    return dest if ok and dest.exists() else None


def _purge_cached_thumbnails(thumbs_dir: Path, item_id: int) -> None:
    """Delete every cached thumbnail variant for *item_id* (any width,
    plus the legacy un-suffixed name)."""
    if not thumbs_dir.exists():
        return
    for p in thumbs_dir.glob(f"{item_id}_w*.png"):
        try:
            p.unlink()
        except OSError:
            pass
    legacy = thumbs_dir / f"{item_id}.png"
    if legacy.exists():
        try:
            legacy.unlink()
        except OSError:
            pass


# A4 page height in millimetres — used to convert letterhead pixel bands to mm.
_A4_HEIGHT_MM = 297.0
# Brightness (0-255) below which a pixel counts as letterhead "content" rather
# than blank paper. ~235 tolerates slightly off-white scans / backgrounds.
_LH_CONTENT_THRESHOLD = 235
# Legal-notice proforma geometry (mm). Single source of truth shared by the PDF
# generator and the on-page margin guidance so the two can never drift apart.
_LN_BAND_GAP_MM = 6.0       # gap between the letterhead header and the proforma
_LN_BAND_HEIGHT_MM = 40.0   # legacy fixed height; see _ln_band_height_mm()

# The proforma block is set in Times New Roman at one of three sizes. Leading
# is 4/3 of the point size, matching the 12pt/16pt pairing the block has always
# used, so changing size scales the block instead of crowding it.
_LN_FONT_SIZES = (10, 12, 14)
_LN_DEFAULT_FONT_SIZE = 12
_LN_LEADING_FACTOR = 4.0 / 3.0
_LN_BAND_PAD_MM = 6.0       # breathing room under the last recipient line
# Added to the *advice* only, never to the geometry: landing text exactly
# on the computed boundary looks cramped, so the recommendation sits a
# whisker below it.
_LN_FIRST_PAGE_CLEARANCE_MM = 2.0

# Side margins for the proforma block only (recipient on the left, notice
# number and date on the right). Top and bottom are governed by the letterhead
# artwork and are deliberately untouched by this choice.
_LN_SIDE_MARGINS = {
    "normal":   {"label": "Normal",   "left_cm": 2.54, "right_cm": 2.54},
    "narrow":   {"label": "Narrow",   "left_cm": 1.27, "right_cm": 1.27},
    "moderate": {"label": "Moderate", "left_cm": 1.91, "right_cm": 1.91},
    "wide":     {"label": "Wide",     "left_cm": 5.08, "right_cm": 5.08},
}
_LN_DEFAULT_SIDE_MARGIN = "moderate"
_PT_PER_MM = 72.0 / 25.4


def _measure_letterhead_margins(letterhead_id, pad_mm: float = 2.0) -> Optional[Dict[str, float]]:
    """Measure how far a letterhead's printed header and footer extend into the page.

    The letterhead is stamped stretched to fill the whole A4 sheet
    (``preserveAspectRatio=False``), so the margins a user must leave are
    governed entirely by where the artwork sits inside the image — *not* by any
    fixed constant. We render the letterhead to a full-page PNG (reusing the
    thumbnail cache), find the bottom edge of the top (header) band and the top
    edge of the bottom (footer) band, and convert those pixel rows to mm of A4
    height.

    Returns millimetre measurements, or ``None`` when the letterhead cannot be
    measured (none selected, blank, or rendering unavailable)::

        {"header_mm", "footer_mm", "top_margin_mm", "bottom_margin_mm"}

    ``top_margin_mm`` / ``bottom_margin_mm`` include a small safety pad so text
    set exactly at the recommended margin still clears the artwork.
    """
    path = _resolve_letterhead_path(letterhead_id)
    if not path:
        return None
    try:
        lid = int(letterhead_id)
    except (TypeError, ValueError):
        return None

    kind = "pdf" if path.suffix.lower() == ".pdf" else "image"
    thumb = _get_or_create_thumbnail(path, _letterheads_dir() / ".thumbs", lid, kind)
    if not thumb:
        return None

    try:
        from PIL import Image
    except ImportError:
        return None

    try:
        with Image.open(thumb) as im:
            im = im.convert("L")
            W, H = im.size
            if H < 10 or W < 1:
                return None
            px = im.load()

            def _row_has_content(y: int) -> bool:
                for x in range(0, W, 3):          # sample every 3rd column for speed
                    if px[x, y] < _LH_CONTENT_THRESHOLD:
                        return True
                return False

            content_rows = [y for y in range(H) if _row_has_content(y)]
    except Exception:
        return None

    if not content_rows:
        return None

    mm_per_px = _A4_HEIGHT_MM / H
    half = H * 0.5
    top_rows = [y for y in content_rows if y < half]
    bot_rows = [y for y in content_rows if y >= half]

    header_mm = ((max(top_rows) + 1) * mm_per_px) if top_rows else 0.0
    footer_mm = ((H - min(bot_rows)) * mm_per_px) if bot_rows else 0.0

    return {
        "header_mm": round(header_mm, 1),
        "footer_mm": round(footer_mm, 1),
        "top_margin_mm": round(header_mm + pad_mm, 1),
        "bottom_margin_mm": round(footer_mm + pad_mm, 1),
    }


# A4 at 72 dpi, with a tolerance that absorbs the rounding Word and
# LibreOffice apply when they export (they land within a point or two).
_A4_PT = (595.276, 841.890)
_A4_TOLERANCE_PT = 6.0


def _assert_a4(page_w: float, page_h: float, what: str = "The notice") -> None:
    """Raise ValueError unless the page is A4 portrait within tolerance.

    The letterhead is measured against A4 and stamped at its native size, so
    anything else puts the artwork off the top edge and drags the recipient
    block with it.  Refusing here gives the user an actionable message instead
    of a silently cut-off document.  *what* names it in that message.
    """
    exp_w, exp_h = _A4_PT
    if (abs(page_w - exp_w) <= _A4_TOLERANCE_PT
            and abs(page_h - exp_h) <= _A4_TOLERANCE_PT):
        return
    got = f"{page_w / _PT_PER_MM:.0f} x {page_h / _PT_PER_MM:.0f} mm"
    if abs(page_w - exp_h) <= _A4_TOLERANCE_PT and abs(page_h - exp_w) <= _A4_TOLERANCE_PT:
        raise ValueError(
            f"{what} is in landscape. Export it as A4 portrait (210 x 297 mm) "
            "and upload again."
        )
    raise ValueError(
        f"{what} must be A4 portrait (210 x 297 mm); it is {got}. "
        "In Word set Layout \u2192 Size \u2192 A4 before exporting."
    )


def _a4_document(pdf_bytes: bytes) -> bytes:
    """Return the PDF ready for a letterhead, or raise ValueError.

    Every page must be A4 portrait as it is *seen*.  A scanner often stores the
    page sideways with a "turn it" flag; the letterhead would then be printed
    sideways too, so the turn is applied to the page itself first.
    """
    from pypdf import PdfReader, PdfWriter

    try:
        reader = PdfReader(BytesIO(pdf_bytes))
        count = len(reader.pages)
    except Exception as exc:
        raise ValueError("The PDF could not be read. It may be damaged or password protected.") from exc
    if not count:
        raise ValueError("The uploaded PDF has no pages.")

    turned = False
    for number, page in enumerate(reader.pages, start=1):
        w, h = float(page.mediabox.width), float(page.mediabox.height)
        if page.rotation % 180:
            w, h = h, w
        _assert_a4(w, h, "The document" if count == 1 else f"Page {number}")
        turned = turned or bool(page.rotation % 360)
    if not turned:
        return pdf_bytes

    writer = PdfWriter(clone_from=reader)
    for page in writer.pages:
        if page.rotation % 360:
            page.transfer_rotation_to_content()
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _ln_font_size(value: Any) -> int:
    """Coerce a requested proforma font size to one of the allowed sizes."""
    try:
        size = int(float(value))
    except (TypeError, ValueError):
        return _LN_DEFAULT_FONT_SIZE
    return size if size in _LN_FONT_SIZES else _LN_DEFAULT_FONT_SIZE


def _ln_side_margin_key(value: Any) -> str:
    """Coerce a requested side-margin preset to a known key."""
    key = (str(value or "")).strip().lower()
    return key if key in _LN_SIDE_MARGINS else _LN_DEFAULT_SIDE_MARGIN


def _ln_side_margin(value: Any) -> Dict[str, float]:
    """Resolve a side-margin preset key to its measurements."""
    return _LN_SIDE_MARGINS[_ln_side_margin_key(value)]


def _ln_block_html(notice: Dict[str, Any]) -> Tuple[str, str]:
    """The left (recipient) and right (number/date) paragraph markup."""
    left = "<br/>".join(_legal_notice_recipient_lines(notice))
    right_lines = []
    num = (notice.get("notice_number") or "").strip()
    date = (notice.get("notice_date") or "").strip()
    if num:
        right_lines.append(f"<b>Notice No:</b> {safe_text(num)}")
    if date:
        right_lines.append(f"<b>Date:</b> {safe_text(date)}")
    return left, ("<br/>".join(right_lines) if right_lines else "&nbsp;")


def _ln_band_height_mm(notice: Optional[Dict[str, Any]] = None,
                       font_size: int = _LN_DEFAULT_FONT_SIZE,
                       side_margin: Any = _LN_DEFAULT_SIDE_MARGIN) -> float:
    """Height the proforma block needs, in mm — measured, not estimated.

    The block is laid out at the real column widths for the chosen side
    margins and font size, and the taller of the two columns wins.  This has
    to be exact: ReportLab's ``Frame.addFromList`` silently drops a paragraph
    that does not fit, so a block one line too short loses the entire
    recipient address without any error.  Wide margins wrap the text onto more
    lines, which is precisely when an estimate would be wrong.
    """
    notice = notice or {}
    font_size = _ln_font_size(font_size)
    sides = _ln_side_margin(side_margin)
    try:
        from reportlab.lib.units import mm as _mm
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import Paragraph
    except ImportError:
        lines = max(len(_legal_notice_recipient_lines(notice)), 2)
        return (lines * font_size * _LN_LEADING_FACTOR) / _PT_PER_MM + _LN_BAND_PAD_MM

    page_w = _A4_PT[0]
    content_w = page_w - (sides["left_cm"] + sides["right_cm"]) * 10 * _mm
    left_w = content_w * 0.62
    right_w = content_w - left_w

    style = ParagraphStyle(
        "LNMeasure", parent=getSampleStyleSheet()["Normal"],
        fontName=_register_times_new_roman(),
        fontSize=font_size, leading=font_size * _LN_LEADING_FACTOR,
    )
    left_html, right_html = _ln_block_html(notice)
    # A generous availHeight: we want the natural wrapped height, not a clip.
    _, left_h = Paragraph(left_html, style).wrap(max(left_w - 6, 1), 10_000)
    _, right_h = Paragraph(right_html, style).wrap(max(right_w - 6, 1), 10_000)
    return max(left_h, right_h) / _PT_PER_MM + _LN_BAND_PAD_MM


def _letterhead_margin_guidance(letterhead_id) -> Optional[Dict[str, float]]:
    """Display-ready margin recommendations (cm, rounded *up* to 0.1 cm) for a
    letterhead, derived from its measured artwork. Returns None when the
    letterhead is not measurable (none selected / blank / render unavailable).

    - ``top_cm``        : every-page top margin needed to clear the header band
    - ``bottom_cm``     : every-page bottom margin needed to clear the footer
    - ``first_page_cm`` : page-1 top margin (header + proforma block)
    """
    m = _measure_letterhead_margins(letterhead_id)
    if not m:
        return None
    import math

    def _ceil_cm(mm: float) -> float:
        return math.ceil(mm) / 10.0  # round up to the next 0.1 cm (never under)

    band_mm = _ln_band_height_mm(None, _LN_DEFAULT_FONT_SIZE, _LN_DEFAULT_SIDE_MARGIN)
    first_mm = (m["top_margin_mm"] + _LN_BAND_GAP_MM + band_mm
                + _LN_FIRST_PAGE_CLEARANCE_MM)
    return {
        "top_cm": _ceil_cm(m["top_margin_mm"]),
        "bottom_cm": _ceil_cm(m["bottom_margin_mm"]),
        "first_page_cm": _ceil_cm(first_mm),
        # Raw millimetres plus the block's own metrics, so the form can
        # recompute the first-page margin as the user changes font size or
        # adds an organisation line, without a round trip per keystroke.
        "top_margin_mm": m["top_margin_mm"],
        "bottom_margin_mm": m["bottom_margin_mm"],
        "band_gap_mm": _LN_BAND_GAP_MM,
        "band_pad_mm": _LN_BAND_PAD_MM,
        "leading_factor": _LN_LEADING_FACTOR,
        "pt_per_mm": _PT_PER_MM,
    }


@app.get("/api/letterheads")
@require_login_api
def api_letterheads():
    """Return all uploaded letterheads as JSON."""
    conn = get_app_db()
    rows = conn.execute(
        "SELECT id, label, filename, created_at FROM letterheads ORDER BY created_at DESC"
    ).fetchall()
    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "label": r["label"],
            "filename": r["filename"],
            "kind": _letterhead_kind(r["filename"]),
            "image_url": url_for("api_letterhead_image", lid=r["id"]),
            "thumbnail_url": url_for("api_letterhead_thumbnail", lid=r["id"], v=_THUMB_WIDTH),
            "created_at": r["created_at"],
            "margins": _letterhead_margin_guidance(r["id"]),
        })
    return jsonify({"ok": True, "letterheads": items})


@app.get("/api/letterheads/<int:lid>/page-numbers")
@require_login_api
def api_letterhead_page_numbers(lid: int):
    """Bottom margin (cm) with page numbers on, and which positions are taken."""
    import math
    need = _page_number_bottom_margin(_measure_letterhead_margins(lid))
    return jsonify({
        "ok": True,
        "bottom_cm": math.ceil(need) / 10.0 if need else None,
        "taken": [p for p in _PAGE_NUMBER_POSITIONS if _page_number_covers_artwork(lid, p)],
    })


@app.post("/api/letterheads/upload")
@require_admin_api
def api_letterheads_upload():
    """Upload a new letterhead image (admin only)."""
    if not FS_ROOT:
        return jsonify({"ok": False, "msg": "Storage not configured."}), 400

    label = normalize_ws(request.form.get("label") or "")
    if not label:
        return jsonify({"ok": False, "msg": "Label is required."}), 400

    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "No file provided."}), 400

    ext = (f.filename.rsplit(".", 1)[1].lower()) if "." in f.filename else ""
    if ext not in _LETTERHEAD_EXTENSIONS:
        return jsonify({"ok": False, "msg": f"Only PNG/JPG images or PDF files are allowed (got .{ext})."}), 400

    # Magic byte validation
    sigs = _MAGIC_SIGNATURES.get(ext, [])
    if sigs:
        header = f.stream.read(8)
        f.stream.seek(0)
        if not any(header.startswith(sig) for sig in sigs):
            return jsonify({"ok": False, "msg": "File content does not match its extension."}), 400

    # Size check
    f.stream.seek(0, 2)
    size = f.stream.tell()
    f.stream.seek(0)
    if size > _LETTERHEAD_MAX_BYTES:
        return jsonify({"ok": False, "msg": "File too large (max 5 MB)."}), 400

    import uuid as _uuid
    safe_name = _sanitize_filename_fragment(Path(f.filename).stem) or "letterhead"
    disk_name = f"{_uuid.uuid4().hex[:12]}_{safe_name}.{ext}"
    dest = _letterheads_dir() / disk_name
    try:
        _safe_path(dest, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid filename."}), 400

    f.save(str(dest))

    conn = get_app_db()
    user_id = g.current_user.id if g.current_user else None
    conn.execute(
        "INSERT INTO letterheads(label, filename, uploaded_by) VALUES(?, ?, ?)",
        (label, disk_name, user_id),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM letterheads WHERE filename = ?", (disk_name,)
    ).fetchone()

    return jsonify({"ok": True, "id": row["id"], "label": label})


@app.delete("/api/letterheads/<int:lid>")
@require_admin_api
def api_letterhead_delete(lid: int):
    """Delete a letterhead image (admin only)."""
    conn = get_app_db()
    row = conn.execute("SELECT filename FROM letterheads WHERE id = ?", (lid,)).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Letterhead not found."}), 404

    disk_path = _letterheads_dir() / row["filename"]
    if disk_path.exists():
        disk_path.unlink()
    _purge_cached_thumbnails(_letterheads_dir() / ".thumbs", lid)
    conn.execute("DELETE FROM letterheads WHERE id = ?", (lid,))
    conn.commit()
    return jsonify({"ok": True})


@app.get("/api/letterheads/<int:lid>/image")
@require_login
def api_letterhead_image(lid: int):
    """Serve a letterhead image file."""
    conn = get_app_db()
    row = conn.execute("SELECT filename FROM letterheads WHERE id = ?", (lid,)).fetchone()
    if not row:
        return "Not found", 404

    disk_path = _letterheads_dir() / row["filename"]
    if not disk_path.exists():
        return "Not found", 404

    return send_file(str(disk_path))


@app.get("/api/letterheads/<int:lid>/thumbnail")
@require_login
def api_letterhead_thumbnail(lid: int):
    """Serve an A4 PNG preview of a letterhead (image or PDF)."""
    conn = get_app_db()
    row = conn.execute("SELECT filename FROM letterheads WHERE id = ?", (lid,)).fetchone()
    if not row:
        return "Not found", 404

    disk_path = _letterheads_dir() / row["filename"]
    if not disk_path.exists():
        return "Not found", 404

    kind = _letterhead_kind(row["filename"])
    thumb = _get_or_create_thumbnail(
        disk_path, _letterheads_dir() / ".thumbs", lid, kind
    )
    if thumb is None:
        # Fall back to the original image for raster letterheads; PDFs that
        # cannot be rendered get a 404 so the UI shows its icon fallback.
        if kind != "pdf":
            return send_file(str(disk_path))
        return "Not found", 404
    resp = send_file(str(thumb), mimetype="image/png")
    # URL is versioned by render width, so the bytes for a given URL never
    # change — cache aggressively (a width change yields a fresh URL).
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return resp


def _resolve_letterhead_path(letterhead_id) -> Optional[Path]:
    """Look up a letterhead by ID and return its disk path, or None."""
    if not letterhead_id:
        return None
    try:
        lid = int(letterhead_id)
    except (TypeError, ValueError):
        return None
    conn = get_app_db()
    row = conn.execute("SELECT filename FROM letterheads WHERE id = ?", (lid,)).fetchone()
    if not row:
        return None
    p = _letterheads_dir() / row["filename"]
    return p if p.exists() else None


def _apply_letterhead_to_pdf(content_buffer: BytesIO, letterhead_path: Optional[Path]) -> BytesIO:
    """Stamp an A4 letterhead behind *every* page of a generated PDF.

    The letterhead may be a raster image (PNG/JPG) or a PDF; its first
    page (or the single image, scaled to fill A4) is placed underneath
    each content page so multi-page invoices and certificates keep the
    letterhead — and the reserved margins — on all pages.

    Returns a new BytesIO with the merged document.  If *letterhead_path*
    is None, or anything goes wrong, the original content buffer is
    returned unchanged (graceful fallback to a blank-header document).
    """
    if not letterhead_path:
        content_buffer.seek(0)
        return content_buffer

    try:
        from pypdf import PdfReader, PdfWriter
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas as _rl_canvas
    except ImportError:
        content_buffer.seek(0)
        return content_buffer

    try:
        ext = letterhead_path.suffix.lower().lstrip(".")
        if ext == "pdf":
            lh_reader = PdfReader(str(letterhead_path))
            if not lh_reader.pages:
                content_buffer.seek(0)
                return content_buffer
            lh_template = lh_reader.pages[0]
        else:
            # Render the image onto a full A4 page so it becomes the background.
            page_w, page_h = A4
            img_buf = BytesIO()
            c = _rl_canvas.Canvas(img_buf, pagesize=A4)
            c.drawImage(
                str(letterhead_path), 0, 0,
                width=page_w, height=page_h,
                preserveAspectRatio=False, mask="auto",
            )
            c.showPage()
            c.save()
            img_buf.seek(0)
            lh_template = PdfReader(img_buf).pages[0]

        # Clone the content into the writer first so every page is attached
        # to the writer before merging (the reliable, non-deprecated path),
        # then stamp the letterhead underneath each page (over=False).
        content_buffer.seek(0)
        writer = PdfWriter(clone_from=content_buffer)
        for page in writer.pages:
            page.merge_page(lh_template, over=False)

        out = BytesIO()
        writer.write(out)
        out.seek(0)
        return out
    except Exception:
        content_buffer.seek(0)
        return content_buffer


# ---- Page numbers ("Page 1 of 3") ----------------------------------------
# Optional, for documents put on a letterhead.  The positions are fixed and the
# same on every letterhead: left and right sit on the Moderate side margins and
# centre is the middle of the page, all at one height inside the footer.  The
# letterhead's artwork never moves them; it is only looked at to warn when a
# position already has something printed there.
_PAGE_NUMBER_POSITIONS = ("center", "left", "right")
_PN_FONT_PT = 10
_PN_TEXT_MM = 3.6        # height one line of 10 pt figures occupies
_PN_GAP_MM = 1.5         # air between the number and the document's text
_PN_SIDE_MM = 19.1       # left / right inset, the Moderate side margin
_PN_WIDTH_MM = 26.0      # room for "Page 100 of 100"
_PN_BASELINE_MM = 10.0   # height above the bottom edge of the page


def _page_number_position(value: Any) -> str:
    """Coerce a requested position to a known one; '' means no numbering."""
    key = str(value or "").strip().lower()
    return key if key in _PAGE_NUMBER_POSITIONS else ""


def _page_number_bottom_margin(measured: Optional[Dict[str, float]]) -> Optional[float]:
    """Bottom margin (mm) that clears both the footer and a page number."""
    if not measured:
        return None
    return max(measured["bottom_margin_mm"], _PN_BASELINE_MM + _PN_TEXT_MM + 2 * _PN_GAP_MM)


def _page_number_covers_artwork(letterhead_id, position: str) -> bool:
    """True when the letterhead already has something printed at *position*."""
    path = _resolve_letterhead_path(letterhead_id)
    if not path:
        return False
    kind = "pdf" if path.suffix.lower() == ".pdf" else "image"
    thumb = _get_or_create_thumbnail(path, _letterheads_dir() / ".thumbs", int(letterhead_id), kind)
    if not thumb:
        return False
    page_w_mm = _A4_PT[0] / _PT_PER_MM
    left = {"left": _PN_SIDE_MM,
            "center": (page_w_mm - _PN_WIDTH_MM) / 2,
            "right": page_w_mm - _PN_SIDE_MM - _PN_WIDTH_MM}[position]
    from PIL import Image
    with Image.open(thumb) as im:
        im = im.convert("L")
        across, down = im.width / page_w_mm, im.height / _A4_HEIGHT_MM
        spot = im.crop((int(left * across),
                        int(im.height - (_PN_BASELINE_MM + _PN_TEXT_MM) * down),
                        int((left + _PN_WIDTH_MM) * across),
                        int(im.height - _PN_BASELINE_MM * down)))
        return spot.getextrema()[0] < _LH_CONTENT_THRESHOLD


def _add_page_numbers(content: BytesIO, position: str) -> BytesIO:
    """Print "Page N of M" at the bottom of every page of *content*.

    A no-op when *position* is empty.  Unlike the letterhead merge this raises
    on failure: a document the user asked to have numbered must not come back
    quietly without numbers.
    """
    position = _page_number_position(position)
    if not position:
        content.seek(0)
        return content

    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas as _rl_canvas

    baseline = _PN_BASELINE_MM * _PT_PER_MM
    inset = _PN_SIDE_MM * _PT_PER_MM
    font = _register_times_new_roman()

    content.seek(0)
    writer = PdfWriter(clone_from=content)
    total = len(writer.pages)
    for page in writer.pages:
        if page.rotation:                    # number the page as it is read
            page.transfer_rotation_to_content()

    overlay = BytesIO()
    c = _rl_canvas.Canvas(overlay)
    for number, page in enumerate(writer.pages, 1):
        width, height = float(page.cropbox.width), float(page.cropbox.height)
        c.setPageSize((width, height))
        c.setFont(font, _PN_FONT_PT)
        label = f"Page {number} of {total}"
        if position == "left":
            c.drawString(inset, baseline, label)
        elif position == "right":
            c.drawRightString(width - inset, baseline, label)
        else:
            c.drawCentredString(width / 2, baseline, label)
        c.showPage()
    c.save()
    overlay.seek(0)

    for page, stamp in zip(writer.pages, PdfReader(overlay).pages):
        # Some exporters give pages an origin other than (0, 0).
        page.merge_translated_page(stamp, float(page.cropbox.left),
                                   float(page.cropbox.bottom), over=True)
    out = BytesIO()
    writer.write(out)
    out.seek(0)
    return out


# ════════════════════════════════════════════════════════════════════
# CERTIFICATES
# ════════════════════════════════════════════════════════════════════
#
# Internship certificate generator.  Works exactly like the Legal Notice
# generator: the user drafts the certificate body in their own editor,
# exports it to an A4 PDF and uploads it.  The backend stamps a centred
# "CERTIFICATE OF INTERNSHIP" title plus a single line (date on the left,
# certificate number on the right) on the first page, and merges the chosen
# letterhead behind every page.  The intern's name and dates live in the
# uploaded document itself.  Required margins are measured from the
# letterhead and shown on the page.
#
# Certificate numbers use NNN/intern/YYYY format, reset yearly.
# Storage: FS_ROOT/Certificates/<year>/<num>_<name>.pdf
#
# Routes: /certificate (form), /certificate/save,
#         /api/certificates/next-number, /api/certificates/margins
# ════════════════════════════════════════════════════════════════════

CERTIFICATE_SEQ_PAD = 3


class CertificateNumberConflict(Exception):
    """Raised when the chosen certificate number is already taken."""


class CertificateStorageError(Exception):
    """Raised when saving the certificate PDF to disk fails."""


def _certificate_year(cert_date: Optional[str] = None) -> str:
    """Return a 4-digit year from a DD-MM-YYYY / YYYY-MM-DD date, else this year."""
    raw = (cert_date or "").strip()
    if raw:
        parts = raw.split("-")
        if len(parts) == 3:
            if len(parts[2]) == 4:
                return parts[2]      # DD-MM-YYYY
            if len(parts[0]) == 4:
                return parts[0]      # YYYY-MM-DD
    from datetime import datetime as _dt
    return str(_dt.now().year)


def _format_certificate_number(seq: int, year: str) -> str:
    """Format a certificate number as ``NNN/intern/YYYY`` (3-digit, zero-padded)."""
    return f"{str(max(seq, 1)).zfill(CERTIFICATE_SEQ_PAD)}/intern/{year}"


def _next_certificate_seq(conn: sqlite3.Connection, year: str) -> int:
    """Next sequence number for *year*. Resets to 1 each calendar year."""
    suffix = f"/intern/{year}"
    rows = conn.execute("SELECT certificate_number FROM certificates").fetchall()
    max_seq = 0
    for r in rows:
        num = (r["certificate_number"] or "").strip()
        if num.endswith(suffix):
            lead = num.split("/", 1)[0]
            try:
                max_seq = max(max_seq, int(lead))
            except ValueError:
                pass
    return max_seq + 1


def _suggest_certificate_number(conn: sqlite3.Connection, year: Optional[str] = None) -> str:
    year = year or _certificate_year()
    return _format_certificate_number(_next_certificate_seq(conn, year), year)


def _reserve_certificate_number(conn: sqlite3.Connection, year: Optional[str] = None) -> str:
    year = year or _certificate_year()
    return _format_certificate_number(_next_certificate_seq(conn, year), year)


def _certificate_target_path(
    cert_data: Dict[str, Any],
) -> tuple[Path, Optional[Path]]:
    """Compute (pdf_save_path, cert_dir) for a certificate."""
    cert_number = cert_data.get("certificate_number") or "CERT-00000"
    cert_date = cert_data.get("certificate_date") or ""

    # Determine year from certificate date
    year_str = ""
    if cert_date:
        parts = cert_date.split("-")
        if len(parts) == 3 and len(parts[2]) == 4:
            year_str = parts[2]  # DD-MM-YYYY
        elif len(parts) == 3 and len(parts[0]) == 4:
            year_str = parts[0]  # YYYY-MM-DD
    if not year_str:
        from datetime import datetime as _dt
        year_str = str(_dt.now().year)

    cert_dir = FS_ROOT / "Certificates" / year_str
    try:
        _safe_path(cert_dir, FS_ROOT)
    except ValueError:
        raise CertificateStorageError("Invalid certificate path.")
    cert_dir.mkdir(parents=True, exist_ok=True)

    safe_num = _sanitize_filename_fragment(cert_number) or "cert"
    filename = f"{safe_num}.pdf"
    pdf_path = cert_dir / filename
    return pdf_path, cert_dir


def _insert_certificate_row(
    conn: sqlite3.Connection,
    cert_number: str,
    intern_name: str,
    file_path: str,
    payload_json: str,
    user_id: Optional[int],
) -> int:
    conn.execute(
        """
        INSERT INTO certificates(certificate_number, intern_name, file_path, payload_json, generated_by)
        VALUES(?, ?, ?, ?, ?)
        """,
        (cert_number, intern_name, file_path, payload_json, user_id),
    )
    conn.commit()
    row = conn.execute("SELECT last_insert_rowid() AS id").fetchone()
    return row["id"]


# ---- Certificate PDF generation (upload + stamp) ---------------------------
#
# The certificate works exactly like the Legal Notice generator: the user
# drafts the certificate body in their own editor, exports it to an A4 PDF and
# uploads it.  We stamp a proforma header band onto the first page (intern name
# and internship duration on the left, certificate number and date on the
# right) and merge the chosen letterhead behind every page.  The margins the
# user must leave are measured from the letterhead and shown on the page.
_CERT_TITLE_TEXT = "CERTIFICATE OF INTERNSHIP"  # auto-stamped centred heading
_CERT_TITLE_BAND_MM = 10.0   # vertical room reserved for the title line
_CERT_META_BAND_MM = 8.0     # vertical room for the single date / number line


def _certificate_margin_guidance(letterhead_id) -> Optional[Dict[str, float]]:
    """Display-ready margins (cm) for a certificate.

    Top and bottom margins are exactly the letterhead-measured clearances (no
    extra padding) so the page gives the maximum working room.  The first-page
    top margin additionally reserves room for the auto-stamped title plus the
    single date / certificate-number line.  Returns None when the letterhead is
    not measurable (none selected / blank / render unavailable).
    """
    m = _measure_letterhead_margins(letterhead_id)
    if not m:
        return None
    import math

    def _ceil_cm(mm_val: float) -> float:
        return math.ceil(mm_val) / 10.0  # round up to the next 0.1 cm (never under)

    first_mm = (
        m["top_margin_mm"] + _LN_BAND_GAP_MM
        + _CERT_TITLE_BAND_MM + _CERT_META_BAND_MM
    )
    return {
        "top_cm": _ceil_cm(m["top_margin_mm"]),
        "bottom_cm": _ceil_cm(m["bottom_margin_mm"]),
        "first_page_cm": _ceil_cm(first_mm),
    }


def generate_certificate_pdf(uploaded_bytes: bytes, cert: Dict[str, Any]) -> BytesIO:
    """Stamp an uploaded certificate PDF with a header block (page 1) + letterhead.

    Overlays — on the first page only:
      • a centred "CERTIFICATE OF INTERNSHIP" title
      • a single line below it: the date (left) and certificate number (right)
    The intern's name and internship dates live in the uploaded document itself.
    Then merges the selected letterhead behind every page.  Returns a BytesIO
    positioned at 0.  Mirrors :func:`generate_legal_notice_pdf`.
    """
    try:
        from pypdf import PdfReader, PdfWriter
        from reportlab.lib.units import mm
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.enums import TA_LEFT, TA_RIGHT
        from reportlab.platypus import Paragraph, Frame
        from reportlab.pdfgen import canvas as _rl_canvas
    except ImportError as exc:
        raise RuntimeError(
            "pypdf and ReportLab are required to process certificates."
        ) from exc

    try:
        reader = PdfReader(BytesIO(uploaded_bytes))
        page_count = len(reader.pages)
    except Exception as exc:
        raise ValueError("The uploaded file is not a readable PDF.") from exc
    if not page_count:
        raise ValueError("The uploaded PDF has no pages.")

    first_page = reader.pages[0]
    page_w = float(first_page.mediabox.width)
    page_h = float(first_page.mediabox.height)

    # ── Stamp geometry (points) ──
    # Reserve exactly as much top space as the letterhead's header actually
    # occupies (measured from the artwork) — no extra padding, so the page gives
    # the maximum working room.  Fall back to 38.1 mm — the same reserve legal
    # notices use — when no letterhead is measurable (None/blank, printed paper).
    from reportlab.lib.enums import TA_CENTER

    side_margin = 18 * mm
    _measured = _measure_letterhead_margins(cert.get("letterhead_id"))
    if _measured and _measured["header_mm"] > 0:
        letterhead_reserve = _measured["top_margin_mm"] * mm
    else:
        letterhead_reserve = 38.1 * mm
    band_gap = _LN_BAND_GAP_MM * mm
    title_h = _CERT_TITLE_BAND_MM * mm
    meta_h = _CERT_META_BAND_MM * mm
    content_w = page_w - (2 * side_margin)
    left_w = content_w * 0.45
    right_w = content_w - left_w
    block_top = page_h - letterhead_reserve - band_gap   # top of the stamped block
    band_top = block_top - title_h                       # date / number line starts here

    proforma_font = _register_times_new_roman()
    proforma_bold = "TimesNewRoman-Bold" if proforma_font == "TimesNewRoman" else "Times-Bold"
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CertTitle", parent=styles["Title"],
        fontName=proforma_bold, fontSize=16, leading=19, alignment=TA_CENTER,
        spaceBefore=0, spaceAfter=0,
    )
    left_style = ParagraphStyle(
        "CertLeft", parent=styles["Normal"],
        fontName=proforma_font, fontSize=12, leading=16, alignment=TA_LEFT,
    )
    right_style = ParagraphStyle(
        "CertRight", parent=styles["Normal"],
        fontName=proforma_font, fontSize=12, leading=16, alignment=TA_RIGHT,
    )

    def _esc(v: Any) -> str:
        v = (str(v or "")).strip()
        return safe_text(v) if v else ""

    # A single line: date on the left, certificate number on the right.
    # The intern's name / duration live in the uploaded certificate itself.
    num = (cert.get("certificate_number") or "").strip()
    date = (cert.get("certificate_date") or "").strip()
    left_html = f"<b>Date:</b> {_esc(date)}" if date else "&nbsp;"
    right_html = f"<b>Certificate No:</b> {_esc(num)}" if num else "&nbsp;"

    overlay_buf = BytesIO()
    c = _rl_canvas.Canvas(overlay_buf, pagesize=(page_w, page_h))
    # Centred title across the full content width, just below the letterhead.
    title_frame = Frame(
        side_margin, block_top - title_h, content_w, title_h,
        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0,
    )
    title_frame.addFromList([Paragraph(_CERT_TITLE_TEXT, title_style)], c)
    # Date (left) and certificate number (right) on one line below the title.
    left_frame = Frame(
        side_margin, band_top - meta_h, left_w, meta_h,
        leftPadding=0, rightPadding=6, topPadding=0, bottomPadding=0,
    )
    left_frame.addFromList([Paragraph(left_html, left_style)], c)
    right_frame = Frame(
        side_margin + left_w, band_top - meta_h, right_w, meta_h,
        leftPadding=6, rightPadding=0, topPadding=0, bottomPadding=0,
    )
    right_frame.addFromList([Paragraph(right_html, right_style)], c)
    c.showPage()
    c.save()
    overlay_buf.seek(0)
    overlay_page = PdfReader(overlay_buf).pages[0]

    # Merge the header band over page 1
    writer = PdfWriter(clone_from=BytesIO(uploaded_bytes))
    writer.pages[0].merge_page(overlay_page, over=True)

    merged = BytesIO()
    writer.write(merged)
    merged.seek(0)

    # Letterhead behind every page
    letterhead_path = _resolve_letterhead_path(cert.get("letterhead_id"))
    return _apply_letterhead_to_pdf(merged, letterhead_path)


def _normalize_certificate_date(value: Any) -> str:
    """Normalise a certificate date to DD-MM-YYYY. Accepts DD-MM-YYYY or YYYY-MM-DD."""
    raw = str(value or "").strip()
    if not raw:
        from datetime import datetime as _dt
        now = _dt.now()
        return now.strftime("%d-%m-%Y")

    # DD-MM-YYYY already
    m = re.match(r"^(\d{2})-(\d{2})-(\d{4})$", raw)
    if m:
        return raw

    # YYYY-MM-DD → convert
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", raw)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

    raise ValueError(f"Unrecognised date format: {raw!r}. Use DD-MM-YYYY or YYYY-MM-DD.")


# ---- GET /certificate — render the certificate form -----------------------
@app.route("/certificate", methods=["GET"])
@require_login
def certificate_form():
    try:
        return render_template("certificate.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Generate Certificate</title>
            <h1>Certificate Generator</h1>
            <p>Unable to load the styled template. Please contact support.</p>
        """)


# ---- POST /certificate/save — stamp uploaded PDF, store, return download ---
@app.post("/certificate/save")
@require_login
def certificate_save():
    if not FS_ROOT:
        return jsonify({"ok": False, "msg": "Storage not configured."}), 400

    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "Please upload the certificate PDF."}), 400

    ext = (f.filename.rsplit(".", 1)[1].lower()) if "." in f.filename else ""
    if ext != "pdf":
        return jsonify({"ok": False, "msg": "Only PDF files are allowed."}), 400

    header = f.stream.read(8)
    f.stream.seek(0)
    if not header.startswith(b"%PDF"):
        return jsonify({"ok": False, "msg": "File content does not appear to be a valid PDF."}), 400

    uploaded_bytes = f.stream.read()
    f.stream.seek(0)

    try:
        normalized_date = _normalize_certificate_date(request.form.get("certificate_date"))
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400

    cert_year = _certificate_year(normalized_date)
    requested_number = (request.form.get("certificate_number") or "").strip()
    letterhead_id = request.form.get("letterhead_id") or None

    # The intern's name and dates live in the uploaded certificate itself; the
    # stamp only carries the date + certificate number.  ``intern_name`` is kept
    # blank (the DB column is NOT NULL, so an empty string satisfies it).
    intern_name = ""

    cert_data: Dict[str, Any] = {
        "certificate_number": requested_number,
        "certificate_date": normalized_date,
        "letterhead_id": letterhead_id,
    }

    conn = get_app_db()

    # Auto-assign or validate certificate number
    if not requested_number:
        cert_data["certificate_number"] = _reserve_certificate_number(conn, cert_year)
    else:
        existing = conn.execute(
            "SELECT id FROM certificates WHERE certificate_number = ?",
            (requested_number,),
        ).fetchone()
        if existing:
            return jsonify({"ok": False, "msg": f"Certificate number {requested_number} already exists."}), 409
        cert_data["certificate_number"] = requested_number

    try:
        pdf_buffer = generate_certificate_pdf(uploaded_bytes, cert_data)
    except (ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "msg": f"Could not process the certificate PDF: {exc}"}), 400
    except Exception:  # pragma: no cover - defensive
        log.exception("Certificate processing failed")
        return jsonify({"ok": False, "msg": "PDF processing failed."}), 500

    pdf_bytes = pdf_buffer.getvalue()

    try:
        pdf_path, _ = _certificate_target_path(cert_data)
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(pdf_bytes)
    except CertificateStorageError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    except OSError:
        log.exception("Certificate save failed")
        return jsonify({"ok": False, "msg": "Could not save the certificate."}), 500

    user_id = g.current_user.id if g.current_user else None
    payload_json = json.dumps(cert_data, ensure_ascii=False)
    try:
        _insert_certificate_row(
            conn, cert_data["certificate_number"], intern_name,
            str(pdf_path), payload_json, user_id,
        )
    except sqlite3.IntegrityError:
        with suppress(FileNotFoundError):
            pdf_path.unlink()
        return jsonify({"ok": False, "msg": "Certificate number already exists."}), 409

    resp = send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=pdf_path.name,
    )
    resp.headers["X-Certificate-Number"] = cert_data["certificate_number"]
    return resp


# ---- GET /api/certificates/next-number -----------------------------------
@app.get("/api/certificates/next-number")
@require_login_api
def api_certificate_next_number():
    try:
        conn = get_app_db()
        suggestion = _suggest_certificate_number(conn)
    except Exception as exc:
        log.error("Unable to determine next certificate number: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Unable to determine the next certificate number."}), 500
    return jsonify({"ok": True, "certificate_number": suggestion})


# ---- GET /api/certificates/margins — per-letterhead margin guidance -------
@app.get("/api/certificates/margins")
@require_login_api
def api_certificate_margins():
    """Margins (cm) the user must leave for the selected letterhead, or None."""
    raw = request.args.get("letterhead_id")
    letterhead_id = raw if raw not in (None, "", "null") else None
    return jsonify({"ok": True, "margins": _certificate_margin_guidance(letterhead_id)})


# ---- DELETE /api/certificates/<id> — remove a certificate record ----------
@app.delete("/api/certificates/<int:cid>")
@require_admin_api
def api_certificate_delete(cid: int):
    """Delete a certificate registry entry and its stored PDF (admin only)."""
    conn = get_app_db()
    row = conn.execute("SELECT file_path FROM certificates WHERE id = ?", (cid,)).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Certificate not found."}), 404

    # Remove the stored PDF when it is still inside FS_ROOT; the registry row
    # is deleted regardless (the file may have been moved or already removed).
    try:
        disk_path = _safe_path(Path(row["file_path"]), FS_ROOT)
        if disk_path.is_file():
            disk_path.unlink()
    except (ValueError, OSError) as exc:
        log.warning("Certificate %s file cleanup skipped: %s", cid, exc)

    conn.execute("DELETE FROM certificates WHERE id = ?", (cid,))
    conn.commit()
    return jsonify({"ok": True})


# ---- GET /api/certificates/<id>/download — fetch the stored PDF -----------
@app.get("/api/certificates/<int:cid>/download")
@require_admin
def api_certificate_download(cid: int):
    """Send a certificate's stored PDF back as a download (admin only).

    The registry stores the path written at generation time, and a record can
    outlive its file, so a missing file is reported rather than raising.
    """
    conn = get_app_db()
    row = conn.execute(
        "SELECT certificate_number, file_path FROM certificates WHERE id = ?", (cid,)
    ).fetchone()
    if not row:
        return "Certificate not found.", 404
    try:
        disk_path = _safe_path(Path(row["file_path"]), FS_ROOT)
    except (ValueError, OSError):
        return "Certificate file is outside the storage root.", 404
    if not disk_path.is_file():
        return "The stored PDF for this certificate is no longer on disk.", 404
    return send_file(disk_path, as_attachment=True, download_name=disk_path.name)


# ════════════════════════════════════════════════════════════════════
# INTERNS
# ════════════════════════════════════════════════════════════════════
#
# Internship applicants: one record per applicant holding a CV, a cover
# letter and any number of letters of recommendation, moved between In
# Process (where every new applicant lands), Accepted and Rejected.
#
# Files live under FS_ROOT/Interns/<id> - <Name>/, beside Certificates,
# Letterheads and the other non-case libraries.  The case search only walks
# four-digit year directories, so applicant documents never surface there.
# The folder is fixed when the applicant is created; renaming them later
# changes the record, never the path, so nothing is orphaned.
#
# Routes: /interns (page), /api/interns[...] (JSON).  Interns themselves are
# kept out by the intern guard — none of these endpoints is allowlisted.
# ════════════════════════════════════════════════════════════════════

_INTERN_STATUSES = ("in_process", "accepted", "rejected")
_INTERN_DOC_LABELS = {"cv": "CV", "cover_letter": "Cover Letter", "lor": "LOR"}
_INTERN_SINGLE_KINDS = ("cv", "cover_letter")
# A narrower set than the case store accepts: these are CVs and letters.
_INTERN_DOC_EXTS = {"pdf", "docx", "png", "jpg", "jpeg"}


class InternInputError(ValueError):
    """User-correctable problem with an applicant submission."""


def _interns_dir() -> Path:
    return FS_ROOT / "Interns"


def _intern_date(value: Any) -> str:
    raw = normalize_ws(value)
    if not raw:
        raise InternInputError("Date of application is required.")
    try:
        return datetime.strptime(raw, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise InternInputError("Date of application must be a valid date.") from exc


def _intern_details(source: Any) -> Dict[str, str]:
    """Validated applicant details from a form or a JSON mapping."""
    name = normalize_ws(source.get("name"))[:180]
    if not name:
        raise InternInputError("Applicant name is required.")
    email = normalize_ws(source.get("email"))[:200]
    if email and ("@" not in email or " " in email):
        raise InternInputError("That email address does not look right.")
    return {
        "name": name,
        "email": email,
        "phone": normalize_ws(source.get("phone"))[:60],
        "college": normalize_ws(source.get("college"))[:200],
        "applied_on": _intern_date(source.get("applied_on")),
    }


def _intern_file_error(f) -> Optional[str]:
    """Why an applicant document cannot be accepted, or None."""
    if not f or not f.filename:
        return "No file was chosen."
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in _INTERN_DOC_EXTS:
        return f"{f.filename}: only PDF, Word (.docx) and image files are accepted."
    return validate_upload(f)


def _intern_row(conn: sqlite3.Connection, applicant_id: int):
    return conn.execute(
        "SELECT id, name, folder FROM intern_applicants WHERE id = ?", (applicant_id,)
    ).fetchone()


def _intern_doc_path(rel: str) -> Optional[Path]:
    """Resolve a stored document path, refusing anything outside Interns/."""
    try:
        path = _safe_path(FS_ROOT / rel, FS_ROOT)
        _safe_path(path, _interns_dir())
    except (ValueError, OSError):
        return None
    return path


def _intern_save_document(conn: sqlite3.Connection, applicant, kind: str, f) -> None:
    """Store one document and record it, replacing a CV / cover letter.

    The new file is written beside the old one first and the old record and
    file are removed only afterwards, so a failed upload can never cost the
    document that was already there.
    """
    folder = _safe_path(FS_ROOT / applicant["folder"], FS_ROOT)
    folder.mkdir(parents=True, exist_ok=True)
    ext = f.filename.rsplit(".", 1)[1].lower()
    label = _INTERN_DOC_LABELS[kind]
    base = sanitize_case_law_component(f"{label} - {applicant['name']}") or label
    canonical = _safe_path(folder / f"{base}.{ext}", FS_ROOT)
    dest = _safe_path(ensure_unique_path(canonical), FS_ROOT)
    f.save(dest)

    old_paths: List[Path] = []
    if kind in _INTERN_SINGLE_KINDS:
        for row in conn.execute(
            "SELECT id, file_path FROM intern_documents WHERE applicant_id = ? AND kind = ?",
            (applicant["id"], kind),
        ).fetchall():
            old = _intern_doc_path(row["file_path"])
            if old and old != dest:
                old_paths.append(old)
            conn.execute("DELETE FROM intern_documents WHERE id = ?", (row["id"],))

    user = g.get("current_user")
    cur = conn.execute(
        "INSERT INTO intern_documents(applicant_id, kind, file_path, original_name, uploaded_by) "
        "VALUES(?, ?, ?, ?, ?)",
        (applicant["id"], kind, dest.relative_to(FS_ROOT.resolve()).as_posix(),
         f.filename[:255], user["id"] if user else None),
    )
    doc_id = cur.lastrowid
    conn.commit()

    for old in old_paths:
        with suppress(OSError):
            old.unlink()
    # With the old file gone, take back the plain name if the new one had to
    # be suffixed to avoid it.
    if dest != canonical and not canonical.exists():
        with suppress(OSError):
            dest.rename(canonical)
            conn.execute(
                "UPDATE intern_documents SET file_path = ? WHERE id = ?",
                (canonical.relative_to(FS_ROOT.resolve()).as_posix(), doc_id),
            )
            conn.commit()


def _intern_payload(conn: sqlite3.Connection) -> Dict[str, Any]:
    applicants = conn.execute(
        "SELECT id, name, email, phone, college, applied_on, status, created_at "
        "FROM intern_applicants ORDER BY applied_on DESC, id DESC"
    ).fetchall()
    docs: Dict[int, List[Dict[str, Any]]] = {}
    for d in conn.execute(
        "SELECT id, applicant_id, kind, file_path, original_name, created_at "
        "FROM intern_documents ORDER BY kind, id"
    ).fetchall():
        path = _intern_doc_path(d["file_path"])
        exists = bool(path and path.is_file())
        docs.setdefault(d["applicant_id"], []).append({
            "id": d["id"],
            "kind": d["kind"],
            "name": Path(d["file_path"]).name,
            "original_name": d["original_name"],
            "size": path.stat().st_size if exists else None,
            "missing": not exists,
            "uploaded_at": d["created_at"],
        })
    counts = {s: 0 for s in _INTERN_STATUSES}
    out = []
    for a in applicants:
        counts[a["status"]] = counts.get(a["status"], 0) + 1
        out.append({**dict(a), "documents": docs.get(a["id"], [])})
    return {"ok": True, "applicants": out, "counts": counts}


# ---- GET /interns — the Interns page ------------------------------------
@app.get("/interns")
@require_login
def interns_page():
    return render_template("interns.html")


# ---- GET /api/interns — every applicant with their documents -------------
@app.get("/api/interns")
@require_login_api
def api_interns_list():
    try:
        return jsonify(_intern_payload(get_app_db()))
    except Exception as exc:
        log.error("Listing intern applicants failed: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Could not load the applicants."}), 500


# ---- POST /api/interns — add a new applicant -----------------------------
@app.post("/api/interns")
@require_login_api
def api_interns_create():
    if not FS_ROOT:
        return jsonify({"ok": False, "msg": "Storage not configured."}), 400
    try:
        details = _intern_details(request.form)
    except InternInputError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400

    uploads: List[Tuple[str, Any]] = []
    for kind in _INTERN_SINGLE_KINDS:
        f = request.files.get(kind)
        if f and f.filename:
            uploads.append((kind, f))
    uploads += [("lor", f) for f in request.files.getlist("lor") if f and f.filename]
    # Check every document before anything is created, so one bad file does
    # not leave a half-made applicant behind.
    for _, f in uploads:
        err = _intern_file_error(f)
        if err:
            return jsonify({"ok": False, "msg": err}), 400

    conn = get_app_db()
    user = g.get("current_user")
    folder_path: Optional[Path] = None
    applicant_id: Optional[int] = None
    try:
        cur = conn.execute(
            "INSERT INTO intern_applicants(name, email, phone, college, applied_on, folder, created_by) "
            "VALUES(?, ?, ?, ?, ?, '', ?)",
            (details["name"], details["email"], details["phone"], details["college"],
             details["applied_on"], user["id"] if user else None),
        )
        applicant_id = cur.lastrowid
        safe_name = sanitize_case_law_component(details["name"]) or "Applicant"
        folder_path = _safe_path(_interns_dir() / f"{applicant_id} - {safe_name}", FS_ROOT)
        folder_rel = folder_path.relative_to(FS_ROOT.resolve()).as_posix()
        conn.execute("UPDATE intern_applicants SET folder = ? WHERE id = ?",
                     (folder_rel, applicant_id))
        folder_path.mkdir(parents=True, exist_ok=True)
        conn.commit()
        applicant = _intern_row(conn, applicant_id)
        for kind, f in uploads:
            _intern_save_document(conn, applicant, kind, f)
    except (OSError, ValueError, sqlite3.Error) as exc:
        conn.rollback()
        log.error("Creating intern applicant failed: %s", exc, exc_info=True)
        # Documents commit one at a time, so undo explicitly rather than rely
        # on the cascade: no half-made applicant, no stray files.
        if applicant_id is not None:
            with suppress(Exception):
                conn.execute("DELETE FROM intern_documents WHERE applicant_id = ?", (applicant_id,))
                conn.execute("DELETE FROM intern_applicants WHERE id = ?", (applicant_id,))
                conn.commit()
        if folder_path is not None:
            shutil.rmtree(folder_path, ignore_errors=True)
        return jsonify({"ok": False, "msg": "Could not save the applicant."}), 500

    return jsonify({"ok": True, "id": applicant_id})


# ---- POST /api/interns/<id> — edit an applicant's details ----------------
@app.post("/api/interns/<int:applicant_id>")
@require_login_api
def api_interns_update(applicant_id: int):
    conn = get_app_db()
    if not _intern_row(conn, applicant_id):
        return jsonify({"ok": False, "msg": "Applicant not found."}), 404
    try:
        details = _intern_details(request.get_json(silent=True) or {})
    except InternInputError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    conn.execute(
        "UPDATE intern_applicants SET name = ?, email = ?, phone = ?, college = ?, applied_on = ? "
        "WHERE id = ?",
        (details["name"], details["email"], details["phone"], details["college"],
         details["applied_on"], applicant_id),
    )
    conn.commit()
    return jsonify({"ok": True})


# ---- POST /api/interns/<id>/status — In Process / Accepted / Rejected ----
@app.post("/api/interns/<int:applicant_id>/status")
@require_login_api
def api_interns_status(applicant_id: int):
    status = normalize_ws((request.get_json(silent=True) or {}).get("status"))
    if status not in _INTERN_STATUSES:
        return jsonify({"ok": False, "msg": "Unknown status."}), 400
    conn = get_app_db()
    if not _intern_row(conn, applicant_id):
        return jsonify({"ok": False, "msg": "Applicant not found."}), 404
    conn.execute("UPDATE intern_applicants SET status = ? WHERE id = ?", (status, applicant_id))
    conn.commit()
    return jsonify({"ok": True, "status": status})


# ---- POST /api/interns/<id>/documents — add or replace documents ---------
@app.post("/api/interns/<int:applicant_id>/documents")
@require_login_api
def api_interns_add_documents(applicant_id: int):
    kind = normalize_ws(request.form.get("kind"))
    if kind not in _INTERN_DOC_LABELS:
        return jsonify({"ok": False, "msg": "Unknown document type."}), 400
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not files:
        return jsonify({"ok": False, "msg": "No file was chosen."}), 400
    if kind in _INTERN_SINGLE_KINDS and len(files) != 1:
        return jsonify({"ok": False,
                        "msg": f"An applicant has one {_INTERN_DOC_LABELS[kind]}; choose one file."}), 400
    for f in files:
        err = _intern_file_error(f)
        if err:
            return jsonify({"ok": False, "msg": err}), 400

    conn = get_app_db()
    applicant = _intern_row(conn, applicant_id)
    if not applicant:
        return jsonify({"ok": False, "msg": "Applicant not found."}), 404
    try:
        for f in files:
            _intern_save_document(conn, applicant, kind, f)
    except (OSError, ValueError, sqlite3.Error) as exc:
        conn.rollback()
        log.error("Saving intern document failed: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Could not save the document."}), 500
    return jsonify({"ok": True})


# ---- POST /api/interns/documents/<id>/delete — remove one document -------
@app.post("/api/interns/documents/<int:doc_id>/delete")
@require_login_api
def api_interns_delete_document(doc_id: int):
    conn = get_app_db()
    row = conn.execute("SELECT file_path FROM intern_documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Document not found."}), 404
    conn.execute("DELETE FROM intern_documents WHERE id = ?", (doc_id,))
    conn.commit()
    path = _intern_doc_path(row["file_path"])
    if path:
        with suppress(OSError):
            path.unlink()
    return jsonify({"ok": True})


# ---- POST /api/interns/<id>/delete — remove an applicant entirely --------
@app.post("/api/interns/<int:applicant_id>/delete")
@require_admin_api
def api_interns_delete(applicant_id: int):
    """Delete an applicant, their records and their folder of documents.

    Admin-only, like deletion on the Files page: staff can edit, upload and
    remove individual documents, but removing a whole applicant is final.
    """
    conn = get_app_db()
    applicant = _intern_row(conn, applicant_id)
    if not applicant:
        return jsonify({"ok": False, "msg": "Applicant not found."}), 404

    # Resolve the folder before touching the database, and only ever remove
    # it if it really sits inside Interns/ — a tampered path is left alone.
    folder: Optional[Path] = None
    if applicant["folder"]:
        try:
            candidate = _safe_path(FS_ROOT / applicant["folder"], FS_ROOT)
            _safe_path(candidate, _interns_dir())
            if candidate != _interns_dir().resolve():
                folder = candidate
        except (ValueError, OSError):
            folder = None

    conn.execute("DELETE FROM intern_documents WHERE applicant_id = ?", (applicant_id,))
    conn.execute("DELETE FROM intern_applicants WHERE id = ?", (applicant_id,))
    conn.commit()
    if folder is not None and folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)
    log.info("Intern applicant %s (%s) deleted by %s",
             applicant_id, applicant["name"], g.current_user["email"])
    return jsonify({"ok": True})


# ---- GET /api/interns/documents/<id> — view or download a document -------
@app.get("/api/interns/documents/<int:doc_id>")
@require_login_api
def api_interns_document(doc_id: int):
    row = get_app_db().execute(
        "SELECT file_path FROM intern_documents WHERE id = ?", (doc_id,)
    ).fetchone()
    path = _intern_doc_path(row["file_path"]) if row else None
    if not path or not path.is_file():
        return jsonify({"ok": False, "msg": "Document not found."}), 404
    download = request.args.get("download") in {"1", "true", "yes"}
    return send_file(path, as_attachment=download, download_name=path.name, conditional=True)


# ════════════════════════════════════════════════════════════════════
# VAKALATNAMA LIBRARY
# ════════════════════════════════════════════════════════════════════
#
# Admin-uploaded Vakalatnama PDF templates.  All logged-in users can
# browse and download them.  Stored in FS_ROOT/Vakalatnamas/.
#
# Routes: /vakalatnama, /api/vakalatnamas, /api/vakalatnamas/upload,
#         /api/vakalatnamas/<id>, /api/vakalatnamas/<id>/download
# ════════════════════════════════════════════════════════════════════

def _vakalatnamas_dir() -> Path:
    """Return (and lazily create) the FS_ROOT/Vakalatnamas directory."""
    d = FS_ROOT / "Vakalatnamas"
    d.mkdir(parents=True, exist_ok=True)
    return d


@app.get("/vakalatnama")
@require_login
def vakalatnama_page():
    try:
        return render_template("vakalatnama.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Vakalatnama</title>
            <h1>Vakalatnama Library</h1>
            <p>Unable to load the styled template. Please contact support.</p>
        """)


@app.get("/api/vakalatnamas")
@require_login_api
def api_vakalatnamas():
    conn = get_app_db()
    rows = conn.execute(
        "SELECT id, label, filename, created_at FROM vakalatnamas ORDER BY created_at DESC"
    ).fetchall()
    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "label": r["label"],
            "filename": r["filename"],
            "download_url": url_for("api_vakalatnama_download", vid=r["id"]),
            "thumbnail_url": url_for("api_vakalatnama_thumbnail", vid=r["id"], v=_THUMB_WIDTH),
            "created_at": r["created_at"],
        })
    return jsonify({"ok": True, "vakalatnamas": items})


@app.post("/api/vakalatnamas/upload")
@require_admin_api
def api_vakalatnamas_upload():
    if not FS_ROOT:
        return jsonify({"ok": False, "msg": "Storage not configured."}), 400

    label = normalize_ws(request.form.get("label") or "")
    if not label:
        return jsonify({"ok": False, "msg": "Label is required."}), 400

    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "No file provided."}), 400

    ext = (f.filename.rsplit(".", 1)[1].lower()) if "." in f.filename else ""
    if ext != "pdf":
        return jsonify({"ok": False, "msg": "Only PDF files are allowed."}), 400

    # Magic byte validation for PDF
    header = f.stream.read(8)
    f.stream.seek(0)
    if not header.startswith(b"%PDF"):
        return jsonify({"ok": False, "msg": "File content does not appear to be a valid PDF."}), 400

    import uuid as _uuid
    safe_name = _sanitize_filename_fragment(Path(f.filename).stem) or "vakalatnama"
    disk_name = f"{_uuid.uuid4().hex[:12]}_{safe_name}.pdf"
    dest = _vakalatnamas_dir() / disk_name
    try:
        _safe_path(dest, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid filename."}), 400

    f.save(str(dest))

    conn = get_app_db()
    user_id = g.current_user.id if g.current_user else None
    conn.execute(
        "INSERT INTO vakalatnamas(label, filename, uploaded_by) VALUES(?, ?, ?)",
        (label, disk_name, user_id),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM vakalatnamas WHERE filename = ?", (disk_name,)
    ).fetchone()

    return jsonify({"ok": True, "id": row["id"], "label": label})


@app.delete("/api/vakalatnamas/<int:vid>")
@require_admin_api
def api_vakalatnama_delete(vid: int):
    conn = get_app_db()
    row = conn.execute("SELECT filename FROM vakalatnamas WHERE id = ?", (vid,)).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Vakalatnama not found."}), 404

    disk_path = _vakalatnamas_dir() / row["filename"]
    if disk_path.exists():
        disk_path.unlink()
    _purge_cached_thumbnails(_vakalatnamas_dir() / ".thumbs", vid)
    conn.execute("DELETE FROM vakalatnamas WHERE id = ?", (vid,))
    conn.commit()
    return jsonify({"ok": True})


@app.get("/api/vakalatnamas/<int:vid>/download")
@require_login
def api_vakalatnama_download(vid: int):
    conn = get_app_db()
    row = conn.execute("SELECT label, filename FROM vakalatnamas WHERE id = ?", (vid,)).fetchone()
    if not row:
        return "Not found", 404

    disk_path = _vakalatnamas_dir() / row["filename"]
    if not disk_path.exists():
        return "Not found", 404

    download_name = _sanitize_filename_fragment(row["label"]) or "vakalatnama"
    return send_file(str(disk_path), as_attachment=True, download_name=f"{download_name}.pdf")


@app.get("/api/vakalatnamas/<int:vid>/thumbnail")
@require_login
def api_vakalatnama_thumbnail(vid: int):
    """Serve an A4 PNG preview of the first page of a Vakalatnama PDF."""
    conn = get_app_db()
    row = conn.execute("SELECT filename FROM vakalatnamas WHERE id = ?", (vid,)).fetchone()
    if not row:
        return "Not found", 404

    disk_path = _vakalatnamas_dir() / row["filename"]
    if not disk_path.exists():
        return "Not found", 404

    thumb = _get_or_create_thumbnail(
        disk_path, _vakalatnamas_dir() / ".thumbs", vid, "pdf"
    )
    if thumb is None:
        return "Not found", 404
    resp = send_file(str(thumb), mimetype="image/png")
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return resp


# ════════════════════════════════════════════════════════════════════
# LEGAL NOTICES
# ════════════════════════════════════════════════════════════════════
#
# The user drafts a legal notice in their own word processor (leaving an
# empty top margin), exports it to PDF and uploads it here.  The server
# stamps the chosen letterhead behind every page and overlays a header
# band on page 1 — recipient block on the left, notice number + date on
# the right.  Notices are numbered N/LN/YY and reset each calendar year.
#
# Storage: FS_ROOT/Legal_Notices/<year>/<num>_<recipient>.pdf
# An "Add to Case" action can copy a generated notice into any case's
# "Legal Notices" subfolder.
#
# Routes: /legal-notice, /legal-notice/save,
#         /api/legal-notices/next-number, /api/legal-notices/add-to-case
# ════════════════════════════════════════════════════════════════════


class LegalNoticeNumberConflict(Exception):
    """Raised when the chosen legal-notice number is already taken."""


class LegalNoticeStorageError(Exception):
    """Raised when saving the legal-notice PDF to disk fails."""


def _legal_notices_dir() -> Path:
    """Return (and lazily create) the FS_ROOT/Legal_Notices directory."""
    d = FS_ROOT / "Legal_Notices"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _legal_notice_year_full(notice_date: Optional[str] = None) -> str:
    """Return a 4-digit year from a DD-MM-YYYY / YYYY-MM-DD date, else this year."""
    raw = (notice_date or "").strip()
    if raw:
        parts = raw.split("-")
        if len(parts) == 3:
            if len(parts[2]) == 4:
                return parts[2]      # DD-MM-YYYY
            if len(parts[0]) == 4:
                return parts[0]      # YYYY-MM-DD
    from datetime import datetime as _dt
    return str(_dt.now().year)


def _legal_notice_year_yy(notice_date: Optional[str] = None) -> str:
    """Return a 2-digit year suffix (e.g. '26') for notice numbering."""
    return _legal_notice_year_full(notice_date)[-2:]


def _format_legal_notice_number(seq: int, yy: str) -> str:
    """Format a legal-notice number as ``N/LN/YY`` (non-padded sequence)."""
    return f"{max(seq, 1)}/LN/{yy}"


def _next_legal_notice_seq(conn: sqlite3.Connection, yy: str) -> int:
    """Next sequence number for the given 2-digit year. Resets each year."""
    suffix = f"/LN/{yy}"
    rows = conn.execute("SELECT notice_number FROM legal_notices").fetchall()
    max_seq = 0
    for r in rows:
        num = (r["notice_number"] or "").strip()
        if num.endswith(suffix):
            lead = num.split("/", 1)[0]
            try:
                max_seq = max(max_seq, int(lead))
            except ValueError:
                pass
    return max_seq + 1


def _suggest_legal_notice_number(conn: sqlite3.Connection, yy: Optional[str] = None) -> str:
    yy = yy or _legal_notice_year_yy()
    return _format_legal_notice_number(_next_legal_notice_seq(conn, yy), yy)


def _reserve_legal_notice_number(conn: sqlite3.Connection, yy: Optional[str] = None) -> str:
    yy = yy or _legal_notice_year_yy()
    return _format_legal_notice_number(_next_legal_notice_seq(conn, yy), yy)


def _legal_notice_target_path(notice: Dict[str, Any]) -> Path:
    """Compute the global save path for a legal notice PDF."""
    full_year = _legal_notice_year_full(notice.get("notice_date"))
    ndir = _legal_notices_dir() / full_year
    try:
        _safe_path(ndir, FS_ROOT)
    except ValueError:
        raise LegalNoticeStorageError("Invalid legal notice path.")
    ndir.mkdir(parents=True, exist_ok=True)

    safe_num = _sanitize_filename_fragment(
        (notice.get("notice_number") or "").replace("/", "-")
    ) or "notice"
    safe_name = _sanitize_filename_fragment(notice.get("recipient_name") or "") or "recipient"
    base = f"{safe_num}_{safe_name}"
    candidate = ndir / f"{base}.pdf"
    counter = 1
    while candidate.exists():
        candidate = ndir / f"{base}_{counter}.pdf"
        counter += 1
    return candidate


# Memoised result of the Times New Roman lookup (resolved once per process).
_TNR_FONT_NAME: Optional[str] = None
_TNR_FONT_RESOLVED: bool = False


def _register_times_new_roman() -> str:
    """Register Microsoft Times New Roman with ReportLab if it is installed.

    ReportLab's built-in ``Times-Roman`` is Adobe's standard PDF Times, which
    renders noticeably larger and heavier than Microsoft Times New Roman. When a
    genuine Times New Roman face is present on the system (e.g. via
    ``ttf-mscorefonts-installer`` on Debian/Ubuntu, ``ttf-ms-fonts`` on Arch),
    we register it — with bold/italic variants — so the proforma matches the
    body of the user's uploaded notice.

    Returns the registered base font name (``"TimesNewRoman"``) on success, or
    falls back to the built-in ``"Times-Roman"`` if no genuine face is found.
    The result is memoised for the lifetime of the process.
    """
    global _TNR_FONT_NAME, _TNR_FONT_RESOLVED
    if _TNR_FONT_RESOLVED:
        return _TNR_FONT_NAME or "Times-Roman"
    _TNR_FONT_RESOLVED = True

    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except Exception:
        _TNR_FONT_NAME = None
        return "Times-Roman"

    def _match(style: str) -> Optional[str]:
        """Resolve the file for Times New Roman in *style* via fontconfig.

        ``fc-match`` always returns *some* fallback, so verify the resolved
        family really is Times New Roman before trusting the path.
        """
        fc = shutil.which("fc-match")
        if not fc:
            return None
        try:
            import subprocess
            out = subprocess.run(
                [fc, "-f", "%{file}\t%{family}",
                 f"Times New Roman:style={style}"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
        except Exception:
            return None
        if "\t" not in out:
            return None
        path, family = out.split("\t", 1)
        if "times new roman" not in family.lower():
            return None
        return path or None

    regular = _match("Regular")
    if not regular:
        _TNR_FONT_NAME = None
        return "Times-Roman"

    bold = _match("Bold") or regular
    italic = _match("Italic") or regular
    bold_italic = _match("Bold Italic") or bold

    try:
        pdfmetrics.registerFont(TTFont("TimesNewRoman", regular))
        pdfmetrics.registerFont(TTFont("TimesNewRoman-Bold", bold))
        pdfmetrics.registerFont(TTFont("TimesNewRoman-Italic", italic))
        pdfmetrics.registerFont(TTFont("TimesNewRoman-BoldItalic", bold_italic))
        pdfmetrics.registerFontFamily(
            "TimesNewRoman",
            normal="TimesNewRoman",
            bold="TimesNewRoman-Bold",
            italic="TimesNewRoman-Italic",
            boldItalic="TimesNewRoman-BoldItalic",
        )
    except Exception:
        _TNR_FONT_NAME = None
        return "Times-Roman"

    _TNR_FONT_NAME = "TimesNewRoman"
    return "TimesNewRoman"


def _legal_notice_recipient_lines(notice: Dict[str, Any]) -> List[str]:
    """Build the recipient block lines ("To," + name/relation/address/contact).

    Continuation commas go on every line except the last, so the block never
    ends with a dangling comma (e.g. when no contact is given the final
    address line used to end with one).
    """
    def _esc(v: Any) -> str:
        v = (str(v or "")).strip()
        return safe_text(v) if v else ""

    lines = ["To,"]
    content_lines = []
    name = (notice.get("recipient_name") or "").strip()
    if name:
        content_lines.append(f"<b>{_esc(name)}</b>")
    relation = " ".join(
        p for p in [
            (notice.get("relation_type") or "").strip(),
            (notice.get("relation_value") or "").strip(),
        ] if p
    ).strip()
    if relation:
        content_lines.append(_esc(relation))
    # An organisation sits between the person's capacity and the postal
    # address: "Associate Director, ..." then "Agoda Company Pte. Ltd." then
    # the street lines.
    organisation = (notice.get("organisation") or "").strip()
    if organisation:
        content_lines.append(_esc(organisation))
    for key in ("address_line1", "address_line2"):
        val = (notice.get(key) or "").strip()
        if val:
            content_lines.append(_esc(val))
    contact = (notice.get("contact") or "").strip()
    if contact:
        content_lines.append(_esc(contact))
    return lines + [f"{ln}," for ln in content_lines[:-1]] + content_lines[-1:]


def generate_legal_notice_pdf(uploaded_bytes: bytes, notice: Dict[str, Any]) -> BytesIO:
    """Stamp an uploaded notice PDF with a header band (page 1) + letterhead.

    Overlays — on the first page only:
      • LEFT  : the recipient block (To, name, relation, address, contact)
      • RIGHT : the notice number and the date
    Then merges the selected letterhead behind every page.  Returns a
    BytesIO positioned at 0.
    """
    try:
        from pypdf import PdfReader, PdfWriter
        from reportlab.lib.units import mm
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.enums import TA_LEFT, TA_RIGHT
        from reportlab.platypus import Paragraph, Frame
        from reportlab.pdfgen import canvas as _rl_canvas
    except ImportError as exc:
        raise RuntimeError(
            "pypdf and ReportLab are required to process legal notices."
        ) from exc

    reader = PdfReader(BytesIO(uploaded_bytes))
    if not reader.pages:
        raise ValueError("The uploaded PDF has no pages.")

    first_page = reader.pages[0]
    page_w = float(first_page.mediabox.width)
    page_h = float(first_page.mediabox.height)
    # The letterhead is measured against A4 and stamped at its own size, so a
    # non-A4 notice would put the artwork off the top of the page and drag the
    # proforma block with it. Refuse rather than produce a cut-off notice.
    _assert_a4(page_w, page_h)

    font_size = _ln_font_size(notice.get("font_size"))
    leading = font_size * _LN_LEADING_FACTOR
    sides = _ln_side_margin(notice.get("side_margin"))

    # ── Header-band geometry (points) ──────────────────────────────
    left_margin = sides["left_cm"] * 10 * mm
    right_margin = sides["right_cm"] * 10 * mm
    # Reserve exactly as much top space as the selected letterhead's header
    # actually occupies (measured from the artwork), so the proforma block sits
    # just below it. Fall back to 38.1 mm only when no letterhead is measurable
    # (e.g. "None"/blank, where the user prints onto physical letterhead paper).
    _measured = _measure_letterhead_margins(notice.get("letterhead_id"))
    if _measured and _measured["header_mm"] > 0:
        letterhead_reserve = _measured["top_margin_mm"] * mm
    else:
        letterhead_reserve = 38.1 * mm     # space the printed letterhead occupies
    band_gap = _LN_BAND_GAP_MM * mm    # gap between letterhead and the band
    band_height = _ln_band_height_mm(notice, font_size, notice.get("side_margin")) * mm
    band_top = page_h - letterhead_reserve - band_gap
    content_w = page_w - left_margin - right_margin
    left_w = content_w * 0.62
    right_w = content_w - left_w

    proforma_font = _register_times_new_roman()
    styles = getSampleStyleSheet()
    left_style = ParagraphStyle(
        "LNLeft", parent=styles["Normal"],
        fontName=proforma_font, fontSize=font_size, leading=leading, alignment=TA_LEFT,
    )
    right_style = ParagraphStyle(
        "LNRight", parent=styles["Normal"],
        fontName=proforma_font, fontSize=font_size, leading=leading, alignment=TA_RIGHT,
    )

    def _esc(v: Any) -> str:
        v = (str(v or "")).strip()
        return safe_text(v) if v else ""

    # The same markup the height measurement used, so the block can never be
    # sized against different text than it renders.
    left_html, right_html = _ln_block_html(notice)

    overlay_buf = BytesIO()
    c = _rl_canvas.Canvas(overlay_buf, pagesize=(page_w, page_h))
    left_frame = Frame(
        left_margin, band_top - band_height, left_w, band_height,
        leftPadding=0, rightPadding=6, topPadding=0, bottomPadding=0,
    )
    left_frame.addFromList([Paragraph(left_html, left_style)], c)
    right_frame = Frame(
        left_margin + left_w, band_top - band_height, right_w, band_height,
        leftPadding=6, rightPadding=0, topPadding=0, bottomPadding=0,
    )
    right_frame.addFromList([Paragraph(right_html, right_style)], c)
    c.showPage()
    c.save()
    overlay_buf.seek(0)
    overlay_page = PdfReader(overlay_buf).pages[0]

    # Merge the header band over page 1
    writer = PdfWriter(clone_from=BytesIO(uploaded_bytes))
    writer.pages[0].merge_page(overlay_page, over=True)

    merged = BytesIO()
    writer.write(merged)
    merged.seek(0)

    # Letterhead behind every page
    letterhead_path = _resolve_letterhead_path(notice.get("letterhead_id"))
    on_letterhead = _apply_letterhead_to_pdf(merged, letterhead_path)
    return _add_page_numbers(on_letterhead, notice.get("page_numbers"))


# ---- POST /api/legal-notices/margins — live margin guidance --------------
@app.post("/api/legal-notices/margins")
@require_login_api
def api_legal_notice_margins():
    """Recommended margins for the notice as it is currently filled in.

    The first-page figure depends on the recipient block's real height, which
    changes with the font size, the side-margin preset and whether an
    organisation line is present — so it is measured here rather than guessed
    in the browser.
    """
    data = request.get_json(silent=True) or {}
    font_size = _ln_font_size(data.get("font_size"))
    side_key = _ln_side_margin_key(data.get("side_margin"))
    notice = {
        "recipient_name": (data.get("recipient_name") or "").strip(),
        "relation_type": (data.get("relation_type") or "").strip(),
        "relation_value": (data.get("relation_value") or "").strip(),
        "organisation": (data.get("organisation") or "").strip(),
        "address_line1": (data.get("address_line1") or "").strip(),
        "address_line2": (data.get("address_line2") or "").strip(),
        "contact": (data.get("contact") or "").strip(),
        "notice_number": (data.get("notice_number") or "").strip(),
        "notice_date": (data.get("notice_date") or "").strip(),
    }
    band_mm = _ln_band_height_mm(notice, font_size, side_key)
    measured = _measure_letterhead_margins(data.get("letterhead_id"))

    import math

    def _ceil_cm(value_mm: float) -> float:
        return math.ceil(value_mm) / 10.0

    sides = _LN_SIDE_MARGINS[side_key]
    payload = {
        "ok": True,
        "band_cm": _ceil_cm(band_mm),
        "left_cm": sides["left_cm"],
        "right_cm": sides["right_cm"],
        "font_size": font_size,
        "side_margin": side_key,
    }
    if measured:
        bottom_mm = measured["bottom_margin_mm"]
        if _page_number_position(data.get("page_numbers")):
            bottom_mm = _page_number_bottom_margin(measured)
        payload.update({
            "top_cm": _ceil_cm(measured["top_margin_mm"]),
            "bottom_cm": _ceil_cm(bottom_mm),
            "first_page_cm": _ceil_cm(
                measured["top_margin_mm"] + _LN_BAND_GAP_MM + band_mm
                + _LN_FIRST_PAGE_CLEARANCE_MM),
        })
    return jsonify(payload)


# ---- GET /legal-notice — render the legal notice form --------------------
@app.route("/legal-notice", methods=["GET"])
@require_login
def legal_notice_form():
    try:
        return render_template("legal_notice.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Legal Notice</title>
            <h1>Legal Notice</h1>
            <p>Unable to load the styled template. Please contact support.</p>
        """)


# ---- POST /legal-notice/save — stamp PDF, store, return download ----------
@app.post("/legal-notice/save")
@require_login
def legal_notice_save():
    if not FS_ROOT:
        return jsonify({"ok": False, "msg": "Storage not configured."}), 400

    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "Please upload the notice PDF."}), 400

    ext = (f.filename.rsplit(".", 1)[1].lower()) if "." in f.filename else ""
    if ext != "pdf":
        return jsonify({"ok": False, "msg": "Only PDF files are allowed."}), 400

    header = f.stream.read(8)
    f.stream.seek(0)
    if not header.startswith(b"%PDF"):
        return jsonify({"ok": False, "msg": "File content does not appear to be a valid PDF."}), 400

    uploaded_bytes = f.stream.read()
    f.stream.seek(0)

    recipient_name = normalize_ws(request.form.get("recipient_name") or "")[:180]
    if not recipient_name:
        return jsonify({"ok": False, "msg": "Recipient name is required."}), 400

    try:
        normalized_date = _normalize_certificate_date(request.form.get("notice_date"))
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400

    yy = _legal_notice_year_yy(normalized_date)
    requested_number = (request.form.get("notice_number") or "").strip()

    letterhead_id = request.form.get("letterhead_id") or None

    notice: Dict[str, Any] = {
        "notice_number": requested_number,
        "notice_date": normalized_date,
        "recipient_name": recipient_name,
        "relation_type": normalize_ws(request.form.get("relation_type") or "")[:60],
        "relation_value": normalize_ws(request.form.get("relation_value") or "")[:180],
        "organisation": normalize_ws(request.form.get("organisation") or "")[:200],
        "address_line1": normalize_ws(request.form.get("address_line1") or "")[:200],
        "address_line2": normalize_ws(request.form.get("address_line2") or "")[:200],
        "contact": normalize_ws(request.form.get("contact") or "")[:120],
        "font_size": _ln_font_size(request.form.get("font_size")),
        "side_margin": _ln_side_margin_key(request.form.get("side_margin")),
        "letterhead_id": letterhead_id,
        "page_numbers": _page_number_position(request.form.get("page_numbers")),
    }

    conn = get_app_db()

    if not requested_number:
        notice["notice_number"] = _reserve_legal_notice_number(conn, yy)
    else:
        existing = conn.execute(
            "SELECT id FROM legal_notices WHERE notice_number = ?",
            (requested_number,),
        ).fetchone()
        if existing:
            return jsonify({"ok": False, "msg": f"Notice number {requested_number} already exists."}), 409
        notice["notice_number"] = requested_number

    try:
        pdf_buffer = generate_legal_notice_pdf(uploaded_bytes, notice)
    except (ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "msg": f"Could not process the notice PDF: {exc}"}), 400
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("Legal notice processing failed")
        return jsonify({"ok": False, "msg": "PDF processing failed."}), 500

    pdf_bytes = pdf_buffer.getvalue()

    try:
        pdf_path = _legal_notice_target_path(notice)
        pdf_path.write_bytes(pdf_bytes)
    except LegalNoticeStorageError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400
    except OSError as exc:
        log.exception("Legal notice save failed")
        return jsonify({"ok": False, "msg": "Could not save the notice."}), 500

    user_id = g.current_user.id if g.current_user else None
    payload_json = json.dumps(notice, ensure_ascii=False)
    try:
        conn.execute(
            """
            INSERT INTO legal_notices(notice_number, recipient_name, file_path, payload_json, generated_by)
            VALUES(?, ?, ?, ?, ?)
            """,
            (notice["notice_number"], recipient_name, str(pdf_path), payload_json, user_id),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        with suppress(FileNotFoundError):
            pdf_path.unlink()
        return jsonify({"ok": False, "msg": "Notice number already exists."}), 409

    download_name = pdf_path.name
    resp = send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=download_name,
    )
    resp.headers["X-Legal-Notice-Number"] = notice["notice_number"]
    return resp


# ---- GET /api/legal-notices/next-number ----------------------------------
@app.get("/api/legal-notices/next-number")
@require_login_api
def api_legal_notice_next_number():
    try:
        conn = get_app_db()
        suggestion = _suggest_legal_notice_number(conn)
    except Exception as exc:
        log.error("Unable to determine next notice number: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Unable to determine the next notice number."}), 500
    return jsonify({"ok": True, "notice_number": suggestion})


# ---- DELETE /api/legal-notices/<id> — remove a notice record --------------
@app.delete("/api/legal-notices/<int:nid>")
@require_admin_api
def api_legal_notice_delete(nid: int):
    """Delete a legal notice registry entry and its stored PDF (admin only).

    Copies previously added into case folders are separate files and are
    intentionally left untouched.
    """
    conn = get_app_db()
    row = conn.execute("SELECT file_path FROM legal_notices WHERE id = ?", (nid,)).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Legal notice not found."}), 404

    try:
        disk_path = _safe_path(Path(row["file_path"]), FS_ROOT)
        if disk_path.is_file():
            disk_path.unlink()
    except (ValueError, OSError) as exc:
        log.warning("Legal notice %s file cleanup skipped: %s", nid, exc)

    conn.execute("DELETE FROM legal_notices WHERE id = ?", (nid,))
    conn.commit()
    return jsonify({"ok": True})


# ---- GET /api/legal-notices/<id>/download — fetch the stored PDF ---------
@app.get("/api/legal-notices/<int:nid>/download")
@require_admin
def api_legal_notice_download(nid: int):
    """Send a legal notice's stored PDF back as a download (admin only)."""
    conn = get_app_db()
    row = conn.execute(
        "SELECT notice_number, file_path FROM legal_notices WHERE id = ?", (nid,)
    ).fetchone()
    if not row:
        return "Legal notice not found.", 404
    try:
        disk_path = _safe_path(Path(row["file_path"]), FS_ROOT)
    except (ValueError, OSError):
        return "Legal notice file is outside the storage root.", 404
    if not disk_path.is_file():
        return "The stored PDF for this legal notice is no longer on disk.", 404
    return send_file(disk_path, as_attachment=True, download_name=disk_path.name)


# ---- POST /api/legal-notices/add-to-case — copy a notice into a case -----
@app.post("/api/legal-notices/add-to-case")
@require_login_api
def api_legal_notice_add_to_case():
    if not FS_ROOT:
        return jsonify({"ok": False, "msg": "Storage not configured."}), 400

    data = request.get_json(silent=True) or {}
    notice_number = (data.get("notice_number") or "").strip()
    year = (data.get("year") or "").strip()
    month = (data.get("month") or "").strip()
    case_name = (data.get("case") or "").strip()

    if not notice_number:
        return jsonify({"ok": False, "msg": "Missing notice number."}), 400
    if not (year and month and case_name):
        return jsonify({"ok": False, "msg": "Select a year, month, and case."}), 400

    conn = get_app_db()
    row = conn.execute(
        "SELECT file_path FROM legal_notices WHERE notice_number = ?",
        (notice_number,),
    ).fetchone()
    if not row:
        return jsonify({"ok": False, "msg": "Notice not found. Save it first."}), 404

    try:
        source = _safe_path(Path(row["file_path"]), FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid notice path."}), 400
    if not source.is_file():
        return jsonify({"ok": False, "msg": "Saved notice file is missing."}), 404

    try:
        case_dir = _safe_path(FS_ROOT / year / month / case_name, FS_ROOT)
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid case path."}), 400
    if not case_dir.is_dir():
        return jsonify({"ok": False, "msg": "Case directory not found."}), 404

    target_dir = case_dir / "Legal Notices"
    target_dir.mkdir(parents=True, exist_ok=True)

    dest = target_dir / source.name
    counter = 1
    while dest.exists():
        dest = target_dir / f"{source.stem}_{counter}{source.suffix}"
        counter += 1

    try:
        dest.write_bytes(source.read_bytes())
    except OSError as exc:
        log.error("Could not copy notice: %s", exc, exc_info=True)
        return jsonify({"ok": False, "msg": "Could not copy the notice."}), 500

    return jsonify({"ok": True, "saved_as": str(dest)})


# ════════════════════════════════════════════════════════════════════
# LETTERHEAD STAMPING
# ════════════════════════════════════════════════════════════════════
#
# A dedicated page for stamping any A4 PDF (a letter, representation,
# or any document that is not a formal notice or certificate) onto a
# chosen letterhead.  No recipient details, no numbering, no case
# association — just pick a letterhead, see its auto-detected margins,
# upload a PDF, and download the stamped result.
#
# Routes: /letterhead (form), /letterhead/stamp
# ════════════════════════════════════════════════════════════════════

# ---- GET /letterhead — render the letterhead stamping page ---------------
@app.route("/letterhead", methods=["GET"])
@require_login
def letterhead_page():
    try:
        return render_template("letterhead.html")
    except Exception:
        return render_template_string("""
            <!doctype html><title>Letterhead</title>
            <h1>Letterhead</h1>
            <p>Unable to load the styled template. Please contact support.</p>
        """)


# ---- POST /letterhead/stamp — stamp uploaded PDF onto a letterhead -------
@app.post("/letterhead/stamp")
@require_login
def letterhead_stamp():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "msg": "Please upload a PDF."}), 400

    ext = (f.filename.rsplit(".", 1)[1].lower()) if "." in f.filename else ""
    if ext != "pdf":
        return jsonify({"ok": False, "msg": "Only PDF files are allowed."}), 400

    header = f.stream.read(8)
    f.stream.seek(0)
    if not header.startswith(b"%PDF"):
        return jsonify({"ok": False, "msg": "File content does not appear to be a valid PDF."}), 400

    uploaded_bytes = f.stream.read()
    f.stream.seek(0)
    if not uploaded_bytes:
        return jsonify({"ok": False, "msg": "The uploaded PDF is empty."}), 400

    try:
        uploaded_bytes = _a4_document(uploaded_bytes)
    except ValueError as exc:
        return jsonify({"ok": False, "msg": str(exc)}), 400

    letterhead_id = request.form.get("letterhead_id") or None
    letterhead_path = _resolve_letterhead_path(letterhead_id)

    try:
        stamped = _apply_letterhead_to_pdf(BytesIO(uploaded_bytes), letterhead_path)
        stamped = _add_page_numbers(stamped, request.form.get("page_numbers"))
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("Letterhead stamping failed")
        return jsonify({"ok": False, "msg": "The PDF could not be processed."}), 500

    pdf_bytes = stamped.getvalue()

    original_stem = Path(f.filename).stem or "letter"
    safe_stem = re.sub(r"[^A-Za-z0-9 ._-]", "", original_stem).strip() or "letter"
    download_name = f"{safe_stem}_letterhead.pdf"

    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=download_name,
    )


# ════════════════════════════════════════════════════════════════════
# BENTO PDF TOOLS
# ════════════════════════════════════════════════════════════════════
#
# Integrated BentoPDF suite (103 client-side PDF tools).  Static HTML
# tool pages live in static/bento/ and are served through a Flask
# wrapper that:
#   1. Extracts the <body> inner HTML from the bento page
#   2. Strips nav, footer, FAQ, and "Related Tools" sections
#   3. Injects head tags (CSS/JS modules) into bento_tool.html
#   4. Wraps the content in the Case Organizer shell (topbar, theme)
#
# Non-HTML assets (JS, CSS, WASM, workers) are served raw via
# send_from_directory.  A permissive CSP is applied to /bento/*
# routes so the tools can fetch WASM modules from CDN.
# ════════════════════════════════════════════════════════════════════

# IDs of the container divs that hold tool functionality in bento HTML
_BENTO_TOOL_IDS = (
    "uploader",
    "loader-modal",
    "alert-modal",
    "loading-overlay",
    "modal",
    "modal-container",
)


# ---- HTML parser: extract specific div fragments by ID -------------------
class _BentoFragmentParser(HTMLParser):
    """Extracts raw HTML of divs matching target_ids (fallback extraction method)."""
    def __init__(self, target_ids: Iterable[str]):
        super().__init__(convert_charrefs=False)
        self._target_ids = set(target_ids)
        self._current_id: Optional[str] = None
        self._depth = 0
        self.fragments: Dict[str, list[str]] = {target_id: [] for target_id in self._target_ids}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag_text = self.get_starttag_text() or ""
        tag_id = None
        for key, value in attrs:
            if key == "id":
                tag_id = value
                break

        if self._current_id is None and tag_id in self._target_ids:
            self._current_id = tag_id
            self._depth = 1
            self.fragments[tag_id].append(tag_text)
            return

        if self._current_id is not None:
            self._depth += 1
            self.fragments[self._current_id].append(tag_text)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag_text = self.get_starttag_text() or ""
        if self._current_id is not None:
            self.fragments[self._current_id].append(tag_text)
            return

        for key, value in attrs:
            if key == "id" and value in self._target_ids:
                self.fragments[value].append(tag_text)
                return

    def handle_endtag(self, tag: str) -> None:
        if self._current_id is None:
            return
        self.fragments[self._current_id].append(f"</{tag}>")
        self._depth -= 1
        if self._depth <= 0:
            self._current_id = None
            self._depth = 0

    def handle_data(self, data: str) -> None:
        if self._current_id is not None:
            self.fragments[self._current_id].append(data)

    def handle_comment(self, data: str) -> None:
        if self._current_id is not None:
            self.fragments[self._current_id].append(f"<!--{data}-->")

    def handle_entityref(self, name: str) -> None:
        if self._current_id is not None:
            self.fragments[self._current_id].append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._current_id is not None:
            self.fragments[self._current_id].append(f"&#{name};")


# ---- Bento HTML extraction helpers ----------------------------------------
def _extract_bento_head_tags(html: str) -> list[str]:
    """Pull <script type="module">, modulepreload, and stylesheet links from <head>."""
    pattern = re.compile(
        r'(<script[^>]+type="module"[^>]*></script>'
        r'|<link[^>]+rel="modulepreload"[^>]*>'
        r'|<link[^>]+rel="stylesheet"[^>]*>)',
        re.IGNORECASE,
    )
    tags = []
    for match in pattern.finditer(html):
        tag = match.group(1)
        if "/bento/" in tag or "/assets/" in tag or "assets/" in tag:
            tag = re.sub(
                r'(src|href)=(["\'])(/?)assets/',
                r'\1=\2/bento/assets/',
                tag,
                flags=re.IGNORECASE,
            )
            tags.append(tag)
    return tags


def _extract_bento_body_inner(html: str) -> str:
    """Return everything between <body> and </body> (primary extraction)."""
    match = re.search(r"<body\b[^>]*>(.*)</body>", html, re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return match.group(1)


def _extract_bento_body_class(html: str) -> str:
    """Extract the class attribute from the <body> tag (Tailwind classes)."""
    match = re.search(r"<body\b[^>]*\bclass=\"([^\"]*)\"", html, re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).strip()


def _strip_bento_sections(html: str) -> str:
    """Remove nav, footer, FAQ, How-It-Works, and Related-Tools sections."""
    cleaned = re.sub(r"<nav\b[^>]*>.*?</nav>", "", html, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<footer\b[^>]*>.*?</footer>", "", cleaned, flags=re.IGNORECASE | re.DOTALL)

    section_markers = [
        r'data-i18n="howItWorks\.title"',
        r'How It Works',
        r'data-i18n="relatedTools\.title"',
        r'Related PDF Tools',
        r'Related Tools',
        r'data-i18n="faq\.sectionTitle"',
        r'data-i18n="faq\.title"',
        r'Frequently Asked Questions',
        r'\bFAQ\b',
    ]
    for marker in section_markers:
        pattern = re.compile(
            rf"<section\b[^>]*>.*?{marker}.*?</section>",
            re.IGNORECASE | re.DOTALL,
        )
        cleaned = pattern.sub("", cleaned)

    return cleaned


_BENTO_ACRONYMS = frozenset({
    "pdf", "jpg", "png", "svg", "bmp", "tiff", "csv", "json", "xml",
    "rtf", "odt", "ods", "odp", "odg", "epub", "mobi", "cbz", "fb2",
    "psd", "xps", "pub", "vsd", "wpd", "wps", "heic", "webp", "ocr",
    "ai", "zip", "docx", "pdfa", "n",
})
_BENTO_TITLE_LOWERCASE = frozenset({"to", "of", "and", "for", "a"})


def _bento_title_from_filename(filename: str) -> str:
    stem = filename.rsplit("/", 1)[-1].removesuffix(".html")
    words = stem.split("-")
    parts = []
    for i, w in enumerate(words):
        low = w.lower()
        if low in _BENTO_ACRONYMS:
            parts.append(w.upper())
        elif i > 0 and low in _BENTO_TITLE_LOWERCASE:
            parts.append(low)
        else:
            parts.append(w.capitalize())
    return " ".join(parts) or "PDF Tool"


def _extract_bento_body(html: str, target_ids: Iterable[str] = _BENTO_TOOL_IDS) -> str:
    """Fallback: extract only divs with known IDs (uploader, modal, etc.)."""
    parser = _BentoFragmentParser(target_ids)
    parser.feed(html)
    chunks = []
    for target_id in target_ids:
        chunk = "".join(parser.fragments.get(target_id, []))
        if chunk:
            chunks.append(chunk)
    return "\n".join(chunks)


# ---- GET /bento/<filename> — serve tool pages through the wrapper --------
@app.get("/bento")
@app.get("/bento/")
@app.get("/bento/<path:filename>")
@require_login
def bento_tools(filename: str = ""):
    bento_root = Path(app.static_folder) / "bento"
    if not filename or filename in {"index", "index.html"}:
        return redirect(url_for("bento_tools", filename="tools.html"))
    raw_html_prefixes = ("pdfjs-annotation-viewer/", "pdfjs-viewer/")
    if filename.endswith(".html") and filename.startswith(raw_html_prefixes):
        return send_from_directory(bento_root, filename)
    if filename.endswith(".html"):
        path = bento_root / filename
        if path.is_file():
            html = path.read_text(encoding="utf-8")
            body_class = _extract_bento_body_class(html)
            body_html = _extract_bento_body_inner(html)
            if body_html:
                body_html = _strip_bento_sections(body_html)
            if not body_html:
                body_html = _extract_bento_body(html)
            if body_html:
                title = _bento_title_from_filename(filename)
                # FIX (v4.2.1): Long title flash — bento tool HTML pages
                # contain full SEO <h1> titles (e.g. "Compress PDF Free
                # Online - Reduce File Size Fast").  The i18n JS that
                # shortens them loads asynchronously after DOMContentLoaded,
                # causing a visible flash of the long title.  We replace
                # the <h1> content server-side with the short `bento_title`
                # we already derive from the filename, AND strip the
                # data-i18n attribute so the bento i18n JS does not
                # re-process the heading (which would cause a second flash
                # as it clears and re-sets the text content).
                def _replace_h1(m):
                    return m.group(1) + m.group(2) + m.group(3) + title + m.group(4)

                body_html = re.sub(
                    r"(<h1\b)([^>]*)\s*data-i18n=\"[^\"]*\"([^>]*>)[^<]*(</h1>)",
                    _replace_h1,
                    body_html,
                    count=1,
                    flags=re.IGNORECASE,
                )
                return render_template(
                    "bento_tool.html",
                    bento_title=title,
                    bento_head_tags=_extract_bento_head_tags(html),
                    bento_body=Markup(body_html),
                    bento_body_class=body_class,
                    bento_back_url=url_for("bento_tools", filename="tools.html"),
                )
    return send_from_directory(bento_root, filename)


# ════════════════════════════════════════════════════════════════════
# SETTINGS & ADMIN
# ════════════════════════════════════════════════════════════════════
#
# Admin-only settings page: SMTP configuration, user management
# (activate/deactivate, role changes), and Postfix auto-detection
# for Debian packaged installs.
# ════════════════════════════════════════════════════════════════════

# ---- Postfix auto-config (Debian packaging) ------------------------------
def load_installed_postfix_defaults() -> Dict[str, Any]:
    """Read /etc/case-organizer/postfix.json written by the .deb postinst script."""
    try:
        data = json.loads(POSTFIX_PREFILL_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    # Restore password from encrypted store — postfix.json no longer carries it
    pw = data.get("smtp_password", "")
    if not pw or pw == "<encrypted>":
        try:
            pw = settings_manager.get_secret("smtp_password", None) or ""
        except RuntimeError:
            pw = ""
        data["smtp_password"] = pw
    return data


def write_postfix_prefill_files(host: str, port: int | str, username: str, password: str, use_tls: bool, from_email: str) -> None:
    """Persist SMTP settings to the postfix prefill JSON for future installs."""
    # Password is stored ONLY in the encrypted secrets store — never in postfix.json
    if password:
        with suppress(RuntimeError):
            settings_manager.set_secret("smtp_password", password)

    payload = {
        "smtp_host": host,
        "smtp_port": str(port),
        "smtp_username": username,
        "smtp_password": "<encrypted>",
        "smtp_use_tls": use_tls,
        "smtp_from_email": from_email,
    }
    try:
        POSTFIX_PREFILL_FILE.parent.mkdir(parents=True, exist_ok=True)
        POSTFIX_PREFILL_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        POSTFIX_PREFILL_FILE.chmod(0o600)
    except Exception:
        pass

    # Someone runs this as root, so nothing but a plain address goes into it.
    if not re.fullmatch(r"[A-Za-z0-9.:_-]+", host) or not str(port).isdigit() or not re.fullmatch(r"[A-Za-z0-9.@+_=-]*", username):
        return
    script_path = POSTFIX_PREFILL_FILE.with_name("setup-postfix.sh")
    tls_value = "yes" if use_tls else "no"
    script = f"""#!/bin/sh
set -e
# SMTP password is stored encrypted. Retrieve it with:
#   python3 -c "from services.settings import settings_manager; print(settings_manager.get_secret('smtp_password'))"
# Then export it before running this script:
#   export SMTP_PASSWORD="your-password-here"
SMTP_PASSWORD="${{SMTP_PASSWORD:?Set SMTP_PASSWORD before running this script}}"

MAIN_CF=/etc/postfix/main.cf
SASL=/etc/postfix/sasl_passwd

cat <<EOF | sudo tee "$MAIN_CF" >/dev/null
relayhost = [{host}]:{port}
smtp_use_tls = {tls_value}
smtp_sasl_auth_enable = yes
smtp_sasl_password_maps = hash:/etc/postfix/sasl_passwd
smtp_sasl_security_options = noanonymous
EOF

printf '[{host}]:{port} {username}:%s\\n' "$SMTP_PASSWORD" | sudo tee "$SASL" >/dev/null
sudo chmod 600 "$SASL"
if command -v postmap >/dev/null 2>&1; then
    sudo postmap "$SASL"
fi
if command -v systemctl >/dev/null 2>&1; then
    sudo systemctl enable postfix.service || true
    sudo systemctl restart postfix.service || true
fi
echo "Postfix relay updated."
"""
    try:
        script_path.write_text(script, encoding="utf-8")
        script_path.chmod(0o700)
    except Exception:
        pass


# ---- GET|POST /settings — admin settings page (SMTP, users, etc.) --------
@app.route("/settings", methods=["GET", "POST"])
@require_admin
def admin_settings():
    global FS_ROOT

    if request.method == "POST":
        form_name = request.form.get("form_name") or ""

        if form_name == "fs_root":
            path_input = (request.form.get("fs_root") or "").strip()
            if not path_input:
                flash("Storage path is required.", "error")
            else:
                try:
                    new_path = Path(path_input).expanduser().resolve()
                    new_path.mkdir(parents=True, exist_ok=True)
                    config.save_fs_root(str(new_path))
                    FS_ROOT = new_path
                    flash("Storage location updated.", "success")
                except Exception as exc:
                    flash(f"Failed to update storage path: {exc}", "error")

        elif form_name == "smtp":
            host = (request.form.get("smtp_host") or "").strip()
            port_raw = request.form.get("smtp_port") or ""
            username = (request.form.get("smtp_username") or "").strip()
            password = request.form.get("smtp_password") or ""
            use_tls = request.form.get("smtp_use_tls") in {"1", "true", "on"}
            from_email = (request.form.get("smtp_from_email") or "").strip()

            errors = []
            if not host:
                errors.append("SMTP host is required.")
            try:
                port = int(port_raw) if port_raw else 0
                if port <= 0:
                    raise ValueError
            except ValueError:
                errors.append("SMTP port must be a positive number.")
                port = None
            if not from_email:
                errors.append("From-address is required.")

            if errors:
                for err in errors:
                    flash(err, "error")
            else:
                settings_manager.set("smtp_host", host)
                settings_manager.set("smtp_port", port)
                settings_manager.set("smtp_username", username)
                settings_manager.set("smtp_use_tls", use_tls)
                settings_manager.set("smtp_from_email", from_email)
                if password:
                    try:
                        settings_manager.set_secret("smtp_password", password)
                    except RuntimeError:
                        flash(
                            "Unable to encrypt SMTP password. Ensure the encryption key is available.",
                            "error",
                        )
                clear_email_cache()
                flash("SMTP configuration updated.", "success")

        elif form_name == "digest":
            enabled = request.form.get("digest_enabled") in {"1", "true", "on"}
            send_time = (request.form.get("digest_send_time") or "").strip()
            try:
                datetime.strptime(send_time, "%H:%M")
            except ValueError:
                flash("Digest time must be HH:MM (e.g. 07:00).", "error")
            else:
                settings_manager.set("digest_enabled", enabled)
                settings_manager.set("digest_send_time", send_time)
                flash("Daily digest settings updated.", "success")

        elif form_name == "create_user":
            email = normalize_ws(request.form.get("user_email") or "")
            role = (request.form.get("user_role") or "user").lower()
            password = request.form.get("user_password") or ""

            password_error = password_policy_error(password)
            if role not in {"admin", "user", "intern"}:
                flash("Invalid role specified.", "error")
            elif password_error:
                flash(f"User password: {password_error}", "error")
            else:
                try:
                    create_user(email, password, role=role)
                    flash(f"User {email} created.", "success")
                except UserExistsError:
                    flash("A user with that email already exists.", "error")
                except Exception as exc:
                    log.error("Failed to create user: %s", exc, exc_info=True)
                    flash("Failed to create user. Please try again.", "error")

        elif form_name == "toggle_user":
            try:
                target_id = int(request.form.get("user_id", "0"))
            except ValueError:
                target_id = 0
            new_state = request.form.get("new_state") == "1"
            target_user = get_user_by_id(target_id)
            if not target_user:
                flash("User not found.", "error")
            elif target_user['id'] == g.current_user['id'] and not new_state:
                flash("You cannot deactivate your own account.", "error")
            elif target_user['role'] == 'admin' and not new_state and count_admins(active_only=True) <= 1:
                flash("At least one active administrator must remain.", "error")
            else:
                try:
                    set_user_active(target_id, new_state)
                    if not new_state:
                        invalidate_user_sessions(target_id)
                    flash("User status updated.", "success")
                except Exception as exc:
                    flash(f"Failed to update user status: {exc}", "error")

        elif form_name == "update_user":
            try:
                target_id = int(request.form.get("user_id", "0"))
            except ValueError:
                target_id = 0
            target_user = get_user_by_id(target_id)
            if not target_user:
                flash("User not found.", "error")
            else:
                new_email = normalize_ws(request.form.get("new_email") or "").lower()
                new_role = (request.form.get("new_role") or target_user['role']).lower()
                if new_role not in {"admin", "user", "intern"}:
                    flash("Invalid role selected.", "error")
                else:
                    changes_made = False
                    try:
                        if new_email and new_email != target_user['email']:
                            update_user_email(target_id, new_email)
                            changes_made = True
                        if new_role != target_user['role']:
                            if target_user['role'] == 'admin' and new_role != 'admin' and count_admins(active_only=True) <= 1:
                                flash("At least one administrator must remain.", "error")
                            else:
                                update_user_role(target_id, new_role)
                                changes_made = True
                        if changes_made:
                            flash("User details updated.", "success")
                        else:
                            flash("No changes detected.", "info")
                    except EmailInUseError:
                        flash("That email is already in use.", "error")
                    except Exception as exc:
                        flash(f"Failed to update user: {exc}", "error")

        elif form_name == "reset_password_user":
            try:
                target_id = int(request.form.get("user_id", "0"))
            except ValueError:
                target_id = 0
            target_user = get_user_by_id(target_id)
            if not target_user or not target_user['is_active']:
                flash("Only active users can receive reset emails.", "error")
            else:
                try:
                    token = create_password_reset_token(target_user['id'])
                    reset_link = _site_link("reset_password", token=token)
                    body = (
                        "Hello,\n\n"
                        "An administrator initiated a password reset for your Case Organizer account.\n"
                        f"Use the link below to set a new password: {reset_link}\n\n"
                        "If you were not expecting this, please contact the administrator immediately."
                    )
                    future = send_email_async(target_user['email'], "Case Organizer password reset", body)
                except EmailConfigError:
                    flash("SMTP settings are incomplete. Configure email before sending resets.", "error")
                except Exception as exc:
                    flash(f"Failed to queue reset email: {exc}", "error")
                else:
                    try:
                        future.result(timeout=1.0)
                    except FutureTimeout:
                        app.logger.info("Admin-triggered reset email queued for %s", target_user['email'])
                        flash("Password reset email queued.", "success")
                    except Exception as exc:
                        app.logger.exception("Failed to send reset email: %s", exc)
                        flash(f"Failed to send reset email: {exc}", "error")
                    else:
                        flash("Password reset email sent.", "success")

        elif form_name == "delete_user":
            try:
                target_id = int(request.form.get("user_id", "0"))
            except ValueError:
                target_id = 0
            target_user = get_user_by_id(target_id)
            if not target_user:
                flash("User not found.", "error")
            elif target_user['id'] == g.current_user['id']:
                flash("You cannot delete your own account.", "error")
            elif target_user['role'] == 'admin' and target_user['is_active'] and count_admins(active_only=True) <= 1:
                flash("At least one active administrator must remain.", "error")
            else:
                try:
                    invalidate_user_sessions(target_id)
                    delete_user(target_id)
                    chat_files.sweep(get_app_db(), FS_ROOT, now=True)
                    flash(f"User {target_user['email']} deleted.", "success")
                except Exception as exc:
                    flash(f"Failed to delete user: {exc}", "error")

        else:
            flash("Unknown action submitted.", "error")

    fs_value = str(FS_ROOT) if FS_ROOT else (config.FS_ROOT or "")

    smtp_config = {
        "host": settings_manager.get("smtp_host", ""),
        "port": settings_manager.get("smtp_port", 587),
        "username": settings_manager.get("smtp_username", ""),
        "use_tls": bool(settings_manager.get("smtp_use_tls", True)),
        "from_email": settings_manager.get("smtp_from_email", ""),
    }

    try:
        smtp_password_configured = bool(settings_manager.get_secret("smtp_password"))
    except RuntimeError:
        smtp_password_configured = bool(settings_manager.get("smtp_password"))

    users = list_users()
    active_admins = [u for u in users if u['role'] == 'admin' and u['is_active']]
    last_active_admin_id = active_admins[0]['id'] if len(active_admins) == 1 else None

    conn = get_app_db()
    legal_notice_records = conn.execute(
        "SELECT id, notice_number, recipient_name, created_at FROM legal_notices ORDER BY id DESC"
    ).fetchall()
    certificate_records = conn.execute(
        "SELECT id, certificate_number, intern_name, created_at FROM certificates ORDER BY id DESC"
    ).fetchall()

    try:
        return render_template(
            "settings.html",
            fs_root=fs_value,
            smtp=smtp_config,
            smtp_password_configured=smtp_password_configured,
            users=users,
            last_active_admin_id=last_active_admin_id,
            legal_notice_records=legal_notice_records,
            certificate_records=certificate_records,
            digest_enabled=bool(settings_manager.get("digest_enabled", True)),
            digest_send_time=str(settings_manager.get("digest_send_time", "07:00")),
        )
    except Exception:
        return render_template_string("""
            <!doctype html><title>Settings</title>
            <h1>Admin Settings (fallback)</h1>
            <p>Storage root: {{ fs_root }}</p>
            <p>SMTP host: {{ smtp.host }}</p>
        """, fs_root=fs_value, smtp=smtp_config)


# ════════════════════════════════════════════════════════════════════
# API UTILITIES
# ════════════════════════════════════════════════════════════════════
#
# Lightweight endpoints for health-checks, debugging, and session
# keep-alive.  /ping is unauthenticated; the rest require login.
# ════════════════════════════════════════════════════════════════════

# ---- GET /ping — unauthenticated health check ----------------------------
@app.get("/ping")
def ping():
    return "pong"

# ---- GET /sw.js — service worker, served from the root -------------------
# The file lives in static/, but a worker may only control paths at or below
# the URL it is served from, and this one has to control "/" to see page loads
# at all.  Serving it here rather than at /static/sw.js is what gives it that
# scope; Service-Worker-Allowed states it explicitly.
@app.get("/sw.js")
def service_worker():
    response = send_from_directory(app.static_folder, "sw.js")
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Content-Type"] = "application/javascript"
    # Browsers revalidate the worker on navigation.  Without this the HTTP
    # cache can pin a stale copy, and a broken worker would then be very hard
    # to displace.
    response.headers["Cache-Control"] = "no-cache"
    return response

# ---- GET /__routes — admin-only route map dump ---------------------------
@app.get("/__routes")
@require_login
@require_admin
def __routes():
    lines = [
        f"{r.rule}  [{','.join(sorted(m for m in r.methods if m not in {'HEAD','OPTIONS'}))}]"
        for r in app.url_map.iter_rules()
    ]
    return Response("\n".join(sorted(lines)), mimetype="text/plain")


# ---- POST /api/session/keepalive — prevent idle session expiry -----------
@app.post("/api/session/keepalive")
@require_login_api
def api_session_keepalive():
    return jsonify({"ok": True})


# ════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ════════════════════════════════════════════════════════════════════
#
# Direct execution: `python3 app.py`
# - Debug mode (FLASK_DEBUG=1): uses Flask's dev server with hot-reload
# - Production mode: uses waitress WSGI server with 16 worker threads
# ════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    ensure_root()
    _init_case_law_db()
    _host = os.environ.get("CASEORG_HOST", os.environ.get("FLASK_HOST", "0.0.0.0"))
    _port = int(os.environ.get("CASEORG_PORT", os.environ.get("FLASK_PORT", "5000")))
    _debug = os.environ.get("FLASK_DEBUG", "0") == "1"

    from services.scheduler import start_digest_scheduler

    if _debug:
        log.debug("URL map:")
        for r in app.url_map.iter_rules():
            methods = ",".join(sorted(m for m in r.methods if m not in {"HEAD", "OPTIONS"}))
            log.debug("  %-22s [%s]", r.rule, methods)
        # The dev server forks a reloader child; only that child serves
        # requests, so only it may run the digest scheduler (avoids a
        # duplicate thread in the watcher process).
        if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
            start_digest_scheduler()
        app.run(host=_host, port=_port, debug=True)
    else:
        from waitress import serve
        start_digest_scheduler()
        print(f"Case Organizer serving on http://{_host}:{_port}")
        # The proxy's headers are read by LocalProxy, which decides whom to
        # believe.  Files over 80 MB arrive in slices, so no request is larger.
        serve(app, host=_host, port=_port, threads=16, clear_untrusted_proxy_headers=False,
              max_request_body_size=256 * 1024 * 1024)

