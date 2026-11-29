"""Broker Portal v20 — core: Flask app, config, paths, timezone, CSRF,
security headers and the login throttle. No imports from other portal modules
except portal.utils (pure helpers), so this is the bottom layer."""
import hmac
import os
import re
import secrets
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, abort, request, session
from zoneinfo import ZoneInfo

from .utils import clean, utc_now_naive

_FEATURE_KEYS = ("reports", "reminders", "attachments", "kanban", "saved_match", "client_import", "i18n", "ai_assist", "email")


def _load_features():
    raw = os.environ.get("BROKER_PORTAL_FEATURES", "")
    if not raw.strip():
        return {k: True for k in _FEATURE_KEYS}
    enabled = {k.strip().lower() for k in raw.split(",") if k.strip()}
    return {k: k in enabled for k in _FEATURE_KEYS}


FEATURES = _load_features()


def _feature_enabled(name):
    return bool(FEATURES.get(name))


def _feature_or_404(name):
    if not _feature_enabled(name):
        abort(404)


BASE = Path(__file__).resolve().parent.parent  # project root (portal/ lives one level down)


def _resolve_data_dir():
    """Resolve the storage directory, allowing tests to stay out of project data.

    BROKER_PORTAL_DATA overrides the default <project>/data folder. When the
    variable is unset, behaviour is identical to previous releases.
    """
    override = os.environ.get("BROKER_PORTAL_DATA")
    if override:
        return Path(override).expanduser().resolve()
    return BASE / "data"


DATA = _resolve_data_dir()


def _ensure_writable_dir(path):
    """Create *path*, falling back to the OS temp dir when it is read-only.

    Serverless hosts (e.g. Vercel) mount the app read-only, so creating
    <project>/data at import time crashes the whole app with
    ``OSError: [Errno 30] Read-only file system`` before any request is
    served. The fallback keeps the app bootable there (data is ephemeral
    on such hosts — for real use, point BROKER_PORTAL_DATA at persistent
    storage). On a normal install the first mkdir succeeds and nothing
    changes.
    """
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "broker-portal-data"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


DATA = _ensure_writable_dir(DATA)


UPLOADS = DATA / "uploads"


DB = DATA / "broker_portal.db"


UPLOADS = _ensure_writable_dir(UPLOADS)


app = Flask(__name__, template_folder=str(BASE / "templates"), static_folder=str(BASE / "static"))


# Keep uploads bounded and fail with a visible message rather than an endless wait.
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024


def upload_log(message):
    """Write upload-stage diagnostics to both CMD and a local log file."""
    stamp = utc_now_naive().isoformat(timespec="seconds") + "Z"
    line = f"[{stamp}] [UPLOAD] {message}"
    try:
        (DATA / "upload_debug.log").parent.mkdir(parents=True, exist_ok=True)
        with (DATA / "upload_debug.log").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def session_secret():
    configured = os.environ.get("BROKER_PORTAL_SECRET")
    if configured:
        if len(configured) < 32:
            raise RuntimeError(
                "BROKER_PORTAL_SECRET is too short "
                f"({len(configured)} characters); it must be at least "
                "32 characters long. Set BROKER_PORTAL_SECRET to a fresh "
                "random value of at least 32 characters and restart the portal."
            )
        return configured
    secret_path = DATA / ".session_secret"
    try:
        if secret_path.exists():
            saved = secret_path.read_text(encoding="utf-8").strip()
            if saved:
                return saved
            # Empty/stale file: replace it instead of reusing nothing.
            secret_path.unlink()
        generated = secrets.token_urlsafe(48)
        fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, generated.encode("utf-8"))
        finally:
            os.close(fd)
        return generated
    except OSError as exc:
        # Never fall back to an ephemeral secret: sessions would break
        # on every restart/redeploy with no visible cause.
        raise RuntimeError(
            "Could not load or create a persistent session secret in "
            f"{DATA}. Set the BROKER_PORTAL_SECRET environment variable "
            "to a random value of at least 32 characters and restart "
            "the portal."
        ) from exc


app.secret_key = session_secret()


def reminder_token():
    """Return the configured reminder-run token, or None when unset.

    Mirrors the BROKER_PORTAL_SECRET length rule: a configured token
    shorter than 32 characters fails startup with RuntimeError. The
    endpoint re-reads the variable on every request (via this helper)
    so tests can change it with monkeypatch.setenv.
    """
    configured = os.environ.get("BROKER_PORTAL_REMINDER_TOKEN")
    if not configured:
        return None
    if len(configured) < 32:
        raise RuntimeError(
            "BROKER_PORTAL_REMINDER_TOKEN is too short "
            f"({len(configured)} characters); it must be at least "
            "32 characters long. Set BROKER_PORTAL_REMINDER_TOKEN to a fresh "
            "random value of at least 32 characters and restart the portal."
        )
    return configured


# Fail fast at startup when a token is configured but too short, exactly
# like the BROKER_PORTAL_SECRET check above.
reminder_token()


def _load_timezone(key):
    """Load a timezone, failing with an actionable message when tzdata is absent."""
    try:
        return ZoneInfo(key)
    except Exception as exc:  # pragma: no cover - only reached without tzdata
        raise RuntimeError(
            f"Timezone database is unavailable: could not load {key!r}. "
            "On Windows this usually means the 'tzdata' package is missing. "
            "Run run_portal.bat, or install requirements with "
            "'python -m pip install -r requirements.txt', then start the portal again."
        ) from exc


CAIRO_TZ = _load_timezone("Africa/Cairo")


def cairo_now():
    return datetime.now(CAIRO_TZ)


