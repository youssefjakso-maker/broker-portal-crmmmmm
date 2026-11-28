"""Broker Portal v20 — notifications blueprint."""
from flask import Blueprint, abort, redirect, render_template, session, url_for

from ..auth import login_required
from ..core import _feature_enabled
from ..db import db
from ..notifications import generate_followup_notifications
from ..utils import normalize_phone

bp = Blueprint("notifications", __name__)



# --- reminders --------------------------------------------------------
def _notification_or_404(conn, notification_id):
    """Fetch a notification visible to the current user, or abort 404."""
    if session.get("role") == "admin":
        row = conn.execute("SELECT * FROM notifications WHERE id=?", (notification_id,)).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM notifications WHERE id=? AND user_id=?",
            (notification_id, session.get("user_id")),
        ).fetchone()
    if not row:
        conn.close()
        abort(404)
    return row


@bp.route("/notifications")
@login_required()
def notifications_page():
    if not _feature_enabled("reminders"):
        abort(404)
    conn = db()
    generate_followup_notifications(conn)
    if session.get("role") == "admin":
        rows = conn.execute(
            "SELECT n.*, c.name AS client_name, c.phone AS client_phone, u.email AS broker_email "
            "FROM notifications n LEFT JOIN clients c ON c.id=n.client_id "
            "LEFT JOIN users u ON u.id=n.user_id ORDER BY n.created_at DESC, n.id DESC LIMIT 100"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT n.*, c.name AS client_name, c.phone AS client_phone, u.email AS broker_email "
            "FROM notifications n LEFT JOIN clients c ON c.id=n.client_id "
            "LEFT JOIN users u ON u.id=n.user_id WHERE n.user_id=? "
            "ORDER BY n.created_at DESC, n.id DESC LIMIT 100",
            (session["user_id"],),
        ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        digits, _err = normalize_phone(d.get("client_phone") or "")
        d["whatsapp_url"] = f"https://wa.me/{digits}" if digits else ""
        items.append(d)
    conn.close()
    return render_template("notifications.html", notifications=items)


@bp.route("/notifications/<int:notification_id>/seen", methods=["POST"])
@login_required()
def notification_seen(notification_id):
    if not _feature_enabled("reminders"):
        abort(404)
    conn = db()
    row = _notification_or_404(conn, notification_id)
    if row["status"] == "new":
        conn.execute("UPDATE notifications SET status='seen' WHERE id=?", (notification_id,))
        conn.commit()
    conn.close()
    return redirect(url_for("notifications_page"))


@bp.route("/notifications/<int:notification_id>/handle", methods=["POST"])
@login_required()
def notification_handle(notification_id):
    if not _feature_enabled("reminders"):
        abort(404)
    conn = db()
    row = _notification_or_404(conn, notification_id)
    conn.execute("UPDATE notifications SET status='handled' WHERE id=?", (notification_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("notifications_page"))
