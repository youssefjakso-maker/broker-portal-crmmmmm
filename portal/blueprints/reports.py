"""Broker Portal v20 — reports blueprint: report pages and export."""
import json

from flask import Blueprint, abort, render_template, request, send_file, session

try:
    from fpdf import FPDF as _FPDF
except ImportError:  # pragma: no cover - fpdf2 is in requirements.txt
    _FPDF = None

from ..auth import login_required, log_audit
from ..core import _feature_enabled
from ..db import db
from ..reports import (
    _build_report_pdf,
    _build_xlsx,
    _report_data,
    _report_export_rows,
    _report_filters,
)
from ..utils import clean

bp = Blueprint("reports", __name__)

@bp.route("/reports")
@login_required()
def reports():
    if not _feature_enabled("reports"):
        abort(404)
    conn = db()
    from_date, to_date, broker_id, project = _report_filters()
    data = _report_data(conn, from_date, to_date, broker_id, project)
    brokers = conn.execute(
        "SELECT id, email FROM users WHERE role='broker' AND active=1 ORDER BY email"
    ).fetchall() if session.get("role") == "admin" else []
    scope = " AND c.assigned_to=?" if broker_id else ""
    scope_args = (broker_id,) if broker_id else ()
    projects = [r[0] for r in conn.execute(
        "SELECT DISTINCT c.project FROM clients c WHERE c.project IS NOT NULL AND c.project != ''"
        + scope + " ORDER BY c.project", scope_args).fetchall()]
    conn.close()
    return render_template("reports.html", data=data, brokers=brokers, projects=projects,
                           from_date=from_date.isoformat(), to_date=to_date.isoformat(),
                           broker_id=broker_id, project=project)


@bp.route("/reports/export")
@bp.route("/reports/export.pdf")
@login_required()
def reports_export():
    if not _feature_enabled("reports"):
        abort(404)
    kind = clean(request.args.get("kind")) or "clients"
    # The /reports/export.pdf alias is always a PDF; the plain route takes
    # ?format= (xlsx or pdf).
    if request.path.endswith("/export.pdf"):
        fmt = "pdf"
    else:
        fmt = (clean(request.args.get("format")) or "xlsx").lower()
    if kind not in ("clients", "opportunities", "sales"):
        abort(400, description="Unknown export kind.")
    if fmt not in ("xlsx", "pdf"):
        abort(400, description="Unknown export format.")
    conn = db()
    from_date, to_date, broker_id, project = _report_filters()
    data = _report_data(conn, from_date, to_date, broker_id, project)
    headers, rows = _report_export_rows(conn, kind, data)
    log_audit(conn, "Exported report", "report", None,
              json.dumps({"kind": kind, "format": fmt, "from": from_date.isoformat(),
                          "to": to_date.isoformat(), "broker_id": broker_id,
                          "project": project, "rows": len(rows)}))
    conn.commit()
    stamp = f"{from_date.isoformat()}_to_{to_date.isoformat()}"
    if fmt == "xlsx":
        buf = _build_xlsx(headers, rows)
        conn.close()
        return send_file(buf, as_attachment=True,
                         download_name=f"broker-report-{kind}-{stamp}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    # PDF path (v19): a real downloadable PDF generated server-side with
    # fpdf2. The old printable-HTML page (reports_print.html) is no longer
    # served here; English labels only, see _pdf_safe_text.
    if _FPDF is None:
        conn.close()
        abort(503, description="PDF export needs fpdf2; install requirements.txt.")
    buf = _build_report_pdf(kind, data, headers, rows, from_date, to_date)
    conn.close()
    return send_file(buf, as_attachment=True,
                     download_name=f"broker-report-{kind}-{stamp}.pdf",
                     mimetype="application/pdf")
