"""Broker Portal v20 — admin blueprint: uploads, versions, users, audit,
manual projects, update intelligence, client import/duplicates."""
import hmac
import json
import sqlite3
import traceback
import uuid
from pathlib import Path

from flask import (
    Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file,
    session, url_for,
)
from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

from ..auth import login_required, log_audit
from ..core import DATA, FEATURES, UPLOADS, _feature_enabled, reminder_token, upload_log
from ..db import db
from ..i18n import current_lang, t, terr
from ..mail import send_mail
from ..reminders import run_reminder_job
from ..intelligence import (
    analyze_update_text,
    parse_project_summary,
    update_summary_text,
)
from ..inventory import fetch_live_inventory, import_workbook, row_to_listing
from ..inventory import _attachments_for_project
from ..matching import run_saved_matches
from ..utils import (
    allowed_team_email_domains,
    canonical_unit_type,
    clean,
    is_allowed_team_email,
    is_valid_email,
    listing_uid,
    norm_header,
    normalize_location,
    normalize_name,
    normalize_phone_key,
    normalize_unit,
    parse_additional_fields,
    split_numeric_range,
    utc_now_naive,
)

bp = Blueprint("admin", __name__)

@bp.route('/admin/update-intelligence', methods=['GET','POST'])
@login_required('admin')
def update_intelligence():
    conn=db()
    inventory,_=fetch_live_inventory(conn)
    if request.method=='POST':
        source_text=clean(request.form.get('source_text'))
        if not source_text:
            conn.close(); flash(t("flash.paste_whatsapp", current_lang()), "error")
            return redirect(url_for('update_intelligence'))
        summary=analyze_update_text(source_text, inventory)
        now=utc_now_naive().isoformat()
        cur=conn.execute('INSERT INTO update_intelligence(source_text,summary_json,created_by,created_at) VALUES(?,?,?,?)',
                          (source_text,json.dumps(summary,ensure_ascii=False),session.get('user_id'),now))
        conn.execute('INSERT INTO audit_logs(actor_id,action,entity_type,entity_id,details,created_at) VALUES(?,?,?,?,?,?)',
                     (session.get('user_id'),'UPDATE_INTELLIGENCE_ANALYZED','update_intelligence',str(cur.lastrowid),
                      json.dumps({'updates_detected':summary['updates_detected'],'projects_affected':summary['projects_affected']}),now))
        conn.commit(); conn.close()
        return render_template('update_intelligence.html', inventory=inventory, summary=summary,
                               summary_text=update_summary_text(summary), source_text=source_text, history=[])
    history=conn.execute('SELECT ui.*,u.email AS creator FROM update_intelligence ui LEFT JOIN users u ON u.id=ui.created_by ORDER BY ui.id DESC LIMIT 12').fetchall()
    conn.close()
    return render_template('update_intelligence.html',inventory=inventory,summary=None,summary_text='',source_text='',history=history)


def create_manual_unit(conn, project_row, form):
    unit_type=clean(form.get("unit_type"))
    if not unit_type:
        raise ValueError("Unit type is required.")
    price_raw=clean(form.get("total_price"))
    m2_raw=clean(form.get("price_m2"))
    space_raw=clean(form.get("space"))
    pmin,pmax,pwarn=split_numeric_range(price_raw,"price")
    mmin,mmax,mwarn=split_numeric_range(m2_raw,"price_m2")
    smin,smax,swarn=split_numeric_range(space_raw,"space")
    # The manual form intentionally accepts a descriptive price/m² such as "Villa".
    if pwarn and price_raw and price_raw.lower() not in {"call for price","by request","tba","n/a","sold out","no info"}:
        raise ValueError("Enter a numeric total price/range (for example 5M or 4M-6M), or leave it blank.")
    if swarn and space_raw and space_raw.lower() not in {"by request","tba","n/a","no info"}:
        raise ValueError("Enter a valid size or range (for example 150 or 120-160).")
    if m2_raw and mwarn and m2_raw.lower() not in {"villa","townhouse","twin house","chalet","apartment","admin","res","by request","tba","n/a","no info"}:
        raise ValueError("Enter a valid price/m² or leave it blank.")
    original={
        "Source":"Manual", "Unit Type":unit_type, "Total Price":price_raw,
        "Price by meter":m2_raw, "Space":space_raw,
        "Payment Plan":clean(form.get("payment_plan")), "Delivery":clean(form.get("delivery")),
        "Finishing":clean(form.get("finishing")), "Maintenance":clean(form.get("maintenance")),
        "Project Location":project_row["project_location"], "Company Location":project_row["company_location"]
    }
    original.update(parse_additional_fields(form.get("additional_fields", "")))
    cur=conn.execute("""INSERT INTO listings(
        version_id,source_sheet,source_row,original_json,developer,project,location,
        price_m2_min,price_m2_max,total_price_min,total_price_max,space_min,space_max,
        payment_plan,unit_type,delivery,finishing,maintenance,project_location,company_location,
        normalized_developer,normalized_project,normalized_location,normalized_unit_type,
        manual_json,source_type,manual_project_id,created_by,updated_by,listing_uid,unit_type_canonical
    ) VALUES(NULL,'Manual',NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, '{}','manual',?,?,?,?,?)""",
        (json.dumps(original,ensure_ascii=False),project_row["developer"],project_row["project"],project_row["location"],
         mmin,mmax,pmin,pmax,smin,smax,clean(form.get("payment_plan")),unit_type,clean(form.get("delivery")),
         clean(form.get("finishing")),clean(form.get("maintenance")),project_row["project_location"],project_row["company_location"],
         normalize_name(project_row["developer"]),normalize_name(project_row["project"]),normalize_location(project_row["location"]),
         normalize_unit(unit_type),project_row["id"],session["user_id"],session["user_id"],
         listing_uid({"original":original,"developer":project_row["developer"],"project":project_row["project"],"location":project_row["location"],"unit_type":unit_type,"space_min":smin,"space_max":smax,"project_location":project_row["project_location"],"company_location":project_row["company_location"]}),
         canonical_unit_type(unit_type))
    )  # close execute
    return cur.lastrowid


