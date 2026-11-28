"""Broker Portal v18 — follow-up notifications (extracted from app.py).

Self-contained: Cairo day bounds and display formatting are computed here
with zoneinfo so this module has no import cycle back into app.py.
app.py re-exports generate_followup_notifications; behaviour is unchanged.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

CAIRO_TZ = ZoneInfo("Africa/Cairo")


def _coerce_now_utc(now_utc):
    if now_utc is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    if isinstance(now_utc, datetime):
        dt = now_utc
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    dt = datetime.fromisoformat(str(now_utc).replace("Z", ""))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _cairo_day_bounds(day_iso):
    d = datetime.strptime(str(day_iso), "%Y-%m-%d").date()
    nxt = d + timedelta(days=1)
    start = datetime(d.year, d.month, d.day, tzinfo=CAIRO_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=CAIRO_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    return start.isoformat(), end.isoformat()


def _display_dt(value):
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", ""))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CAIRO_TZ).strftime("%d %b %Y · %I:%M %p")
    except Exception:
        return str(value).replace("T", " ")[:16]


def generate_followup_notifications(conn, now_utc=None):
    """Create in-app follow-up notifications, one per (user, client, kind) per day.

    Kinds: 'followup_overdue' (followup_at <= now, client still open) and
    'followup_today' (followup_at later today, within today's Cairo bounds).
    Idempotent: a notification is skipped when one already exists for the same
    user + client + kind created within today's Cairo day. Returns the number
    of notifications created. Commits its own inserts.
    """
    now = _coerce_now_utc(now_utc)
    cairo_today = now.replace(tzinfo=timezone.utc).astimezone(CAIRO_TZ).date()
    day_start, day_end = _cairo_day_bounds(cairo_today.isoformat())
    now_iso = now.isoformat()
    created = 0
    rows = conn.execute(
        """SELECT c.id AS client_id, COALESCE(c.assigned_to, c.broker_id) AS user_id,
                  c.name, c.phone, c.project, c.followup_at
           FROM clients c
           WHERE c.followup_at IS NOT NULL AND c.followup_at != ''
             AND c.status NOT IN ('Closed','Not Interested')
             AND COALESCE(c.assigned_to, c.broker_id) IS NOT NULL"""
    ).fetchall()
    for r in rows:
        try:
            followup_dt = datetime.fromisoformat(str(r["followup_at"]).replace("Z", ""))
            if followup_dt.tzinfo is not None:
                followup_dt = followup_dt.astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            continue
        followup = str(r["followup_at"])
        day_start_dt = datetime.fromisoformat(day_start)
        day_end_dt = datetime.fromisoformat(day_end)
        if followup_dt <= now:
            kind = "followup_overdue"
            title = f"Follow-up overdue: {r['name']}"
            body = (f"{r['name']} — follow-up was due {_display_dt(followup)}"
                    + (f" · {r['project']}" if r["project"] else "")
                    + f" · {r['phone']}")
        elif day_start_dt <= followup_dt < day_end_dt:
            kind = "followup_today"
            title = f"Follow-up today: {r['name']}"
            body = (f"{r['name']} — follow-up at {_display_dt(followup)}"
                    + (f" · {r['project']}" if r["project"] else "")
                    + f" · {r['phone']}")
        else:
            continue
        exists = conn.execute(
            """SELECT 1 FROM notifications
               WHERE user_id=? AND client_id=? AND kind=?
                 AND datetime(created_at) >= datetime(?) AND datetime(created_at) < datetime(?)
               LIMIT 1""",
            (r["user_id"], r["client_id"], kind, day_start, day_end),
        ).fetchone()
        if exists:
            continue
        conn.execute(
            "INSERT INTO notifications(user_id, client_id, kind, title, body, status, created_at) "
            "VALUES(?,?,?,?,?,'new',?)",
            (r["user_id"], r["client_id"], kind, title, body, now_iso),
        )
        created += 1
    if created:
        conn.commit()
    return created