def display_dt(value):
    if not value:
        return "—"
    raw=str(value).replace("Z", "")
    try:
        dt=datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            # Existing stored timestamps are UTC-naive.
            dt=dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CAIRO_TZ).strftime("%d %b %Y · %I:%M %p")
    except Exception:
        return str(value).replace("T", " ")[:16]


app.jinja_env.filters["display_dt"] = display_dt


def utc_naive_to_cairo_local_str(value):
    """Convert a stored UTC-naive timestamp to a Cairo-local datetime-local string."""
    if not value:
        return ""
    raw = str(value).replace("Z", "").replace(" ", "T")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CAIRO_TZ).strftime("%Y-%m-%dT%H:%M")


def cairo_local_to_utc_naive(value):
    """Convert a user-entered Cairo-local datetime string to a UTC-naive ISO string.

    Returns (utc_iso_string, None) on success, or (None, error_message) when the
    input is invalid or refers to an ambiguous/nonexistent local time during a
    DST transition.
    """
    s = clean(value)
    if not s:
        return "", None
    raw = s.replace(" ", "T")
    try:
        naive = datetime.fromisoformat(raw)
    except ValueError:
        return None, "Invalid date/time format."
    if naive.tzinfo is not None:
        naive = naive.replace(tzinfo=None)
    # Detect ambiguous (two possible offsets) or nonexistent (gap) local times.
    off0 = naive.replace(tzinfo=CAIRO_TZ, fold=0).utcoffset()
    off1 = naive.replace(tzinfo=CAIRO_TZ, fold=1).utcoffset()
    if off0 != off1:
        return None, "The selected date/time is ambiguous or invalid in Cairo time (daylight-saving transition). Please choose a different time."
    dt = naive.replace(tzinfo=CAIRO_TZ, fold=0)
    utc = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return utc.isoformat(), None


def cairo_day_utc_bounds(day=None):
    """Return (start_utc_naive_iso, end_utc_naive_iso) for a Cairo calendar day."""
    if day is None:
        d = cairo_now().date()
    else:
        d = datetime.strptime(str(day), "%Y-%m-%d").date()
    from datetime import timedelta as _td
    next_d = d + _td(days=1)
    start_local = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=CAIRO_TZ)
    end_local = datetime(next_d.year, next_d.month, next_d.day, 0, 0, 0, tzinfo=CAIRO_TZ)
    start_utc = start_local.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end_local.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc.isoformat(), end_utc.isoformat()


app.jinja_env.filters["cairo_input"] = utc_naive_to_cairo_local_str



# ---------------------------------------------------------------- security layer
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("BROKER_PORTAL_HTTPS", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)


DEFAULT_PASSWORDS = {"admin@local": "Admin123!", "broker@local": "Broker123!"}


_FORM_POST_RE = re.compile(r"(<form\b[^>]*\bmethod\s*=\s*[\"']?post[\"']?[^>]*>)", re.I)


def get_csrf_token():
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


app.jinja_env.globals["csrf_token"] = get_csrf_token


@app.before_request
def csrf_protect():
    # run_reminders authenticates with its own bearer token
    # (X-Reminder-Token); it is not a browser form and takes no session CSRF.
    # Endpoint name is bare ("run_reminders"): blueprints are registered
    # with name="" in portal/__init__.py, so there is no "admin." prefix.
    if request.endpoint == "run_reminders":
        return
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("_csrf", "")
        if not expected or not sent or not hmac.compare_digest(str(sent), str(expected)):
            abort(400, description="Security token missing or expired. Go back, refresh the page and try again.")


@app.after_request
def security_headers(resp):
    # Auto-insert the CSRF token into every POST form of rendered HTML pages.
    if resp.mimetype == "text/html" and not resp.direct_passthrough:
        token = get_csrf_token()
        html = resp.get_data(as_text=True)
        html = _FORM_POST_RE.sub(lambda m: m.group(1) + f'<input type="hidden" name="csrf_token" value="{token}">', html)
        resp.set_data(html)
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
    if request.endpoint != "static":
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp




# Login throttle: 5 failures per (IP, email) within 15 minutes -> locked for the rest of the window.
_LOGIN_FAILS = {}


LOGIN_MAX_FAILS = 5


LOGIN_WINDOW = 15 * 60


def _login_key(email):
    return (request.remote_addr or "?", email)


def login_locked(email):
    now = time.time()
    fails = [t for t in _LOGIN_FAILS.get(_login_key(email), []) if now - t < LOGIN_WINDOW]
    _LOGIN_FAILS[_login_key(email)] = fails
    return len(fails) >= LOGIN_MAX_FAILS


def login_failed(email):
    _LOGIN_FAILS.setdefault(_login_key(email), []).append(time.time())


def login_succeeded(email):
    _LOGIN_FAILS.pop(_login_key(email), None)


# Password-reset throttle: 5 requests per (IP, email) within 15 minutes ->
# locked for the rest of the window. Parallel to the login throttle above;
# every forgot-password POST counts, whether or not the email exists, so
# the throttle itself never reveals whether an account exists.
_RESET_FAILS = {}


RESET_MAX_FAILS = 5


RESET_WINDOW = 15 * 60


def reset_locked(email):
    now = time.time()
    fails = [t for t in _RESET_FAILS.get(_login_key(email), []) if now - t < RESET_WINDOW]
    _RESET_FAILS[_login_key(email)] = fails
    return len(fails) >= RESET_MAX_FAILS


def reset_failed(email):
    _RESET_FAILS.setdefault(_login_key(email), []).append(time.time())
