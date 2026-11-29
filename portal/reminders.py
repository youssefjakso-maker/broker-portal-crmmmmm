"""Broker Portal — follow-up reminder emails (Task 6).

Sends one email to the broker and one to the client for every due
follow-up (followup_at <= now, client still open). Runs the in-system
notifications first (generate_followup_notifications), then the emails.

Idempotency: every attempt is recorded in email_deliveries, keyed by
(client_id, followup_at, recipient_kind, recipient_email) with a UNIQUE
constraint. Before each send we check for an existing 'sent' row; a
failed row is retried up to 3 attempts, then never tried again. An
empty/invalid recipient address is recorded once as 'skipped' and never
raises. One recipient's failure never aborts the rest of the job.

Bodies are bilingual (Arabic first, then English) and caller-composed,
per the Task 1 mail contract. The client email contains only the call
time, the project and the broker's contact email — never a portal link
and never internal data (no budget, no notes, no status).
"""
from datetime import datetime, timezone

from flask import url_for

from .core import display_dt
from .db import db
from .i18n import t
from .mail import send_mail
from .notifications import generate_followup_notifications
from .utils import coerce_now_utc as _coerce_now_utc, is_valid_email, utc_now_naive

MAX_ATTEMPTS = 3


def _client_link(client_id):
    """Absolute link to the client page; relative fallback when there is
    no request context (e.g. a scheduler/CLI invocation)."""
    try:
        return url_for("client_detail", client_id=client_id, _external=True)
    except RuntimeError:
        return f"/clients/{client_id}"


def _tel_uri(phone):
    return "tel:" + "".join(ch for ch in str(phone or "") if ch.isdigit() or ch == "+")


def _broker_body(client, followup_at, link):
    name = client["name"] or ""
    phone = client["phone"] or ""
    project = client["project"] or "—"
    when = display_dt(followup_at)
    return (
        "تذكير بمتابعة عميل\n\n"
        f"العميل: {name}\n"
        f"الهاتف: {phone}\n"
        f"رابط الاتصال: {_tel_uri(phone)}\n"
        f"المشروع: {project}\n"
        f"موعد المتابعة: {when} (بتوقيت القاهرة)\n\n"
        f"رابط العميل: {link}\n\n"
        "—\n\n"
        "Follow-up reminder\n\n"
        f"Client: {name}\n"
        f"Phone: {phone}\n"
        f"Call: {_tel_uri(phone)}\n"
        f"Project: {project}\n"
        f"Follow-up at: {when} (Cairo time)\n\n"
        f"Client page: {link}"
    )


def _client_body(client, followup_at, broker_email):
    name = client["name"] or ""
    project = client["project"] or "—"
    when = display_dt(followup_at)
    contact_ar = f"للتواصل مع الوسيط: {broker_email}\n" if broker_email else ""
    contact_en = f"To reach your broker: {broker_email}\n" if broker_email else ""
    return (
        "تذكير بمكالمتك المجدولة\n\n"
        f"مرحبًا {name}،\n"
        "هذه رسالة تذكير بمكالمتك المجدولة معنا.\n\n"
        f"موعد المكالمة: {when} (بتوقيت القاهرة)\n"
        f"المشروع: {project}\n"
        f"{contact_ar}\n"
        "—\n\n"
        "Reminder of your scheduled call\n\n"
        f"Hello {name},\n"
        "This is a reminder of your scheduled call with us.\n\n"
        f"Call time: {when} (Cairo time)\n"
        f"Project: {project}\n"
        f"{contact_en}"
    )


def _existing_row(conn, client_id, followup_at, kind, email):
    return conn.execute(
        "SELECT * FROM email_deliveries WHERE client_id=? AND followup_at=? "
        "AND recipient_kind=? AND recipient_email=?",
        (client_id, followup_at, kind, email),
    ).fetchone()


