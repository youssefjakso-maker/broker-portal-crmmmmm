"""Broker Portal v20 — dashboard blueprint."""
from datetime import datetime, timezone

from flask import Blueprint, render_template, session

from ..auth import login_required
from ..core import CAIRO_TZ, _feature_enabled, cairo_day_utc_bounds, cairo_now
from ..db import db
from ..inventory import build_project_groups, fetch_live_inventory
from ..notifications import generate_followup_notifications
from ..reports import _broker_sales_target, _money_value
from ..utils import parse_budget_text, parse_number_token, utc_now_sql

bp = Blueprint("dashboard", __name__)

@bp.route("/dashboard")
@login_required()
def dashboard():
    conn = db()
    if _feature_enabled("reminders"):
        generate_followup_notifications(conn)
    inventory, live = fetch_live_inventory(conn)
    groups = build_project_groups(inventory)
    stats = {
        "projects": len(groups), "listings": len(inventory),
        "warnings": (live["warnings"] if live else 0) or 0,
        "last_upload": live["created_at"] if live else "—",
        "last_status": live["status"] if live else "No Excel version"
    }

    # Use the project's established model: followup_at is stored as naive UTC;
    # Cairo-local boundaries are computed with cairo_day_utc_bounds().
    today = cairo_now().strftime("%Y-%m-%d")
    day_start, day_end = cairo_day_utc_bounds(today)
    now_utc = utc_now_sql()
    scope = "" if session.get("role") == "admin" else " AND c.assigned_to=?"
    scope_args = () if session.get("role") == "admin" else (session["user_id"],)
    clients_total = conn.execute("SELECT COUNT(*) AS n FROM clients c WHERE 1=1" + scope, scope_args).fetchone()["n"]
    followups_today = conn.execute(
        "SELECT COUNT(*) AS n FROM clients c WHERE c.followup_at IS NOT NULL AND c.followup_at >= ? AND c.followup_at < ? AND c.status NOT IN ('Closed','Not Interested')" + scope,
        (day_start, day_end) + scope_args
    ).fetchone()["n"]
    open_clients = conn.execute("SELECT COUNT(*) AS n FROM clients c WHERE c.status NOT IN ('Closed','Not Interested')" + scope, scope_args).fetchone()["n"]
    base = "SELECT c.*, owner.email AS broker_email, creator.email AS creator_email FROM clients c LEFT JOIN users owner ON owner.id=c.assigned_to LEFT JOIN users creator ON creator.id=c.created_by"
    due_clients = conn.execute(base + " WHERE c.followup_at IS NOT NULL AND datetime(c.followup_at)<=? AND c.status NOT IN ('Closed','Not Interested')" + scope + " ORDER BY datetime(c.followup_at) ASC LIMIT 8", (now_utc,) + scope_args).fetchall()
    upcoming_clients = conn.execute(base + " WHERE c.followup_at IS NOT NULL AND c.followup_at >= ? AND c.followup_at < ? AND datetime(c.followup_at)>? AND c.status NOT IN ('Closed','Not Interested')" + scope + " ORDER BY datetime(c.followup_at) ASC LIMIT 6", (day_start, day_end, now_utc) + scope_args).fetchall()
    recent_clients = conn.execute(base + (" WHERE c.assigned_to=?" if scope else "") + " ORDER BY c.id DESC LIMIT 6", scope_args).fetchall()
    favorite_count = conn.execute("SELECT COUNT(*) AS n FROM favorites WHERE user_id=?", (session["user_id"],)).fetchone()["n"]
    opp_scope = "" if session.get("role") == "admin" else " AND c.assigned_to=?"
    opp_args = () if session.get("role") == "admin" else (session["user_id"],)
    pipeline = {}
    pipeline["Hot"] = conn.execute("SELECT COUNT(*) AS n FROM clients c WHERE c.temperature='Hot' AND c.status NOT IN ('Closed','Not Interested')" + scope, scope_args).fetchone()["n"]
    pipeline["Viewing"] = conn.execute("SELECT COUNT(*) AS n FROM clients c WHERE c.status='Viewing'" + scope, scope_args).fetchone()["n"]
    pipeline["Negotiation"] = conn.execute("SELECT COUNT(*) AS n FROM clients c WHERE c.status='Negotiation'" + scope, scope_args).fetchone()["n"]
    month_prefix=cairo_now().strftime("%Y-%m")
    won_rows = conn.execute("SELECT o.offered_price, o.updated_at, o.created_at FROM opportunities o JOIN clients c ON c.id=o.client_id WHERE o.status='Won'" + opp_scope, opp_args).fetchall()
    def _in_cairo_month(r):
        ts = r["updated_at"] or r["created_at"]
        if not ts:
            return False
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(CAIRO_TZ).strftime("%Y-%m") == month_prefix
        except Exception:
            return False
    won_rows = [r for r in won_rows if _in_cairo_month(r)]
    sales_value = sum(_money_value(r["offered_price"]) for r in won_rows)
    target=_broker_sales_target()
    target_pct=min(100, round((sales_value/target)*100)) if target else 0
    conn.close()
    stats["sales_value"] = sales_value; stats["target"] = target; stats["target_pct"] = target_pct; stats["pipeline"] = pipeline
    return render_template("dashboard.html", stats=stats, clients_total=clients_total,
                           followups_today=followups_today, open_clients=open_clients,
                           due_clients=due_clients, upcoming_clients=upcoming_clients,
                           recent_clients=recent_clients, favorite_count=favorite_count)
