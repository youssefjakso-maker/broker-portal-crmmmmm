"""Broker Portal v20 — package init: template filters, context processor,
error handler and blueprint registration.

create_app() registers the blueprints on the app built by portal.core and
returns it. It is called once at import time so `from portal import app`
keeps working exactly like the v19 single-file app.py; calling it again
simply returns the same already-registered app.
"""
import os

from flask import flash, redirect, render_template, request, session, url_for

from .core import (
    FEATURES,
    _feature_enabled,
    _resolve_data_dir,
    app,
)
from .db import db, init_db
from .i18n import current_lang as _current_lang
from .i18n import direction as _lang_dir
from .i18n import lang_for as _lang_for
from .i18n import t as _i18n_t
from .utils import (
    format_money,
    format_money_compact,
    parse_budget_text,
    parse_number_token,
    utc_now_sql,
)

@app.errorhandler(413)
def upload_too_large(_error):
    flash(_i18n_t("flash.upload_too_large", _current_lang()), "error")
    return redirect(url_for("admin"))


# Batch 7 (Q29): Arabic RTL error pages in the app shell. Same pattern as
# the 413 handler above; the 413 handler itself is unchanged.
@app.errorhandler(404)
def page_not_found(_error):
    return render_template("404.html"), 404


@app.errorhandler(500)
def server_error(_error):
    return render_template("500.html"), 500


@app.template_filter("money")
def money_filter(v):
    return format_money(v)


@app.template_filter("budget")
def budget_filter(v):
    if v is None or str(v).strip() == "":
        return ""
    a, b = parse_budget_text(v)
    if a is not None:
        return format_money(a)
    n = parse_number_token(v)
    if n is not None:
        return format_money(n)
    return str(v)


@app.template_filter("money_compact")
def money_compact_filter(v):
    return format_money_compact(v)


@app.context_processor
def inject():
    conn=db()
    try:
        if session.get('user_id'):
            q="SELECT COUNT(*) AS n FROM clients WHERE followup_at IS NOT NULL AND status NOT IN ('Closed','Not Interested') AND datetime(followup_at)<=?"
            now_utc=utc_now_sql()
            args=(now_utc,) if session.get('role')=='admin' else (now_utc, session.get('user_id'))
            if session.get('role')!='admin': q += " AND assigned_to=?"
            notification_count=conn.execute(q,args).fetchone()['n']
        else:
            notification_count=0
        # v18: unread in-app reminder count (notifications table, status 'new').
        unread_notifications = 0
        if session.get('user_id') and _feature_enabled("reminders"):
            try:
                if session.get('role') == 'admin':
                    unread_notifications = conn.execute(
                        "SELECT COUNT(*) AS n FROM notifications WHERE status='new'").fetchone()['n']
                else:
                    unread_notifications = conn.execute(
                        "SELECT COUNT(*) AS n FROM notifications WHERE status='new' AND user_id=?",
                        (session.get('user_id'),)).fetchone()['n']
            except Exception:
                unread_notifications = 0
    finally:
        conn.close()
    _lang = _lang_for(session.get("lang"), request.headers.get("Accept-Language", ""))
    return {"current_role":session.get("role"), "current_email":session.get("email"), "notification_count":notification_count, "unread_notifications":unread_notifications,
            "ui_lang": _lang, "ui_dir": _lang_dir(_lang), "t": (lambda key: _i18n_t(key, _lang))}


# --- blueprint registration -------------------------------------------------
# Flask prefixes blueprint endpoints with the blueprint name, but the v19
# route contract uses bare endpoint names (url_for("dashboard"), ...).
# Registering each blueprint with name="" keeps endpoints bare; the
# app.blueprints registry is then restored to the real names.
from .blueprints.admin import bp as _admin_bp
from .blueprints.auth import bp as _auth_bp
from .blueprints.clients import bp as _clients_bp
from .blueprints.dashboard import bp as _dashboard_bp
from .blueprints.inventory import bp as _inventory_bp
from .blueprints.notifications import bp as _notifications_bp
from .blueprints.reports import bp as _reports_bp

_BLUEPRINTS = (
    ("admin", _admin_bp),
    ("auth", _auth_bp),
    ("clients", _clients_bp),
    ("dashboard", _dashboard_bp),
    ("inventory", _inventory_bp),
    ("notifications", _notifications_bp),
    ("reports", _reports_bp),
)

_registered = False


def create_app():
    """Return the Flask app, registering all blueprints on first call."""
    global _registered
    if _registered:
        return app
    for _name, _bp in _BLUEPRINTS:
        app.register_blueprint(_bp, name="")
        app.blueprints.pop("", None)
    app.blueprints.update(dict(_BLUEPRINTS))
    _registered = True
    # WSGI hosts (e.g. Vercel) import the app as a module, so the
    # __main__ block in app.py never runs there. Without this call the
    # database file is created empty on first connect and every query
    # fails with "no such table: users" (login returned 500).
    # init_db() is idempotent (CREATE TABLE IF NOT EXISTS), so running
    # it here is safe on the office install too.
    init_db()
    return app


create_app()
