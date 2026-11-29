"""Broker Portal v20 — reports: period/filters/data helpers, XLSX and PDF export."""
import os
import re
from datetime import datetime, timezone
from io import BytesIO

from flask import abort, request, session
from openpyxl import Workbook

try:
    from fpdf import FPDF as _FPDF
except ImportError:  # pragma: no cover - fpdf2 is in requirements.txt
    _FPDF = None

from .core import CAIRO_TZ, cairo_day_utc_bounds, cairo_now, display_dt
from .utils import (
    clean,
    format_money,
    parse_budget_text,
    parse_number_token,
    utc_now_naive,
    utc_now_sql,
)

def _broker_sales_target():
    """Sales target in EGP; configurable via BROKER_PORTAL_SALES_TARGET (default 10,000,000)."""
    raw = os.environ.get("BROKER_PORTAL_SALES_TARGET")
    if raw and raw.strip():
        n = parse_number_token(raw)
        if n and n > 0:
            return n
    return 10_000_000



# ============================================================ v18: reports & reminders
# --- shared money parsing (same logic as dashboard's local _money) ---
def _money_value(v):
    """Parse an offered-price/budget string to a float (EGP), like dashboard _money."""
    if v is None:
        return 0.0
    a, _b = parse_budget_text(v)
    if a is not None:
        return float(a)
    n = parse_number_token(v)
    if n is not None:
        return float(n)
    nums = re.findall(r"\d+(?:\.\d+)?", str(v).replace(",", ""))
    return float(nums[0]) if nums else 0.0



# --- reports ----------------------------------------------------------
def _parse_report_period():
    """(from_date, to_date) Cairo dates from ?from=&to=; default: current Cairo month to date."""
    today = cairo_now().date()
    default_from = today.replace(day=1)
    from_raw = clean(request.args.get("from"))
    to_raw = clean(request.args.get("to"))
    try:
        from_date = datetime.strptime(from_raw, "%Y-%m-%d").date() if from_raw else default_from
    except ValueError:
        from_date = default_from
    try:
        to_date = datetime.strptime(to_raw, "%Y-%m-%d").date() if to_raw else today
    except ValueError:
        to_date = today
    if from_date > to_date:
        from_date, to_date = to_date, from_date
    return from_date, to_date


def _report_filters():
    """Validated report filters: (from_date, to_date, broker_id or None, project or '')."""
    from_date, to_date = _parse_report_period()
    broker_id = None
    if session.get("role") == "admin":
        broker_id = request.args.get("broker", type=int)
    else:
        broker_id = session.get("user_id")
    project = clean(request.args.get("project"))
    return from_date, to_date, broker_id, project


def _report_bounds(from_date, to_date):
    start, _ = cairo_day_utc_bounds(from_date.isoformat())
    _, end = cairo_day_utc_bounds(to_date.isoformat())
    return start, end