@bp.route("/admin/projects/new",methods=["GET","POST"])
@login_required("admin")
def admin_new_project():
    # Project creation is intentionally AI-first. Manual correction happens in the AI review/edit flow.
    return redirect(url_for("admin_ai_project_import"))


@bp.route("/admin/projects/ai-import", methods=["GET", "POST"])
@login_required("admin")
def admin_ai_project_import():
    if request.method == "POST":
        source_text = clean(request.form.get("source_text"))
        if not source_text:
            flash(t("flash.paste_summary", current_lang()), "error")
            return render_template("ai_project_import.html", draft=None, source_text="")
        draft = parse_project_summary(source_text)
        return render_template("ai_project_import.html", draft=draft, source_text=source_text)
    return render_template("ai_project_import.html", draft=None, source_text="")


@bp.route("/admin/projects/ai-create", methods=["POST"])
@login_required("admin")
def admin_ai_project_create():
    f = request.form
    project, developer, location = clean(f.get("project")), clean(f.get("developer")), clean(f.get("location"))
    if not project or not developer or not location:
        flash(t("flash.ai_create_required", current_lang()), "error")
        return redirect(url_for("admin_ai_project_import"))
    try:
        count = int(f.get("unit_count", "0"))
        if count < 0 or count > 100: raise ValueError
    except ValueError:
        flash(t("flash.invalid_unit_count", current_lang()), "error")
        return redirect(url_for("admin_ai_project_import"))
    now = utc_now_naive().isoformat()
    conn = db()
    try:
        cur = conn.execute("""INSERT INTO manual_projects(project,developer,location,project_location,company_location,description,created_by,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (project,developer,location,clean(f.get("project_location")),clean(f.get("company_location")),clean(f.get("description")),session["user_id"],now,now))
        project_id = cur.lastrowid
        project_row = conn.execute("SELECT * FROM manual_projects WHERE id=?", (project_id,)).fetchone()
        created_units = 0
        for i in range(count):
            unit_data = {key: clean(f.get(f"units-{i}-{key}")) for key in ["unit_type","space","total_price","price_m2","payment_plan","delivery","finishing","maintenance","additional_fields"]}
            if not unit_data["unit_type"] and not unit_data["space"] and not unit_data["total_price"]:
                continue
            if not unit_data["unit_type"]: unit_data["unit_type"] = "Apartment"
            unit_id = create_manual_unit(conn, project_row, unit_data)
            # Preserve the source line that informed this draft unit.
            source_line = clean(f.get(f"units-{i}-source_line"))
            if source_line:
                row = conn.execute("SELECT original_json FROM listings WHERE id=?", (unit_id,)).fetchone()
                original = json.loads(row["original_json"] or "{}")
                original["AI Import Source"] = source_line
                conn.execute("UPDATE listings SET original_json=? WHERE id=?", (json.dumps(original, ensure_ascii=False), unit_id))
            created_units += 1
        log_audit(conn, "Created project with AI import review", "project", project_id,
                  f"{project} / {developer} / {location}; {created_units} units; source pasted and admin-confirmed")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.close()
        flash(t("flash.project_not_created", current_lang()), "error")
        return redirect(url_for("admin_ai_project_import"))
    conn.close()
    flash(t("flash.project_created_review", current_lang()).format(count=created_units), "success")
    return redirect(url_for("admin_manual_project", project_id=project_id))


@bp.route("/admin/projects/<int:project_id>")
@login_required("admin")
def admin_manual_project(project_id):
    conn=db()
    project=conn.execute("SELECT * FROM manual_projects WHERE id=?",(project_id,)).fetchone()
    if not project:
        conn.close(); abort(404)
    units=conn.execute("SELECT * FROM listings WHERE source_type='manual' AND manual_project_id=? ORDER BY id DESC",(project_id,)).fetchall()
    units=[row_to_listing(x) for x in units]
    attachments=_attachments_for_project(conn, project_id)
    conn.close()
    return render_template("manual_project_detail.html",project=project,units=units,attachments=attachments)


@bp.route("/admin/projects/<int:project_id>/edit",methods=["POST"])
@login_required("admin")
def admin_edit_manual_project(project_id):
    conn=db(); p=conn.execute("SELECT * FROM manual_projects WHERE id=?",(project_id,)).fetchone()
    if not p:
        conn.close(); abort(404)
    f=request.form; project=clean(f.get("project")); developer=clean(f.get("developer")); location=clean(f.get("location"))
    if not project or not developer or not location:
        conn.close(); flash(t("flash.project_fields_required", current_lang()), "error")
        return redirect(url_for("admin_manual_project",project_id=project_id))
    def _opt_coord(name, lo, hi):
        raw=(f.get(name) or "").strip()
        if not raw:
            return None
        try:
            v=float(raw)
        except ValueError:
            return "invalid"
        return v if lo <= v <= hi else "invalid"
    lat=_opt_coord("lat", -90, 90); lng=_opt_coord("lng", -180, 180)
    if lat=="invalid" or lng=="invalid":
        conn.close(); flash(t("flash.coords_invalid", current_lang()), "error")
        return redirect(url_for("admin_manual_project",project_id=project_id))
    conn.execute("""UPDATE manual_projects SET project=?,developer=?,location=?,project_location=?,company_location=?,description=?,lat=?,lng=?,updated_at=? WHERE id=?""",
        (project,developer,location,clean(f.get("project_location")),clean(f.get("company_location")),clean(f.get("description")),lat,lng,utc_now_naive().isoformat(),project_id))
    # Keep project-level values synchronized to its units; unit-level overrides remain explicit.
    project_location=clean(f.get("project_location")); company_location=clean(f.get("company_location"))
    unit_rows=conn.execute("SELECT id,manual_json FROM listings WHERE source_type='manual' AND manual_project_id=?",(project_id,)).fetchall()
    for unit_row in unit_rows:
        unit_manual=json.loads(unit_row["manual_json"] or "{}")
        # These attributes belong to the project, so the parent project edit is authoritative.
        for field in ("project","developer","location","project_location","company_location"):
            unit_manual.pop(field,None)
        conn.execute("""UPDATE listings SET project=?,developer=?,location=?,project_location=?,company_location=?,
            normalized_project=?,normalized_developer=?,normalized_location=?,manual_json=?,updated_by=? WHERE id=?""",
            (project,developer,location,project_location,company_location,normalize_name(project),normalize_name(developer),
             normalize_location(location),json.dumps(unit_manual,ensure_ascii=False),session["user_id"],unit_row["id"]))
    log_audit(conn,"Updated manual project","project",project_id,f"{project} / {developer} / {location}")
    conn.commit(); conn.close(); flash(t("flash.project_updated", current_lang()), "success")
    return redirect(url_for("admin_manual_project",project_id=project_id))


@bp.route("/admin/projects/<int:project_id>/units/add",methods=["POST"])
@login_required("admin")
def admin_add_manual_unit(project_id):
    conn=db(); project=conn.execute("SELECT * FROM manual_projects WHERE id=? AND active=1",(project_id,)).fetchone()
    if not project:
        conn.close(); abort(404)
    try:
        unit_id=create_manual_unit(conn,project,request.form)
    except ValueError as exc:
        conn.close(); flash(terr(str(exc), current_lang()), "error")
        return redirect(url_for("admin_manual_project",project_id=project_id))
    log_audit(conn,"Added manual unit","listing",unit_id,f"Project: {project['project']}")
    conn.commit(); conn.close(); flash(t("flash.unit_added_inventory", current_lang()), "success")
    return redirect(url_for("admin_manual_project",project_id=project_id))


@bp.route("/admin/listings/<int:listing_id>/delete",methods=["POST"])
@login_required("admin")
def admin_delete_manual_unit(listing_id):
    conn=db()
    unit=conn.execute("SELECT * FROM listings WHERE id=? AND source_type='manual'",(listing_id,)).fetchone()
    if not unit:
        conn.close(); abort(404)
    linked=conn.execute("SELECT COUNT(*) FROM opportunities WHERE listing_id=?",(listing_id,)).fetchone()[0]
    if linked:
        conn.close(); flash(t("flash.unit_linked", current_lang()), "error")
        return redirect(url_for("admin_manual_project",project_id=unit["manual_project_id"]))
    log_audit(conn,"Deleted manual unit","listing",listing_id,unit["project"])
    conn.execute("DELETE FROM favorites WHERE listing_id=?",(listing_id,))
    conn.execute("DELETE FROM listings WHERE id=?",(listing_id,))
    conn.commit(); conn.close()
    flash(t("flash.manual_unit_deleted", current_lang()), "success")
    return redirect(url_for("admin_manual_project",project_id=unit["manual_project_id"]))


@bp.route("/admin/projects/<int:project_id>/archive",methods=["POST"])
@login_required("admin")
def admin_archive_manual_project(project_id):
    conn=db(); p=conn.execute("SELECT * FROM manual_projects WHERE id=?",(project_id,)).fetchone()
    if not p:
        conn.close(); abort(404)
    next_state=0 if p["active"] else 1
    conn.execute("UPDATE manual_projects SET active=?,updated_at=? WHERE id=?",(next_state,utc_now_naive().isoformat(),project_id))
    if next_state:
        conn.execute("UPDATE listings SET source_type='manual' WHERE manual_project_id=?",(project_id,))
        log_audit(conn,"Restored manual project","project",project_id,p["project"])
        flash(t("flash.project_restored", current_lang()), "success")
    else:
        log_audit(conn,"Archived manual project","project",project_id,p["project"])
        flash(t("flash.project_archived", current_lang()), "success")
    conn.commit(); conn.close()
    return redirect(url_for("admin"))


@bp.route("/admin/audit")
@login_required("admin")
def admin_audit():
    conn=db()
    rows=conn.execute("""SELECT a.*,u.email AS actor_email FROM audit_logs a
        LEFT JOIN users u ON u.id=a.actor_id ORDER BY a.id DESC LIMIT 300""").fetchall()
    conn.close()
    return render_template("audit.html",rows=rows)


@bp.route("/admin")
@login_required("admin")
def admin():
    conn=db()
    versions=conn.execute("SELECT v.*,u.email AS creator FROM versions v LEFT JOIN users u ON u.id=v.created_by ORDER BY v.id DESC").fetchall()
    users=conn.execute("SELECT id,email,role,active,created_at FROM users ORDER BY role,email").fetchall()
    inventory,live_version_row=fetch_live_inventory(conn)
    live_listings=inventory[:300]
    manual_projects=conn.execute("""SELECT p.*,u.email AS creator_email,COUNT(l.id) AS unit_count
        FROM manual_projects p LEFT JOIN users u ON u.id=p.created_by
        LEFT JOIN listings l ON l.manual_project_id=p.id AND l.source_type='manual'
        GROUP BY p.id ORDER BY p.active DESC,p.id DESC""").fetchall()
    client_count=conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
    audit_count=conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    broker_rates={r["user_id"]: r["commission_rate"] for r in conn.execute("SELECT user_id, commission_rate FROM broker_settings").fetchall()}
    backup_status = "No backup run yet — run backup_portal_v18.py (daily)."
    try:
        _log = DATA / "backup.log"
        if _log.exists():
            _lines = [ln.strip() for ln in _log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if _lines:
                backup_status = _lines[-1]
    except OSError:
        backup_status = "Backup log unreadable — check data/backup.log."
    conn.close()
    return render_template("admin.html",versions=versions,users=users,live_listings=live_listings,
                           manual_projects=manual_projects,client_count=client_count,audit_count=audit_count,
                           broker_rates=broker_rates, backup_status=backup_status)


@bp.route("/admin/upload", methods=["POST"])
@login_required("admin")
def upload():
    request_id = uuid.uuid4().hex[:10]
    version_id = None
    path = None
    upload_log(f"{request_id} request received")
    try:
        f = request.files.get("file")
        if not f or not f.filename or not f.filename.lower().endswith((".xlsx", ".xlsm")):
            upload_log(f"{request_id} rejected: missing/unsupported file")
            flash(t("flash.upload_xlsx", current_lang()), "error")
            return redirect(url_for("admin"))

        safe_name = Path(f.filename).name
        stored = f"{uuid.uuid4().hex}_{safe_name}"
        path = UPLOADS / stored
        upload_log(f"{request_id} saving file: {safe_name}")
        f.save(path)
        upload_log(f"{request_id} file saved: {path.stat().st_size} bytes")

        conn = db()
        try:
            cur = conn.execute(
                "INSERT INTO versions(filename,status,created_at,created_by) VALUES(?,?,?,?)",
                (safe_name, "draft", utc_now_naive().isoformat(), session["user_id"])
            )
            version_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        upload_log(f"{request_id} draft record created: version_id={version_id}")

        upload_log(f"{request_id} parser started")
        summary = import_workbook(path, version_id)
        upload_log(f"{request_id} parser finished: imported={summary['imported_rows']} warnings={summary['warnings']} serious={summary['serious_errors']}")

        audit_conn = db()
        try:
            log_audit(audit_conn, "Imported Excel draft", "version", version_id,
                      f"{safe_name} · {summary['imported_rows']} rows · {summary['serious_errors']} serious errors")
            audit_conn.commit()
        finally:
            audit_conn.close()
        upload_log(f"{request_id} audit saved; redirecting to version {version_id}")

        if summary["serious_errors"]:
            flash(t("flash.draft_serious", current_lang()).format(serious=summary['serious_errors']), "error")
        else:
            flash(t("flash.draft_imported", current_lang()).format(rows=summary['imported_rows'], warnings=summary['warnings']), "success")
        return redirect(url_for("version_detail", version_id=version_id))

    except Exception as exc:
        detail = traceback.format_exc()
        upload_log(f"{request_id} FAILED: {type(exc).__name__}: {exc}")
        upload_log(detail)
        # Keep the failed attempt visible in Import History, with its diagnostic.
        if version_id is not None:
            try:
                conn = db()
                try:
                    summary = {
                        "total_rows": 0, "imported_rows": 0, "rejected_rows": 0,
                        "warnings": 0, "info": 0, "serious_errors": 1,
                        "warning_messages": [], "info_messages": [],
                        "serious_messages": [f"Import failed ({request_id}): {type(exc).__name__}: {exc}"]
                    }
                    conn.execute("UPDATE versions SET serious_errors=1,summary_json=? WHERE id=?",
                                 (json.dumps(summary, ensure_ascii=False), version_id))
                    conn.commit()
                finally:
                    conn.close()
            except Exception as db_exc:
                upload_log(f"{request_id} could not mark failed draft: {db_exc}")
        flash(t("flash.import_failed", current_lang()), "error")
        return redirect(url_for("admin"))


@bp.route("/admin/upload-debug-log")
@login_required("admin")
def admin_upload_debug_log():
    log_path = DATA / "upload_debug.log"
    if not log_path.exists():
        flash(t("flash.no_diagnostics", current_lang()), "info")
        return redirect(url_for("admin"))
    return send_file(log_path, as_attachment=True, download_name="upload_debug.log")


@bp.route("/admin/version/<int:version_id>")
@login_required("admin")
def version_detail(version_id):
    conn=db()
    v=conn.execute("SELECT * FROM versions WHERE id=?",(version_id,)).fetchone()
    conn.close()
    if not v: abort(404)
    summary=json.loads(v["summary_json"] or "{}")
    return render_template("version.html", version=v, summary=summary)


def _repoint_references_to_version(conn, version_id):
    """Re-point favorites/opportunities from the currently live version's
    listings to version_id's listings, matched by listing_uid. Only
    re-points where the target version has a matching listing; otherwise
    the old reference is kept (never deleted). Must be called while the
    old version is still live and inside the caller's transaction, so the
    re-pointing commits (or rolls back) together with the status flip.
    Shared by publish and restore."""
    old_live = conn.execute("SELECT id, listing_uid FROM listings WHERE version_id=(SELECT id FROM versions WHERE status='live' ORDER BY id DESC LIMIT 1)").fetchall()
    old_map = {}
    for r in old_live:
        if r["listing_uid"]:
            old_map.setdefault(r["listing_uid"], []).append(r["id"])

    new_listings = conn.execute("SELECT id, listing_uid FROM listings WHERE version_id=?", (version_id,)).fetchall()
    new_map = {}
    for r in new_listings:
        if r["listing_uid"]:
            new_map[r["listing_uid"]] = r["id"]  # first wins

    for uid, old_ids in old_map.items():
        new_id = new_map.get(uid)
        if new_id is None:
            continue
        for old_id in old_ids:
            conn.execute("UPDATE favorites SET listing_id=? WHERE listing_id=?", (new_id, old_id))
            conn.execute("UPDATE opportunities SET listing_id=? WHERE listing_id=?", (new_id, old_id))


def _rerun_saved_matches(version_id):
    """Re-run saved Smart Match searches against the newly live inventory.
    Matching must never break a successful publish/restore, so failures
    are swallowed, exactly as publish did before this helper existed."""
    if FEATURES.get("saved_match"):
        try:
            mconn = db()
            try:
                run_saved_matches(mconn, version_id)
            finally:
                mconn.close()
        except Exception:
            pass


@bp.route("/admin/version/<int:version_id>/publish", methods=["POST"])
@login_required("admin")
def publish(version_id):
    conn=db()
    v=conn.execute("SELECT * FROM versions WHERE id=?",(version_id,)).fetchone()
    if not v: abort(404)
    if v["status"]!="draft":
        flash(t("flash.only_draft_publish", current_lang()), "error"); conn.close()
        return redirect(url_for("version_detail",version_id=version_id))
    if v["serious_errors"]>0:
        flash(t("flash.draft_serious_publish", current_lang()), "error"); conn.close()
        return redirect(url_for("version_detail",version_id=version_id))

    try:
        # Must run while the old version is still live: it captures the
        # old live listing uid -> id map before the status flip.
        _repoint_references_to_version(conn, version_id)
        conn.execute("UPDATE versions SET status='archived' WHERE status='live'")
        conn.execute("UPDATE versions SET status='live' WHERE id=?",(version_id,))

        log_audit(conn,"Published inventory version","version",version_id,v["filename"])
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.close()
        flash(t("flash.publish_failed", current_lang()), "error")
        return redirect(url_for("version_detail",version_id=version_id))
    conn.close()
    # v18: re-run saved Smart Match searches against the newly live inventory.
    # Matching must never break a successful publish.
    _rerun_saved_matches(version_id)
    flash(t("flash.draft_published", current_lang()), "success")
    return redirect(url_for("dashboard"))


@bp.route("/admin/version/<int:version_id>/restore", methods=["POST"])
@login_required("admin")
def restore(version_id):
    conn=db()
    v=conn.execute("SELECT * FROM versions WHERE id=?",(version_id,)).fetchone()
    if not v:
        conn.close(); abort(404)

    status = (v["status"] or "").strip().lower()
    if status == "live":
        # Safe no-op: already live. No audit entry, no record changes.
        conn.close()
        flash(t("flash.version_already_live", current_lang()), "success")
        return redirect(url_for("dashboard"))
    if status != "archived":
        conn.close()
        flash(t("flash.only_archived_restore", current_lang()), "error")
        return redirect(url_for("version_detail", version_id=version_id))

    # Resolve serious_errors from the column first, then the JSON summary as a
    # fallback. Fail safe if neither is readable/valid.
    serious = None
    try:
        serious = int(v["serious_errors"])
    except (TypeError, ValueError):
        serious = None
    if serious is None:
        try:
            summary = json.loads(v["summary_json"] or "{}")
            serious = int(summary.get("serious_errors", 0))
        except (TypeError, ValueError, json.JSONDecodeError):
            serious = None
    if serious is None:
        conn.close()
        flash(t("flash.restore_metadata_unreadable", current_lang()), "error")
        return redirect(url_for("version_detail", version_id=version_id))
    if serious > 0:
        conn.close()
        flash(t("flash.restore_serious", current_lang()), "error")
        return redirect(url_for("version_detail", version_id=version_id))

    # Count listings in the target version (for the empty-version notice).
    listing_count = conn.execute("SELECT COUNT(*) FROM listings WHERE version_id=?", (version_id,)).fetchone()[0]

    try:
        # Re-point favorites/opportunities from the currently live
        # version's listings to this version's listings by listing_uid,
        # exactly as publish does. Must run while the old version is
        # still live and inside this transaction.
        _repoint_references_to_version(conn, version_id)
        conn.execute("UPDATE versions SET status='archived' WHERE status='live'")
        conn.execute("UPDATE versions SET status='live' WHERE id=?",(version_id,))
        log_audit(conn,"Restored inventory version","version",version_id,v["filename"])
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.close()
        flash(t("flash.restore_failed", current_lang()), "error")
        return redirect(url_for("version_detail", version_id=version_id))
    conn.close()
    # Re-run saved Smart Match searches against the restored inventory,
    # exactly as publish does. Matching must never break a restore.
    _rerun_saved_matches(version_id)
    if listing_count == 0:
        flash(t("flash.restored_manual_only", current_lang()), "warning")
    else:
        flash(t("flash.restored_live", current_lang()), "success")
    return redirect(url_for("dashboard"))


@bp.route("/admin/users", methods=["POST"])
@login_required("admin")
def users():
    action=request.form.get("action")
    conn=db()
    if action=="create":
        email=clean(request.form.get("email")).lower()
        password=request.form.get("password","")
        role=clean(request.form.get("role")).lower() or "broker"
        if not email or not password:
            flash(t("flash.email_password_required", current_lang()), "error")
        elif role not in ("admin", "broker"):
            flash(t("flash.choose_role", current_lang()), "error")
        elif not is_valid_email(email):
            flash(t("flash.valid_email", current_lang()), "error")
        elif not is_allowed_team_email(email):
            flash(t("flash.team_domain", current_lang()).format(domains=", ".join(allowed_team_email_domains())), "error")
        elif len(password) < 10:
            flash(t("flash.broker_pwd_length", current_lang()), "error")
        else:
            try:
                cur=conn.execute("INSERT INTO users(email,password_hash,role,created_at,must_change_password) VALUES(?,?,?,?,1)",
                             (email,generate_password_hash(password),role,utc_now_naive().isoformat()))
                log_audit(conn,"Created admin account" if role=="admin" else "Created broker account","user",cur.lastrowid,email)
                conn.commit(); flash(t("flash.admin_created" if role=="admin" else "flash.broker_created", current_lang()), "success")
            except sqlite3.IntegrityError:
                flash(t("flash.email_exists", current_lang()), "error")
    elif action=="email":
        uid = request.form.get("user_id", type=int)
        if uid is None or uid <= 0:
            flash(t("flash.invalid_user_selected", current_lang()), "error")
        else:
            target=conn.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            new_email=clean(request.form.get("email")).lower()
            if target is None:
                flash(t("flash.user_not_found", current_lang()), "error")
            elif new_email == (target["email"] or "").lower():
                flash(t("flash.email_already_current", current_lang()), "error")
            elif clean(request.form.get("email_confirm")).lower() != new_email:
                flash(t("flash.email_mismatch", current_lang()), "error")
            elif not is_valid_email(new_email):
                flash(t("flash.valid_email", current_lang()), "error")
            elif not is_allowed_team_email(new_email):
                flash(t("flash.team_domain", current_lang()).format(domains=", ".join(allowed_team_email_domains())), "error")
            elif conn.execute("SELECT id FROM users WHERE email=? AND id!=?",(new_email,uid)).fetchone():
                flash(t("flash.email_exists", current_lang()), "error")
            else:
                # Email change only: password and must_change_password are untouched.
                conn.execute("UPDATE users SET email=? WHERE id=?",(new_email,uid))
                log_audit(conn,"Changed user email","user",uid,f"{target['email']} -> {new_email}")
                conn.commit(); flash(t("flash.email_updated", current_lang()), "success")
    elif action=="toggle":
        raw_uid = request.form.get("user_id", type=int)
        if raw_uid is None or raw_uid <= 0:
            flash(t("flash.invalid_broker_selected", current_lang()), "error")
        else:
            uid = raw_uid
            target=conn.execute("SELECT id,role,active FROM users WHERE id=?",(uid,)).fetchone()
            if target is None:
                flash(t("flash.user_not_found", current_lang()), "error")
            elif target["role"]=="admin" and target["active"] and _active_admin_count(conn) <= 1:
                # Checked before the self-guard: the last active admin can
                # only ever be toggled by themselves, so this must fire first
                # for the sole-admin case to report the real reason.
                flash(t("flash.cannot_deactivate_last_admin", current_lang()), "error")
            elif uid == session["user_id"]:
                flash(t("flash.cannot_deactivate_self", current_lang()), "error")
            else:
                conn.execute("UPDATE users SET active=1-active WHERE id=?",(uid,))
                log_audit(conn,"Changed admin account status" if target["role"]=="admin" else "Changed broker account status","user",uid)
                conn.commit()
                flash(t("flash.user_status_updated", current_lang()), "success")
    elif action=="password":
        uid = request.form.get("user_id", type=int)
        if uid is None or uid <= 0:
            flash(t("flash.invalid_broker_selected", current_lang()), "error")
            conn.close()
            return redirect(url_for("dashboard"))
        pw=request.form.get("password","")
        target=conn.execute("SELECT id,role,active FROM users WHERE id=?",(uid,)).fetchone()
        if target is None:
            flash(t("flash.user_not_found", current_lang()), "error")
        elif len(pw) < 10:
            flash(t("flash.broker_pwd_length", current_lang()), "error")
        elif target["role"]=="admin" and target["active"] and _active_admin_count(conn) <= 1:
            flash(t("flash.cannot_reset_last_admin", current_lang()), "error")
        else:
            updated=conn.execute("UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?",(generate_password_hash(pw),uid))
            if updated.rowcount:
                log_audit(conn,"Reset admin password" if target["role"]=="admin" else "Reset broker password","user",uid)
                conn.commit(); flash(t("flash.password_updated", current_lang()), "success")
            else:
                flash(t("flash.broker_not_found", current_lang()), "error")
    conn.close()
    return redirect(url_for("dashboard"))


def _active_admin_count(conn):
    """Number of active admin accounts. Guards toggle/password of the last one."""
    return conn.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]


def _parse_client_import(path):
    """Read a client workbook. Returns (rows, errors); rows are dicts."""
    wb = load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    headers = [norm_header(v) for v in next(rows_iter, [])]
    idx = {}
    for col, h in enumerate(headers):
        if h in ("name", "phone", "budget", "location", "unit type", "status", "temperature", "notes", "email"):
            idx.setdefault(h, col)
    rows, errors = [], []
    for lineno, r in enumerate(rows_iter, start=2):
        if r is None or all(v is None or str(v).strip() == "" for v in r):
            continue
        def _get(key):
            i = idx.get(key)
            return clean(r[i]) if i is not None and i < len(r) and r[i] is not None else ""
        name, phone = _get("name"), _get("phone")
        if not name or not phone:
            errors.append(f"Row {lineno}: name and phone are required.")
            continue
        # Task 5: optional email column; format check only, never the
        # team-accounts domain rule. An invalid email rejects the row.
        email = _get("email")
        if email and not is_valid_email(email):
            errors.append(f"Row {lineno}: email address is not valid.")
            continue
        rows.append({"name": name, "phone": phone, "budget": _get("budget"),
                     "location": _get("location"), "unit_type": _get("unit type"),
                     "status": _get("status") or "Pending",
                     "temperature": _get("temperature") or "Warm",
                     "notes": _get("notes"), "email": email, "line": lineno})
    return rows, errors


def _client_duplicates(conn, rows):
    """Match draft rows against existing clients by normalised phone key."""
    existing = conn.execute("SELECT id, name, phone FROM clients").fetchall()
    by_key = {}
    for c in existing:
        by_key.setdefault(normalize_phone_key(c["phone"]), []).append(c)
    dups = []
    for row in rows:
        hits = by_key.get(normalize_phone_key(row["phone"]), [])
        if hits:
            row["is_duplicate"] = True
            dups.append({"row": row, "existing": dict(hits[0])})
        else:
            row["is_duplicate"] = False
    return dups


@bp.route("/admin/clients/import", methods=["GET"])
@login_required("admin")
def client_import_page():
    if not _feature_enabled("client_import"):
        abort(404)
    return render_template("client_import.html", draft=None)


@bp.route("/admin/clients/import", methods=["POST"])
@login_required("admin")
def client_import_upload():
    if not _feature_enabled("client_import"):
        abort(404)
    f = request.files.get("file")
    if not f or not f.filename:
        flash(t("flash.choose_excel_first", current_lang()), "error")
        return redirect(url_for("client_import_page"))
    if not f.filename.lower().endswith((".xlsx", ".xlsm")):
        flash(t("flash.only_xlsx_accepted", current_lang()), "error")
        return redirect(url_for("client_import_page"))
    saved = UPLOADS / f"client-import-{uuid.uuid4().hex}.xlsx"
    f.save(saved)
    session["client_import_file"] = saved.name
    try:
        rows, errors = _parse_client_import(saved)
    except Exception as exc:
        flash(t("flash.workbook_unreadable", current_lang()), "error")
        return redirect(url_for("client_import_page"))
    conn = db()
    try:
        dups = _client_duplicates(conn, rows)
    finally:
        conn.close()
    draft = {"rows": rows, "errors": errors, "duplicates": dups}
    return render_template("client_import.html", draft=draft)


@bp.route("/admin/clients/import/confirm", methods=["POST"])
@login_required("admin")
def client_import_confirm():
    if not _feature_enabled("client_import"):
        abort(404)
    name = session.get("client_import_file")
    if not name:
        flash(t("flash.no_import_draft", current_lang()), "error")
        return redirect(url_for("client_import_page"))
    path = UPLOADS / name
    if not path.exists():
        flash(t("flash.draft_file_gone", current_lang()), "error")
        return redirect(url_for("client_import_page"))
    selected = {int(x) for x in request.form.getlist("import_row") if str(x).isdigit()}
    rows, _errors = _parse_client_import(path)
    now = utc_now_naive().isoformat()
    conn = db()
    imported = 0
    try:
        for i, row in enumerate(rows):
            if i not in selected:
                continue
            conn.execute(
                "INSERT INTO clients(broker_id,name,phone,email,project,budget,unit_type,notes,status,temperature,"
                "preferred_location,preferred_unit_type,created_at,updated_at,created_by,assigned_to) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (session["user_id"], row["name"], row["phone"], row.get("email") or "", "", row["budget"], row["unit_type"],
                 row["notes"], row["status"], row["temperature"], row["location"], row["unit_type"],
                 now, now, session["user_id"], session["user_id"]))
            imported += 1
        log_audit(conn, "Imported clients from Excel", "client", None, f"{imported} clients")
        conn.commit()
    finally:
        conn.close()
    session.pop("client_import_file", None)
    flash(t("flash.clients_imported", current_lang()).format(count=imported), "success")
    return redirect(url_for("clients"))


def find_duplicate_clients(conn):
    """Groups of existing clients sharing a normalised phone key (2+ members)."""
    rows = conn.execute("SELECT id, name, phone, assigned_to FROM clients ORDER BY id").fetchall()
    groups = {}
    for r in rows:
        groups.setdefault(normalize_phone_key(r["phone"]), []).append(dict(r))
    return [g for g in groups.values() if len(g) > 1]


@bp.route("/admin/clients/duplicates", methods=["GET"])
@login_required("admin")
def client_duplicates():
    if not _feature_enabled("client_import"):
        abort(404)
    conn = db()
    try:
        groups = find_duplicate_clients(conn)
        brokers = conn.execute("SELECT id, email FROM users WHERE role='broker' AND active=1 ORDER BY email").fetchall()
    finally:
        conn.close()
    return render_template("client_duplicates.html", groups=groups, brokers=brokers)


@bp.route("/admin/clients/<int:client_id>/merge", methods=["POST"])
@login_required("admin")
def merge_client(client_id):
    if not _feature_enabled("client_import"):
        abort(404)
    target_id = request.form.get("target_id", type=int)
    conn = db()
    try:
        src = conn.execute("SELECT * FROM clients WHERE id=?", (client_id,)).fetchone()
        tgt = conn.execute("SELECT * FROM clients WHERE id=?", (target_id,)).fetchone() if target_id else None
        if not src or not tgt or src["id"] == tgt["id"]:
            conn.close()
            abort(404)
        conn.execute("UPDATE opportunities SET client_id=? WHERE client_id=?", (tgt["id"], src["id"]))
        conn.execute("UPDATE activities SET client_id=? WHERE client_id=?", (tgt["id"], src["id"]))
        conn.execute("UPDATE saved_searches SET client_id=? WHERE client_id=?", (tgt["id"], src["id"]))
        conn.execute("UPDATE notifications SET client_id=? WHERE client_id=?", (tgt["id"], src["id"]))
        conn.execute("DELETE FROM client_locations WHERE client_id=?", (src["id"],))
        conn.execute("DELETE FROM clients WHERE id=?", (src["id"],))
        log_audit(conn, "Merged duplicate client", "client", tgt["id"],
                  f"Merged #{src['id']} ({src['name']}) into #{tgt['id']} ({tgt['name']}); opportunities and activities moved, source deleted by admin choice.")
        conn.commit()
    finally:
        conn.close()
    flash(t("flash.clients_merged", current_lang()).format(src=src['name'], tgt=tgt['name']), "success")
    return redirect(url_for("client_duplicates"))


@bp.route("/internal/reminders/run", methods=["POST"])
def run_reminders():
    """Run the follow-up reminder job; called by the free external cron.

    Authenticated ONLY by the X-Reminder-Token header, compared with
    hmac.compare_digest against BROKER_PORTAL_REMINDER_TOKEN (see
    portal.core.reminder_token). No login session and no CSRF token:
    csrf_protect exempts this endpoint by name. Without the correct
    token -> 401. When no token is configured, or the `email` feature
    flag is off -> 404 (the endpoint does not exist). The token is
    never logged. Runs inside a request context, so the broker mails
    carry absolute client links. Returns the job counters as JSON.
    """
    token = reminder_token()
    if not _feature_enabled("email") or not token:
        abort(404)
    sent = request.headers.get("X-Reminder-Token", "")
    if not hmac.compare_digest(sent, token):
        abort(401)
    return jsonify(run_reminder_job(mailer=send_mail))
