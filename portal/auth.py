"""Broker Portal v20 — auth: session user, login_required, audit log."""
from functools import wraps

from flask import abort, flash, redirect, request, session, url_for
from werkzeug.security import check_password_hash

from .core import DEFAULT_PASSWORDS, app  # noqa: F401  (re-exported for compatibility)
from .db import db
from .i18n import current_lang, t
from .utils import clean, utc_now_naive

VALID_ROLES = ("admin", "broker")


def validate_new_password(new_password, current_password="", current_hash=None):
    """Return an error message, or None when the new password is acceptable.

    Shared by the change-password and reset-password routes: at least 10
    characters, different from the current password, and not a default
    password. The current password is supplied as plaintext by the
    change-password form, or as the stored hash by the reset flow (where
    the user does not know the old password).
    """
    if len(new_password) < 10:
        return "Choose a password with at least 10 characters."
    if new_password in DEFAULT_PASSWORDS.values():
        return "Choose a different password from the current/default one."
    if current_password and new_password == current_password:
        return "Choose a different password from the current/default one."
    if current_hash and check_password_hash(current_hash, new_password):
        return "Choose a different password from the current/default one."
    return None


def load_session_user():
    """Return the active DB user identified by the session, or None.

    The session is only an identifier. Role and active status are always
    re-read from the database, so a stale session (deactivated/deleted user)
    or a tampered session role cannot grant privileges.
    """
    uid = session.get("user_id")
    if not uid:
        return None
    conn = db()
    try:
        user = conn.execute(
            "SELECT id,email,role,active,must_change_password FROM users WHERE id=?",
            (uid,),
        ).fetchone()
    finally:
        conn.close()
    if not user or not user["active"] or user["role"] not in VALID_ROLES:
        return None
    return user


def login_required(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = load_session_user()
            if user is None:
                if session.get("user_id"):
                    session.clear()
                    flash(t("flash.account_inactive", current_lang()), "error")
                return redirect(url_for("login"))
            # Keep the session in sync with the authoritative DB record.
            session["user_id"] = user["id"]
            session["role"] = user["role"]
            session["email"] = user["email"]
            if user["must_change_password"] and request.endpoint not in ("change_password", "logout"):
                flash(t("flash.must_change_password", current_lang()), "error")
                return redirect(url_for("change_password"))
            if role and user["role"] != role:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return deco


def log_audit(conn, action, entity_type, entity_id=None, details=""):
    conn.execute(
        "INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,details,created_at) VALUES(?,?,?,?,?,?)",
        (session.get("user_id"), action, entity_type, str(entity_id) if entity_id is not None else None,
         clean(details), utc_now_naive().isoformat())
    )