def _send_one(conn, client, kind, email, followup_at, broker_email, now_iso, mailer):
    """Attempt one recipient. Returns 'emailed', 'skipped', 'failed', or
    None when a previous run already settled this recipient (sent,
    skipped, or failed 3 times) and there is nothing new to count."""
    existing = _existing_row(conn, client["id"], followup_at, kind, email)
    if existing is not None:
        if existing["status"] in ("sent", "skipped"):
            return None
        if existing["attempts"] >= MAX_ATTEMPTS:
            return None
    if not is_valid_email(email):
        if existing is None:
            conn.execute(
                "INSERT INTO email_deliveries(client_id, followup_at, "
                "recipient_kind, recipient_email, status, attempts, error, "
                "created_at) VALUES(?,?,?,?, 'skipped', 0, '', ?)",
                (client["id"], followup_at, kind, email, now_iso),
            )
        return "skipped"

    if kind == "broker":
        subject = t("mail.reminder_broker_subject").format(name=client["name"] or "")
        body = _broker_body(client, followup_at, _client_link(client["id"]))
    else:
        subject = t("mail.reminder_client_subject")
        body = _client_body(client, followup_at, broker_email)

    try:
        mailer(email, subject, body)
    except Exception as exc:
        error = str(exc)
        if existing is None:
            conn.execute(
                "INSERT INTO email_deliveries(client_id, followup_at, "
                "recipient_kind, recipient_email, status, attempts, error, "
                "created_at) VALUES(?,?,?,?, 'failed', 1, ?, ?)",
                (client["id"], followup_at, kind, email, error, now_iso),
            )
        else:
            conn.execute(
                "UPDATE email_deliveries SET status='failed', "
                "attempts=attempts+1, error=? WHERE id=?",
                (error, existing["id"]),
            )
        return "failed"

    if existing is None:
        conn.execute(
            "INSERT INTO email_deliveries(client_id, followup_at, "
            "recipient_kind, recipient_email, status, attempts, error, "
            "sent_at, created_at) VALUES(?,?,?,?, 'sent', 1, '', ?, ?)",
            (client["id"], followup_at, kind, email, now_iso, now_iso),
        )
    else:
        conn.execute(
            "UPDATE email_deliveries SET status='sent', attempts=attempts+1, "
            "error='', sent_at=? WHERE id=?",
            (now_iso, existing["id"]),
        )
    return "emailed"


def send_due_followup_reminders(conn, now_utc=None, mailer=send_mail):
    """Send reminder emails for all due follow-ups.

    Due = followup_at <= now and status not Closed / Not Interested.
    Creates the in-system follow-up notifications first, then sends a
    broker email and a client email per due client. Returns
    {"emailed": n, "skipped": n, "failed": n} counting this run only.
    """
    now = _coerce_now_utc(now_utc)
    generate_followup_notifications(conn, now_utc=now)
    counts = {"emailed": 0, "skipped": 0, "failed": 0}
    now_iso = utc_now_naive().isoformat()
    rows = conn.execute(
        """SELECT c.*, u.email AS broker_email
           FROM clients c
           LEFT JOIN users u ON u.id = COALESCE(c.assigned_to, c.broker_id)
           WHERE c.followup_at IS NOT NULL AND c.followup_at != ''
             AND c.status NOT IN ('Closed','Not Interested')
           ORDER BY c.followup_at"""
    ).fetchall()
    for r in rows:
        try:
            followup_dt = datetime.fromisoformat(str(r["followup_at"]).replace("Z", ""))
            if followup_dt.tzinfo is not None:
                followup_dt = followup_dt.astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            continue
        if followup_dt > now:
            continue
        followup_at = str(r["followup_at"])
        broker_email = (r["broker_email"] or "").strip()
        client_email = (r["email"] or "").strip()
        for kind, email in (("broker", broker_email), ("client", client_email)):
            outcome = _send_one(conn, r, kind, email, followup_at,
                                broker_email, now_iso, mailer)
            if outcome is not None:
                counts[outcome] += 1
        conn.commit()
    conn.commit()
    return counts


def run_reminder_job(now_utc=None, mailer=send_mail):
    """Single entry point for the reminder job: opens its own connection
    via db() and returns {"emailed": n, "skipped": n, "failed": n}."""
    conn = db()
    try:
        return send_due_followup_reminders(conn, now_utc=now_utc, mailer=mailer)
    finally:
        conn.close()