def _report_data(conn, from_date, to_date, broker_id, project):
    """Scoped report aggregates for the given filters."""
    start, end = _report_bounds(from_date, to_date)
    now_sql = utc_now_sql()
    scope = " AND c.assigned_to=?" if broker_id else ""
    scope_args = (broker_id,) if broker_id else ()
    proj = " AND c.project=?" if project else ""
    proj_args = (project,) if project else ()
    # Clients created in the period.
    clients_count = conn.execute(
        "SELECT COUNT(*) AS n FROM clients c WHERE datetime(c.created_at) >= datetime(?) "
        "AND datetime(c.created_at) < datetime(?)" + scope + proj,
        (start, end) + scope_args + proj_args,
    ).fetchone()["n"]
    clients = conn.execute(
        "SELECT c.*, owner.email AS broker_email FROM clients c "
        "LEFT JOIN users owner ON owner.id=c.assigned_to "
        "WHERE datetime(c.created_at) >= datetime(?) AND datetime(c.created_at) < datetime(?)"
        + scope + proj + " ORDER BY c.id",
        (start, end) + scope_args + proj_args,
    ).fetchall()
    # Opportunities (by status) created in the period.
    opp_proj = " AND o.project=?" if project else ""
    opp_rows = conn.execute(
        "SELECT o.*, c.name AS client_name, c.assigned_to AS broker_id, owner.email AS broker_email "
        "FROM opportunities o JOIN clients c ON c.id=o.client_id "
        "LEFT JOIN users owner ON owner.id=c.assigned_to "
        "WHERE datetime(o.created_at) >= datetime(?) AND datetime(o.created_at) < datetime(?)"
        + scope + opp_proj + " ORDER BY o.id",
        (start, end) + scope_args + proj_args,
    ).fetchall()
    by_status = {}
    for o in opp_rows:
        by_status[o["status"] or "New"] = by_status.get(o["status"] or "New", 0) + 1
    # Follow-ups: completed in the period vs currently overdue (in scope).
    completed = conn.execute(
        "SELECT COUNT(*) AS n FROM activities a JOIN clients c ON c.id=a.client_id "
        "WHERE a.activity_type='Follow-up Completed' "
        "AND datetime(a.created_at) >= datetime(?) AND datetime(a.created_at) < datetime(?)"
        + scope + proj,
        (start, end) + scope_args + proj_args,
    ).fetchone()["n"]
    overdue = conn.execute(
        "SELECT COUNT(*) AS n FROM clients c WHERE c.followup_at IS NOT NULL AND c.followup_at != '' "
        "AND datetime(c.followup_at) <= datetime(?) AND c.status NOT IN ('Closed','Not Interested')"
        + scope + proj,
        (now_sql,) + scope_args + proj_args,
    ).fetchone()["n"]
    # Sales: Won opportunities whose last update/creation falls in the period (Cairo dates),
    # valued with the same money parsing as the dashboard.
    won_rows = [o for o in opp_rows if (o["status"] or "") == "Won"]
    sales_rows = []
    sales_value = 0.0
    for o in won_rows:
        ts = o["updated_at"] or o["created_at"]
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            cairo_day = dt.astimezone(CAIRO_TZ).date()
        except Exception:
            continue
        if not (from_date <= cairo_day <= to_date):
            continue
        value = _money_value(o["offered_price"])
        sales_value += value
        d = dict(o)
        d["sales_value"] = value
        sales_rows.append(d)
    target = _broker_sales_target()
    return {
        "from_date": from_date, "to_date": to_date, "broker_id": broker_id, "project": project,
        "clients_count": clients_count, "clients": clients,
        "opportunities": opp_rows, "opportunities_by_status": by_status,
        "followups_completed": completed, "followups_overdue": overdue,
        "sales_rows": sales_rows, "sales_value": sales_value,
        "sales_target": target,
        "sales_target_pct": min(100, round((sales_value / target) * 100)) if target else 0,
    }


def _report_export_rows(conn, kind, data):
    """(headers, rows) for an export kind, from already-scoped report data."""
    if kind == "clients":
        headers = ["ID", "Name", "Phone", "Project", "Status", "Temperature", "Broker", "Follow-up (Cairo)", "Created (Cairo)"]
        rows = [[c["id"], c["name"], c["phone"], c["project"] or "", c["status"],
                 c["temperature"] or "", c["broker_email"] or "",
                 display_dt(c["followup_at"]) if c["followup_at"] else "",
                 display_dt(c["created_at"])] for c in data["clients"]]
    elif kind == "opportunities":
        headers = ["ID", "Client", "Project", "Unit", "Offered price", "Status", "Temperature", "Broker", "Created (Cairo)"]
        rows = [[o["id"], o["client_name"], o["project"] or "", o["unit_label"] or "",
                 o["offered_price"] or "", o["status"], o["temperature"] or "",
                 o["broker_email"] or "", display_dt(o["created_at"])] for o in data["opportunities"]]
    elif kind == "sales":
        headers = ["ID", "Client", "Project", "Offered price", "Value (EGP)", "Status", "Broker", "Updated (Cairo)"]
        rows = [[o["id"], o["client_name"], o["project"] or "", o["offered_price"] or "",
                 o["sales_value"], o["status"], o["broker_email"] or "",
                 display_dt(o["updated_at"] or o["created_at"])] for o in data["sales_rows"]]
    else:
        abort(400, description="Unknown export kind.")
    return headers, rows


def _xlsx_safe_text(value):
    """Neutralise Excel formula injection for one exported cell value.

    A string whose stripped form starts with ``=``, ``+``, ``-`` or ``@``
    (or that itself starts with a tab/CR, which Excel trims before
    looking at the next character) would be interpreted as a formula
    when the workbook is opened. Prefixing with ``'`` makes Excel treat
    it as literal text. Non-strings pass through unchanged.
    """
    if not isinstance(value, str):
        return value
    if value[:1] in ("\t", "\r") or value.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _build_xlsx(headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([_xlsx_safe_text(h) for h in headers])
    for r in rows:
        ws.append([_xlsx_safe_text(v) for v in r])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _pdf_safe_text(value):
    """Text safe for the PDF's built-in Helvetica (cp1252) font.

    v19 PDF limitation — Arabic is NOT rendered in PDFs: fpdf2 does no Arabic
    shaping or bidi, and the built-in font cannot encode Arabic at all
    (it raises FPDFUnicodeEncodingException). Verified 2026-11-24 with
    fpdf2 2.9.0: Noto Naskh Arabic loads, but without shaping the glyphs
    render disconnected / in the wrong order and no visual check can confirm
    correct output, so Arabic is not attempted. Any character outside cp1252
    becomes '?'; the PDF itself carries this note. Use the Excel export for
    full Arabic text.
    """
    if value is None:
        return ""
    return str(value).encode("cp1252", errors="replace").decode("cp1252")


def _build_report_pdf(kind, data, headers, rows, from_date, to_date):
    """Real server-side PDF for a report (fpdf2, pure Python, no system deps).

    English labels only (see _pdf_safe_text for the Arabic limitation). The
    summary carries the same counts/totals as the on-screen report
    (_report_data): clients in period, opportunities by status, follow-ups
    completed vs overdue, sales value vs monthly target. The table is the
    same rows as the Excel export for this kind. Returns a BytesIO of PDF.
    """
    if _FPDF is None:
        raise RuntimeError("fpdf2 is not installed; install requirements.txt to enable PDF export.")
    pdf = _FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_title(f"Broker Portal - {kind} report")
    pdf.set_author("Broker Portal")
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(text=_pdf_safe_text(f"Broker Portal - {kind.title()} report"),
            new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.cell(text=f"Period (Cairo): {from_date.isoformat()} to {to_date.isoformat()}",
            new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    by_status = data["opportunities_by_status"] or {}
    opp_total = sum(by_status.values())
    summary = [
        f"Clients in period: {data['clients_count']}",
        f"Opportunities in period: {opp_total}",
    ]
    for status in sorted(by_status):
        summary.append(f"Opportunities - {status}: {by_status[status]}")
    summary.append(f"Follow-ups completed: {data['followups_completed']}")
    summary.append(f"Follow-ups overdue: {data['followups_overdue']}")
    summary.append(
        f"Sales value (Won, in period): {format_money(data['sales_value'])} EGP "
        f"vs monthly target {format_money(data['sales_target'])} EGP "
        f"({data['sales_target_pct']}%)")
    for line in summary:
        pdf.cell(text=_pdf_safe_text(line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("Helvetica", "I", 9)
    pdf.cell(text="Note: Arabic text is not rendered in this PDF export; "
                 "Arabic characters appear as '?'. Use the Excel export for full Arabic text.",
            new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    if rows:
        pdf.set_font("Helvetica", size=9)
        ncols = len(headers)
        col_widths = tuple([100.0 / ncols] * ncols)
        with pdf.table(col_widths=col_widths, text_align="LEFT") as table:
            header = table.row()
            for h in headers:
                header.cell(_pdf_safe_text(h))
            for r in rows:
                row = table.row()
                for v in r:
                    row.cell(_pdf_safe_text(v))
    else:
        pdf.set_font("Helvetica", size=11)
        pdf.cell(text="No rows in this report.", new_x="LMARGIN", new_y="NEXT")
    buf = BytesIO(bytes(pdf.output()))
    buf.seek(0)
    return buf
