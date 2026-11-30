"""Broker Portal v20 — clients blueprint: clients, opportunities, Kanban,
saved searches, attachments, search, notifications and AI assist."""
import json

from pathlib import Path

from flask import (
    Blueprint, abort, flash, jsonify, redirect, render_template, request,
    send_file, session, url_for,
)

from ..ai import (
    followup_message as _followup_msg,
)
from ..ai import (
    lead_seriousness_score as _lead_score,
)
from ..ai import (
    match_message as _match_msg,
)
from ..auth import login_required, log_audit
from ..core import (
    FEATURES,
    UPLOADS,
    _feature_enabled,
    _feature_or_404,
    cairo_day_utc_bounds,
    cairo_local_to_utc_naive,
    cairo_now,
)
from ..db import db
from ..i18n import current_lang, t, terr
from ..inventory import (
    _attachments_for_listing,
    _attachments_for_project,
    _save_attachment_file,
    client_locations_for,
    fetch_live_inventory,
    location_options_for_inventory,
    row_to_listing,
)
from ..matching import (
    _parse_offered_amount,
    broker_commission_rate,
    recommendation_score,
    recommendation_window_for,
)
from ..utils import (
    clean,
    format_money,
    is_valid_email,
    normalize_location,
    normalize_name,
    normalize_phone,
    normalize_text,
    normalize_unit,
    parse_budget_text,
    parse_space_text,
    utc_now_naive,
    utc_now_sql,
)

bp = Blueprint("clients", __name__)

def get_client_or_404(client_id):
    conn=db()
    extra="" if session.get("role")=="admin" else " AND c.assigned_to=?"
    args=(client_id,) if session.get("role")=="admin" else (client_id,session["user_id"])
    c=conn.execute("""SELECT c.*, owner.email AS broker_email, owner.role AS owner_role, creator.email AS creator_email
        FROM clients c LEFT JOIN users owner ON owner.id=c.assigned_to
        LEFT JOIN users creator ON creator.id=c.created_by
        WHERE c.id=?"""+extra,args).fetchone()
    if not c:
        conn.close(); abort(404)
    return conn,c


@bp.route("/api/search")
@login_required()
def global_search():
    q=clean(request.args.get("q"))
    if len(q)<2: return jsonify({"results":[]})
    nq=normalize_text(q); like=f"%{nq}%"
    conn=db(); inventory,live=fetch_live_inventory(conn)
    results=[]
    for item in inventory:
        hay=" ".join([item.get(k) or "" for k in ["project","developer","location","unit_type","normalized_location","normalized_project","normalized_developer"]]).lower()
        if nq in hay:
            results.append({"kind":"Unit","title":item.get("project") or "Project","meta":f'{item.get("normalized_location") or item.get("location") or "Location not specified"}, {item.get("unit_type") or "Listing"}, {item.get("price_display_compact") or "Price on request"}',"url":url_for("listing_detail",listing_id=item["id"])})
            if len(results)>=8: break
    seen=set()
    for item in inventory:
        dev=item.get("normalized_developer") or ""
        if nq in dev.lower() and dev not in seen:
            seen.add(dev); results.append({"kind":"Developer","title":dev,"meta":"Search this developer","url":url_for("projects",developer=dev)})
    if session.get("role")=="admin":
        clients=conn.execute("SELECT id,name,phone FROM clients WHERE lower(name) LIKE ? OR phone LIKE ? ORDER BY id DESC LIMIT 5",(like,like)).fetchall()
    else:
        clients=conn.execute("SELECT id,name,phone FROM clients WHERE assigned_to=? AND (lower(name) LIKE ? OR phone LIKE ?) ORDER BY id DESC LIMIT 5",(session["user_id"],like,like)).fetchall()
    for c in clients:
        results.append({"kind":"Client","title":c["name"],"meta":c["phone"],"url":url_for("client_detail",client_id=c["id"])})
    conn.close(); return jsonify({"results":results[:15]})


@bp.route("/clients/<int:client_id>")
@login_required()
def client_detail(client_id):
    conn,c=get_client_or_404(client_id)
    # Work with a mutable copy so multi-location and new fields can be attached.
    c = dict(c)
    c["preferred_locations_list"] = client_locations_for(conn, client_id)
    if not c["preferred_locations_list"] and (c.get("preferred_location") or "").strip():
        c["preferred_locations_list"] = [c["preferred_location"]]
    opps=conn.execute("""SELECT o.*,l.project AS listing_project,l.unit_type,l.location,l.total_price_min,l.total_price_max
        FROM opportunities o LEFT JOIN listings l ON l.id=o.listing_id WHERE o.client_id=? ORDER BY o.id DESC""",(client_id,)).fetchall()
    saved_searches=[]
    if FEATURES.get("saved_match"):
        _ss_rows=conn.execute("SELECT * FROM saved_searches WHERE client_id=? ORDER BY id DESC",(client_id,)).fetchall()
        for _r in _ss_rows:
            _d=dict(_r)
            try: _d["locations_list"]=json.loads(_r["locations"] or "[]")
            except (ValueError, TypeError): _d["locations_list"]=[]
            try: _d["unit_types_list"]=json.loads(_r["unit_types"] or "[]")
            except (ValueError, TypeError): _d["unit_types_list"]=[]
            saved_searches.append(_d)
    acts=conn.execute("""SELECT a.*,u.email AS creator_email FROM activities a
        LEFT JOIN users u ON u.id=a.created_by WHERE a.client_id=? ORDER BY a.id DESC LIMIT 50""",(client_id,)).fetchall()
    brokers=conn.execute("SELECT id,email,active FROM users WHERE role='broker' AND (active=1 OR id=?) ORDER BY email",(c["assigned_to"],)).fetchall() if session.get("role")=="admin" else []
    inventory,live=fetch_live_inventory(conn)
    location_options=location_options_for_inventory(inventory)
    selected_location=normalize_location(c["preferred_location"] or "")
    # Preserve a previously entered area even if it is no longer in current inventory.
    if selected_location and selected_location != "No Info" and selected_location not in location_options:
        location_options=sorted(location_options+[selected_location], key=str.casefold)
    selected_unit_type=normalize_unit(c["preferred_unit_type"] or c["unit_type"] or "")
    window=recommendation_window_for(c)
    recs=[]
    if inventory:
        for item in inventory:
            score,reasons,band,eligible,near=recommendation_score(c,item,window)
            if eligible and score>=42:
                item["match_score"]=score
                item["match_reasons"]=reasons
                item["match_band"]=band
                item["match_near_budget"]=bool(near)
                item["match_exact"]=bool(band=="best" and not near)
                # Missing-information reasons for otherwise-included listings.
                if not (item.get("delivery") or "").strip():
                    reasons.append("Delivery not confirmed")
                if not (item.get("finishing") or "").strip():
                    reasons.append("Finishing not specified")
                if not (item.get("payment_plan") or "").strip():
                    reasons.append("Payment plan not provided")
                if item.get("space_min") is None and item.get("space_max") is None:
                    reasons.append("Size to confirm")
                item["match_reasons"]=reasons
                recs.append(item)
    # Exact (within-budget) matches outrank near-budget results.
    recs.sort(key=lambda x:(0 if x.get("match_exact") else 1, -x["match_score"], x.get("project","").lower(), x.get("id",0)))
    # Three groups only: Best Matches, Partial Matches, Near-Budget Alternatives.
    # The legacy "stretch" band is reassigned to Partial (it is the non-near,
    # non-best eligible fallback); no scoring or eligibility rule changes.
    recommendations={"best":[x for x in recs if x["match_band"]=="best"][:8],
                     "alternatives":[x for x in recs if x["match_band"] in ("alternative","stretch") and not x.get("match_near_budget")][:8],
                     "near":[x for x in recs if x["match_band"]=="alternative" and x.get("match_near_budget")][:8]}
    owner_name=c["broker_email"] or "Unassigned"
    creator_name=c["creator_email"] or owner_name
    phone_digits, _phone_err = normalize_phone(c["phone"])
    whatsapp_url=f"https://wa.me/{phone_digits}" if phone_digits else ""
    conn.close()
    return render_template("client_detail.html",client=c,opportunities=opps,activities=acts,
                           recommendations=recommendations,recommendation_window=window,
                           brokers=brokers,owner_name=owner_name,creator_name=creator_name,
                           whatsapp_url=whatsapp_url,location_options=location_options,
                           selected_location=selected_location,selected_unit_type=selected_unit_type,
                           client_locations=c["preferred_locations_list"],
                           saved_searches=saved_searches)


@bp.route("/clients/<int:client_id>/activity",methods=["POST"])
@login_required()
def add_activity(client_id):
    conn,c=get_client_or_404(client_id)
    body=clean(request.form.get("body"))
    typ=clean(request.form.get("activity_type")) or "Note"
    allowed={"Note","Call","WhatsApp","Offer","Viewing","Follow-up","Follow-up Completed"}
    if typ not in allowed: typ="Note"
    if body:
        now=utc_now_naive().isoformat()
        conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",(client_id,typ,body,now,session["user_id"]))
        log_audit(conn,"Added client activity","client",client_id,typ)
        conn.commit()
    conn.close()
    return redirect(url_for("client_detail",client_id=client_id))


@bp.route("/clients/<int:client_id>/opportunity",methods=["POST"])
@login_required()
def add_opportunity(client_id):
    conn,c=get_client_or_404(client_id)
    listing_id=request.form.get("listing_id",type=int)
    project=clean(request.form.get("project")); offered=clean(request.form.get("offered_price")); notes=clean(request.form.get("notes")); now=utc_now_naive().isoformat()
    if listing_id:
        r=conn.execute("""SELECT l.id FROM listings l LEFT JOIN versions v ON v.id=l.version_id
            WHERE l.id=? AND ((l.source_type='manual' AND EXISTS(
                SELECT 1 FROM manual_projects mp WHERE mp.id=l.manual_project_id AND mp.active=1
            )) OR (l.source_type!='manual' AND v.status='live'))""",(listing_id,)).fetchone()
        if not r:
            conn.close(); abort(404)
    conn.execute("INSERT INTO opportunities(client_id,listing_id,project,offered_price,status,temperature,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",(client_id,listing_id,project,offered,"New",c["temperature"] or "Warm",notes,now,now))
    conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",(client_id,"Offer",f"Added opportunity: {project or 'Property'} · {offered or 'Price not set'}",now,session["user_id"]))
    log_audit(conn,"Added opportunity","client",client_id,project)
    conn.commit(); conn.close()
    return redirect(url_for("client_detail",client_id=client_id))


@bp.route("/opportunities/<int:opportunity_id>/status",methods=["POST"])
@login_required()
def update_opportunity_status(opportunity_id):
    conn=db()
    o=conn.execute("SELECT * FROM opportunities WHERE id=?",(opportunity_id,)).fetchone()
    if not o:
        conn.close(); abort(404)
    client_id=o["client_id"]
    extra="" if session.get("role")=="admin" else " AND assigned_to=?"
    args=(client_id,) if session.get("role")=="admin" else (client_id,session["user_id"])
    allowed=conn.execute("SELECT id FROM clients WHERE id=?"+extra,args).fetchone()
    if not allowed:
        conn.close(); abort(404)
    payload = request.get_json(silent=True) if request.is_json else None
    if payload is not None:
        status=clean(payload.get("status"))
        rate_raw=payload.get("commission_rate")
    else:
        status=clean(request.form.get("status"))
        rate_raw=request.form.get("commission_rate")
    choices={"New","Interested","Units Sent","Viewing","Negotiation","Won","Lost"}
    if status not in choices: conn.close(); abort(400)
    now=utc_now_naive().isoformat()
    # v18: per-deal commission override (admin only); otherwise the
    # opportunity's stored rate, else the assigned broker's default rate.
    rate=None
    if rate_raw not in (None, "") and session.get("role")=="admin":
        try:
            rate=float(rate_raw)
            if rate < 0 or rate > 100: raise ValueError
        except (TypeError, ValueError):
            conn.close(); abort(400)
    commission_value=None
    log_body=f"Opportunity status changed to {status}"
    if status=="Won":
        if rate is None:
            rate=o["commission_rate"]
            if rate is None:
                broker_row=conn.execute("SELECT assigned_to FROM clients WHERE id=?",(client_id,)).fetchone()
                rate=broker_commission_rate(conn, broker_row["assigned_to"] if broker_row else None)
        amount=_parse_offered_amount(o["offered_price"] or "")
        if amount is not None:
            commission_value=round(amount * float(rate) / 100.0, 2)
            log_body=(f"Opportunity status changed to Won · Commission {float(rate):g}% = "
                      f"{format_money(commission_value)}")
        conn.execute("UPDATE opportunities SET status=?,updated_at=?,commission_rate=?,commission_value=? WHERE id=?",
                     (status,now,float(rate),commission_value,opportunity_id))
    else:
        if rate is not None:
            conn.execute("UPDATE opportunities SET status=?,updated_at=?,commission_rate=? WHERE id=?",
                         (status,now,float(rate),opportunity_id))
        else:
            conn.execute("UPDATE opportunities SET status=?,updated_at=? WHERE id=?",(status,now,opportunity_id))
    conn.execute("INSERT INTO activities(client_id,opportunity_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?,?)",(client_id,opportunity_id,"Opportunity Updated",log_body,now,session["user_id"]))
    log_audit(conn,"Updated opportunity","opportunity",opportunity_id,status)
    conn.commit(); conn.close()
    if payload is not None:
        return jsonify({"ok": True, "status": status, "commission_rate": rate, "commission_value": commission_value})
    return redirect(url_for("client_detail",client_id=client_id))




# ---------------------------------------------------------------------------
# v18 routes: Opportunity Kanban, Saved Smart Match, attachments
# ---------------------------------------------------------------------------
KANBAN_STATUSES = ["New", "Interested", "Units Sent", "Viewing", "Negotiation", "Won", "Lost"]


@bp.route("/opportunities/kanban")
@login_required()
def opportunities_kanban():
    _feature_or_404("kanban")
    conn = db()
    if session.get("role") == "admin":
        rows = conn.execute(
            """SELECT o.*, c.name AS client_name FROM opportunities o
               JOIN clients c ON c.id=o.client_id ORDER BY o.id DESC""").fetchall()
    else:
        rows = conn.execute(
            """SELECT o.*, c.name AS client_name FROM opportunities o
               JOIN clients c ON c.id=o.client_id WHERE c.assigned_to=? ORDER BY o.id DESC""",
            (session["user_id"],)).fetchall()
    conn.close()
    grouped = {st: [dict(r) for r in rows if (r["status"] or "New") == st] for st in KANBAN_STATUSES}
    return render_template("kanban.html", columns=KANBAN_STATUSES, grouped=grouped)


@bp.route("/clients/<int:client_id>/saved-search", methods=["POST"])
@login_required()
def save_saved_search(client_id):
    _feature_or_404("saved_match")
    conn, c = get_client_or_404(client_id)
    bmin, bmax = parse_budget_text(c["budget"] or "")
    locs = client_locations_for(conn, client_id)
    if not locs and (c["preferred_location"] or "").strip():
        locs = [c["preferred_location"]]
    unit_types = [clean(c["preferred_unit_type"] or c["unit_type"] or "")]
    unit_types = [u for u in unit_types if u]
    smin, smax = c["preferred_space_min"], c["preferred_space_max"]

    def _opt_float(name, default):
        raw = request.form.get(name)
        if raw is None or str(raw).strip() == "":
            return default
        try:
            return float(str(raw).replace(",", ""))
        except ValueError:
            return default

    bmin = _opt_float("budget_min", bmin)
    bmax = _opt_float("budget_max", bmax)
    smin = _opt_float("space_min", smin)
    smax = _opt_float("space_max", smax)
    form_locs = [x.strip() for x in (request.form.get("locations") or "").split(",") if x.strip()]
    if form_locs:
        locs = form_locs
    form_units = [x.strip() for x in (request.form.get("unit_types") or "").split(",") if x.strip()]
    if form_units:
        unit_types = form_units
    now = utc_now_naive().isoformat()
    existing = conn.execute("SELECT id FROM saved_searches WHERE client_id=?", (client_id,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE saved_searches SET budget_min=?, budget_max=?, locations=?, unit_types=?,
               space_min=?, space_max=?, updated_at=? WHERE id=?""",
            (bmin, bmax, json.dumps(locs), json.dumps(unit_types), smin, smax, now, existing["id"]))
        flash(t("flash.saved_search_updated", current_lang()), "success")
    else:
        conn.execute(
            """INSERT INTO saved_searches(client_id, owner_id, budget_min, budget_max, locations,
               unit_types, space_min, space_max, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (client_id, c["assigned_to"], bmin, bmax, json.dumps(locs), json.dumps(unit_types),
             smin, smax, now, now))
        flash(t("flash.saved_search_created", current_lang()), "success")
    conn.commit()
    conn.close()
    return redirect(url_for("client_detail", client_id=client_id))


@bp.route("/admin/brokers/<int:user_id>/commission", methods=["POST"])
@login_required("admin")
def set_broker_commission(user_id):
    _feature_or_404("kanban")
    conn = db()
    user = conn.execute("SELECT * FROM users WHERE id=? AND role='broker'", (user_id,)).fetchone()
    if not user:
        conn.close()
        abort(404)
    raw = request.form.get("commission_rate")
    try:
        rate = float(raw)
        if rate < 0 or rate > 100:
            raise ValueError
    except (TypeError, ValueError):
        conn.close()
        flash(t("flash.commission_range", current_lang()), "error")
        return redirect(url_for("admin"))
    conn.execute("INSERT INTO broker_settings(user_id, commission_rate) VALUES(?,?) "
                 "ON CONFLICT(user_id) DO UPDATE SET commission_rate=excluded.commission_rate",
                 (user_id, rate))
    log_audit(conn, "Set broker commission rate", "user", user_id, f"{rate}%")
    conn.commit()
    conn.close()
    flash(t("flash.commission_set", current_lang()).format(email=user['email'], rate=rate), "success")
    return redirect(url_for("admin"))


@bp.route("/project/<int:project_id>/attachments", methods=["POST"])
@login_required("admin")
def upload_project_attachment(project_id):
    _feature_or_404("attachments")
    conn = db()
    p = conn.execute("SELECT * FROM manual_projects WHERE id=? AND active=1", (project_id,)).fetchone()
    if not p:
        conn.close()
        abort(404)
    f = request.files.get("file")
    if not f or not f.filename:
        conn.close()
        flash(t("flash.choose_file", current_lang()), "error")
        return redirect(url_for("admin_manual_project", project_id=project_id))
    try:
        stored, ctype, size = _save_attachment_file(f)
    except ValueError as exc:
        conn.close()
        flash(terr(str(exc), current_lang()), "error")
        return redirect(url_for("admin_manual_project", project_id=project_id))
    conn.execute(
        "INSERT INTO attachments(kind,project_id,filename,original_name,content_type,size_bytes,uploaded_by,uploaded_at) "
        "VALUES('project',?,?,?,?,?,?,?)",
        (project_id, stored, Path(f.filename).name, ctype, size, session["user_id"], utc_now_naive().isoformat()))
    log_audit(conn, "Uploaded project attachment", "project", project_id, Path(f.filename).name)
    conn.commit()
    conn.close()
    flash(t("flash.file_uploaded", current_lang()), "success")
    return redirect(url_for("admin_manual_project", project_id=project_id))


@bp.route("/listing/<int:listing_id>/attachments", methods=["POST"])
@login_required("admin")
def upload_listing_attachment(listing_id):
    _feature_or_404("attachments")
    conn = db()
    visible = conn.execute(
        """SELECT l.id FROM listings l LEFT JOIN versions v ON v.id=l.version_id
           WHERE l.id=? AND ((l.source_type='manual' AND EXISTS(SELECT 1 FROM manual_projects mp
           WHERE mp.id=l.manual_project_id AND mp.active=1)) OR v.status='live')""",
        (listing_id,)).fetchone()
    if not visible:
        conn.close()
        abort(404)
    f = request.files.get("file")
    if not f or not f.filename:
        conn.close()
        flash(t("flash.choose_file", current_lang()), "error")
        return redirect(url_for("listing_detail", listing_id=listing_id))
    try:
        stored, ctype, size = _save_attachment_file(f)
    except ValueError as exc:
        conn.close()
        flash(terr(str(exc), current_lang()), "error")
        return redirect(url_for("listing_detail", listing_id=listing_id))
    conn.execute(
        "INSERT INTO attachments(kind,listing_id,filename,original_name,content_type,size_bytes,uploaded_by,uploaded_at) "
        "VALUES('listing',?,?,?,?,?,?,?)",
        (listing_id, stored, Path(f.filename).name, ctype, size, session["user_id"], utc_now_naive().isoformat()))
    log_audit(conn, "Uploaded listing attachment", "listing", listing_id, Path(f.filename).name)
    conn.commit()
    conn.close()
    flash(t("flash.file_uploaded", current_lang()), "success")
    return redirect(url_for("listing_detail", listing_id=listing_id))


@bp.route("/attachments/<int:attachment_id>")
@login_required()
def serve_attachment(attachment_id):
    _feature_or_404("attachments")
    conn = db()
    a = conn.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
    if not a:
        conn.close()
        abort(404)
    if session.get("role") != "admin":
        if a["kind"] == "project":
            ok = conn.execute("SELECT 1 FROM manual_projects WHERE id=? AND active=1",
                              (a["project_id"],)).fetchone()
        else:
            ok = conn.execute(
                """SELECT l.id FROM listings l LEFT JOIN versions v ON v.id=l.version_id
                   WHERE l.id=? AND ((l.source_type='manual' AND EXISTS(SELECT 1 FROM manual_projects mp
                   WHERE mp.id=l.manual_project_id AND mp.active=1)) OR v.status='live')""",
                (a["listing_id"],)).fetchone()
        if not ok:
            conn.close()
            abort(404)
    path = UPLOADS / a["filename"]
    conn.close()
    if not path.exists():
        abort(404)
    return send_file(path, mimetype=a["content_type"] or None, download_name=a["original_name"])


@bp.route("/attachments/<int:attachment_id>/delete", methods=["POST"])
@login_required("admin")
def delete_attachment(attachment_id):
    _feature_or_404("attachments")
    conn = db()
    a = conn.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
    if not a:
        conn.close()
        abort(404)
    conn.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
    log_audit(conn, "Deleted attachment", "attachment", attachment_id, a["original_name"])
    conn.commit()
    conn.close()
    try:
        (UPLOADS / a["filename"]).unlink(missing_ok=True)
    except OSError:
        pass
    flash(t("flash.attachment_deleted", current_lang()), "success")
    if a["kind"] == "project" and a["project_id"]:
        return redirect(url_for("admin_manual_project", project_id=a["project_id"]))
    if a["kind"] == "listing" and a["listing_id"]:
        return redirect(url_for("listing_detail", listing_id=a["listing_id"]))
    return redirect(url_for("dashboard"))


@bp.route("/clients")
@login_required()
def clients():
    conn=db()
    base="""SELECT c.*, owner.email AS broker_email, creator.email AS creator_email
        FROM clients c LEFT JOIN users owner ON owner.id=c.assigned_to
        LEFT JOIN users creator ON creator.id=c.created_by"""
    conditions=[]; args=[]
    if session.get("role") != "admin":
        conditions.append("c.assigned_to=?"); args.append(session["user_id"])
    q=clean(request.args.get("q"))
    status=clean(request.args.get("status"))
    temperature=clean(request.args.get("temperature"))
    follow=clean(request.args.get("follow"))
    if q:
        conditions.append("(lower(c.name) LIKE ? OR lower(c.phone) LIKE ? OR lower(COALESCE(c.project,'')) LIKE ?)")
        like=f"%{q.lower()}%"; args += [like,like,like]
    if status: conditions.append("c.status=?"); args.append(status)
    if temperature: conditions.append("c.temperature=?"); args.append(temperature)
    today = cairo_now().strftime("%Y-%m-%d")
    if follow == "today":
        s, e = cairo_day_utc_bounds(today)
        conditions.append("c.followup_at >= ? AND c.followup_at < ?")
        args += [s, e]
    where=(" WHERE " + " AND ".join(conditions)) if conditions else ""
    rows=conn.execute(base+where+" ORDER BY CASE WHEN c.followup_at IS NULL THEN 1 ELSE 0 END, datetime(c.followup_at) ASC,c.id DESC",args).fetchall()
    scope="" if session.get("role")=="admin" else " AND c.assigned_to=?"
    scope_args=() if session.get("role")=="admin" else (session["user_id"],)
    due=conn.execute(base+" WHERE c.followup_at IS NOT NULL AND datetime(c.followup_at)<=datetime('now') AND c.status NOT IN ('Closed','Not Interested')"+scope+" ORDER BY datetime(c.followup_at) ASC",scope_args).fetchall()
    s_today, e_today = cairo_day_utc_bounds(today)
    upcoming=conn.execute(base+" WHERE c.followup_at IS NOT NULL AND c.followup_at >= ? AND c.followup_at < ? AND datetime(c.followup_at)>datetime('now') AND c.status NOT IN ('Closed','Not Interested')"+scope+" ORDER BY datetime(c.followup_at) ASC",(s_today, e_today)+scope_args).fetchall()
    brokers=conn.execute("SELECT id,email FROM users WHERE role='broker' AND active=1 ORDER BY email").fetchall() if session.get("role")=="admin" else []
    inventory,_=fetch_live_inventory(conn); location_options=location_options_for_inventory(inventory)
    # Attach preferred locations list for display.
    def _attach(rows):
        out=[]
        for r in rows:
            d=dict(r)
            d["preferred_locations_list"]=client_locations_for(conn, r["id"])
            if not d["preferred_locations_list"] and (d.get("preferred_location") or "").strip():
                d["preferred_locations_list"]=[d["preferred_location"]]
            out.append(d)
        return out
    rows=_attach(rows); due=_attach(due); upcoming=_attach(upcoming)
    conn.close()
    # Batch 5 (Q16): a failed Add Client submit (invalid email) stashes the
    # submitted values + error flag in the session; pop them here so the
    # form re-renders with its values and the details section open.
    add_client_form = session.pop("add_client_form", {})
    add_client_email_error = session.pop("add_client_email_error", False)
    return render_template("clients.html",clients=rows,due_clients=due,upcoming_clients=upcoming,
                           prefill_project=request.args.get('project',''),brokers=brokers,location_options=location_options,
                           client_filters={"q":q,"status":status,"temperature":temperature,"follow":follow},
                           add_client_form=add_client_form,add_client_email_error=add_client_email_error)


@bp.route("/clients/add",methods=["POST"])
@login_required()
def add_client():
    f=request.form; name=clean(f.get("name")); phone=clean(f.get("phone"))
    if not name or not phone:
        flash(t("flash.client_name_phone_required", current_lang()), "error")
        return redirect(url_for("clients"))
    _digits, phone_err = normalize_phone(phone)
    if phone_err:
        flash(terr(phone_err, current_lang()), "error")
        return redirect(url_for("clients"))
    # Task 5: client email is optional, but when given it must be a valid
    # format. Format check only — the team-accounts gmail-domain rule never
    # applies to client emails.
    # Keys kept when the form re-renders after a validation error
    # (Batch 5 Q16; followup_at added with the Add Client follow-up field).
    _keep = ("name", "phone", "email", "budget", "preferred_space",
             "bedrooms", "notes", "preferred_locations_text", "bathrooms",
             "preferred_developer", "followup_at")
    email = clean(f.get("email"))
    if email and not is_valid_email(email):
        # Batch 5 (Q16): keep the submitted values instead of discarding the
        # whole form — the clients page re-renders them and opens the
        # "More details" section with the error next to the email field.
        session["add_client_form"] = {k: f.get(k, "") for k in _keep}
        session["add_client_email_error"] = True
        flash(t("flash.valid_email", current_lang()), "error")
        return redirect(url_for("clients"))
    now=utc_now_naive().isoformat()
    psmin,psmax=parse_space_text(f.get("preferred_space",""))
    followup_raw = clean(f.get("followup_at"))
    followup_utc, followup_err = cairo_local_to_utc_naive(followup_raw)
    if followup_err:
        session["add_client_form"] = {k: f.get(k, "") for k in _keep}
        flash(terr(followup_err, current_lang()), "error")
        return redirect(url_for("clients"))
    conn=db()
    if session.get("role")=="admin":
        assigned=request.form.get("assigned_to",type=int) or session["user_id"]
        valid=conn.execute("SELECT id,role FROM users WHERE id=? AND active=1",(assigned,)).fetchone()
        if not valid or (valid["role"] != "broker" and assigned != session["user_id"]):
            conn.close(); abort(400)
    else:
        assigned=session["user_id"]
    # Multiple preferred locations (searchable multi-select). Stored in junction table; first one mirrors preferred_location.
    locs = [clean(x) for x in (request.form.getlist("preferred_locations") or []) if clean(x)]
    single = clean(f.get("preferred_location"))
    if single and single not in locs:
        locs.append(single)
    text = clean(f.get("preferred_locations_text"))
    if text:
        for part in text.split(","):
            p = clean(part)
            if p and p not in locs:
                locs.append(p)
    primary_loc = locs[0] if locs else clean(f.get("preferred_location"))
    property_category = clean(f.get("property_category"))
    preferred_developer = clean(f.get("preferred_developer"))
    preferred_project = clean(f.get("preferred_project"))
    bathrooms = clean(f.get("bathrooms"))
    priority = clean(f.get("priority")) or "Normal"
    cur=conn.execute("""INSERT INTO clients(
        broker_id,name,phone,email,project,offered_price,budget,unit_type,notes,followup_at,status,source,temperature,
        preferred_location,preferred_unit_type,preferred_space_min,preferred_space_max,bedrooms,bathrooms,purpose,
        budget_flexibility,next_action,lost_reason,property_category,preferred_developer,preferred_project,priority,
        created_at,updated_at,created_by,assigned_to
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (assigned,name,phone,email,clean(f.get("project")),clean(f.get("offered_price")),clean(f.get("budget")),clean(f.get("unit_type")),
         clean(f.get("notes")),followup_utc,clean(f.get("status")) or "Pending",clean(f.get("source")),
         clean(f.get("temperature")) or "Warm",primary_loc,clean(f.get("preferred_unit_type")),
         psmin,psmax,clean(f.get("bedrooms")),bathrooms,clean(f.get("purpose")),clean(f.get("budget_flexibility")) or "Flexible",
         clean(f.get("next_action")) or "Follow Up",clean(f.get("lost_reason")),property_category,preferred_developer,preferred_project,priority,
         now,now,session["user_id"],assigned))
    client_id=cur.lastrowid
    for loc in locs:
        try:
            conn.execute("INSERT OR IGNORE INTO client_locations(client_id, location, created_at) VALUES(?,?,?)",
                         (client_id, loc, now))
        except Exception:
            pass
    conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",(client_id,"Lead Created","Lead added to CRM",now,session["user_id"]))
    # The project / offered price typed on the Add Client form becomes a real opportunity on the client's page.
    opp_project=clean(f.get("project")); opp_price=clean(f.get("offered_price"))
    if opp_project or opp_price:
        opp_listing=None
        if opp_project:
            inv,_live=fetch_live_inventory(conn)
            matches=[x for x in inv if x.get("normalized_project")==normalize_name(opp_project)]
            if len(matches)==1:
                opp_listing=matches[0]["id"]
        ocur=conn.execute("INSERT INTO opportunities(client_id,listing_id,project,offered_price,status,temperature,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (client_id,opp_listing,opp_project,opp_price,"New",clean(f.get("temperature")) or "Warm","",now,now))
        conn.execute("INSERT INTO activities(client_id,opportunity_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?,?)",
            (client_id,ocur.lastrowid,"Offer",f"Added opportunity: {opp_project or 'Property'} · {opp_price or 'Price not set'}",now,session["user_id"]))
    log_audit(conn,"Created client","client",client_id,f"Assigned to user {assigned}")
    conn.commit(); conn.close()
    return redirect(url_for("client_detail",client_id=client_id))


@bp.route("/clients/<int:client_id>/status",methods=["POST"])
@login_required()
def update_client_status(client_id):
    conn,c=get_client_or_404(client_id)
    status=clean(request.form.get("status"))
    allowed={"Pending","Contacted","Interested","Not Interested","Closed","Viewing","Negotiation"}
    if status not in allowed:
        conn.close(); abort(400)
    now=utc_now_naive().isoformat()
    conn.execute("UPDATE clients SET status=?,updated_at=? WHERE id=?",(status,now,client_id))
    log_audit(conn,"Updated client status","client",client_id,status)
    conn.commit(); conn.close()
    return redirect(url_for("clients"))


@bp.route("/clients/<int:client_id>/complete-followup",methods=["POST"])
@login_required()
def complete_followup(client_id):
    conn,c=get_client_or_404(client_id)
    now=utc_now_naive().isoformat()
    conn.execute("UPDATE clients SET followup_at=NULL,updated_at=? WHERE id=?",(now,client_id))
    conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",(client_id,"Follow-up Completed",clean(request.form.get("note")) or "Follow-up marked as completed",now,session["user_id"]))
    log_audit(conn,"Completed follow-up","client",client_id)
    conn.commit(); conn.close()
    return redirect(request.referrer or url_for("clients"))


@bp.route("/clients/<int:client_id>/edit",methods=["POST"])
@login_required()
def edit_client(client_id):
    conn,c=get_client_or_404(client_id)
    f=request.form
    if not clean(f.get("name")) or not clean(f.get("phone")):
        conn.close()
        flash(t("flash.client_name_phone_required", current_lang()), "error")
        return redirect(url_for("client_detail", client_id=client_id))
    if clean(f.get("phone")) != clean(c["phone"]):
        _digits, phone_err = normalize_phone(f.get("phone"))
        if phone_err:
            conn.close()
            flash(terr(phone_err, current_lang()), "error")
            return redirect(url_for("client_detail", client_id=client_id))
    # Task 5: optional client email, format check only (see add_client).
    email = clean(f.get("email"))
    if email and not is_valid_email(email):
        conn.close()
        flash(t("flash.valid_email", current_lang()), "error")
        return redirect(url_for("client_detail", client_id=client_id))
    psmin,psmax=parse_space_text(f.get("preferred_space","")); now=utc_now_naive().isoformat()
    followup_raw = clean(f.get("followup_at"))
    followup_utc, followup_err = cairo_local_to_utc_naive(followup_raw)
    if followup_err:
        conn.close()
        flash(terr(followup_err, current_lang()), "error")
        return redirect(url_for("client_detail", client_id=client_id))
    assigned=c["assigned_to"]
    if session.get("role")=="admin" and f.get("assigned_to"):
        assigned=f.get("assigned_to",type=int)
        valid=conn.execute("SELECT id,role,active FROM users WHERE id=?",(assigned,)).fetchone()
        same_inactive_owner = bool(valid and valid["role"] == "broker" and not valid["active"] and assigned == c["assigned_to"])
        if not valid or (valid["role"] != "broker" and assigned != session["user_id"]) or (not valid["active"] and not same_inactive_owner):
            conn.close(); abort(400)
    locs = [clean(x) for x in (request.form.getlist("preferred_locations") or []) if clean(x)]
    single = clean(f.get("preferred_location"))
    if single and single not in locs:
        locs.append(single)
    text = clean(f.get("preferred_locations_text"))
    if text:
        for part in text.split(","):
            p = clean(part)
            if p and p not in locs:
                locs.append(p)
    primary_loc = locs[0] if locs else clean(f.get("preferred_location"))
    property_category = clean(f.get("property_category"))
    preferred_developer = clean(f.get("preferred_developer"))
    preferred_project = clean(f.get("preferred_project"))
    bathrooms = clean(f.get("bathrooms"))
    priority = clean(f.get("priority")) or "Normal"
    conn.execute("""UPDATE clients SET broker_id=?,assigned_to=?,name=?,phone=?,email=?,budget=?,project=?,offered_price=?,unit_type=?,source=?,
        temperature=?,preferred_location=?,preferred_unit_type=?,preferred_space_min=?,preferred_space_max=?,bedrooms=?,bathrooms=?,purpose=?,
        budget_flexibility=?,next_action=?,followup_at=?,notes=?,property_category=?,preferred_developer=?,preferred_project=?,priority=?,
        updated_at=? WHERE id=?""",
        (assigned,assigned,clean(f.get("name")),clean(f.get("phone")),email,clean(f.get("budget")),clean(f.get("project")),
         clean(f.get("offered_price")),clean(f.get("unit_type")),clean(f.get("source")),clean(f.get("temperature")) or "Warm",
         primary_loc,clean(f.get("preferred_unit_type")),psmin,psmax,clean(f.get("bedrooms")),bathrooms,
         clean(f.get("purpose")),clean(f.get("budget_flexibility")) or "Flexible",clean(f.get("next_action")) or "Follow Up",
         followup_utc,clean(f.get("notes")),property_category,preferred_developer,preferred_project,priority,
         now,client_id))
    # Replace location set
    conn.execute("DELETE FROM client_locations WHERE client_id=?", (client_id,))
    for loc in locs:
        try:
            conn.execute("INSERT OR IGNORE INTO client_locations(client_id, location, created_at) VALUES(?,?,?)",
                         (client_id, loc, now))
        except Exception:
            pass
    conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",(client_id,"Profile Updated","Client profile was updated",now,session["user_id"]))
    if assigned != c["assigned_to"]:
        old_owner=c["broker_email"] or str(c["assigned_to"])
        new_row=conn.execute("SELECT email FROM users WHERE id=?",(assigned,)).fetchone()
        new_owner=new_row["email"] if new_row else str(assigned)
        conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",(client_id,"Ownership Transfer",f"Assigned from {old_owner} to {new_owner}",now,session["user_id"]))
        log_audit(conn,"Transferred client","client",client_id,f"{old_owner} -> {new_owner}")
    else:
        log_audit(conn,"Updated client profile","client",client_id)
    conn.commit(); conn.close()
    return redirect(url_for("client_detail",client_id=client_id))


@bp.route("/clients/<int:client_id>/delete",methods=["POST"])
@login_required("admin")
def delete_client(client_id):
    conn,c=get_client_or_404(client_id)
    log_audit(conn,"Deleted client","client",client_id,c["name"])
    conn.execute("DELETE FROM clients WHERE id=?",(client_id,))
    conn.commit(); conn.close()
    return redirect(url_for("clients"))


@bp.route("/clients/notifications")
@login_required()
def client_notifications():
    conn=db()
    base="""SELECT id,name,phone,project,followup_at,status FROM clients
        WHERE followup_at IS NOT NULL AND followup_at!='' AND status NOT IN ('Closed','Not Interested')
        AND datetime(followup_at)<=?"""
    now_utc=utc_now_sql()
    if session.get("role")=="admin": rows=conn.execute(base+" ORDER BY datetime(followup_at) ASC LIMIT 20",(now_utc,)).fetchall()
    else: rows=conn.execute(base+" AND assigned_to=? ORDER BY datetime(followup_at) ASC LIMIT 20",(now_utc,session["user_id"])).fetchall()
    conn.close(); return jsonify([dict(r) for r in rows])


@bp.route("/clients/<int:client_id>/ai-assist", methods=["GET", "POST"])
@login_required()
def ai_assist(client_id):
    if not _feature_enabled("ai_assist"):
        abort(404)
    conn, c = get_client_or_404(client_id)
    try:
        opps = conn.execute("SELECT * FROM opportunities WHERE client_id=? ORDER BY id DESC", (client_id,)).fetchall()
        acts = conn.execute("SELECT * FROM activities WHERE client_id=? ORDER BY id DESC LIMIT 20", (client_id,)).fetchall()
        completed_fu = sum(1 for a in acts if a["activity_type"] == "Follow-up Completed")
        last_act = acts[0]["created_at"] if acts else None
        inventory, _live = fetch_live_inventory(conn)
        score, reasons = _lead_score(dict(c), completed_followups=completed_fu,
                                     last_activity_at=last_act, available_units=inventory)
        listing = None
        if opps and opps[0]["listing_id"]:
            row = conn.execute("SELECT * FROM listings WHERE id=?", (opps[0]["listing_id"],)).fetchone()
            if row:
                listing = row_to_listing(row)
        draft_followup = _followup_msg(dict(c), listing)
        draft_match = _match_msg(dict(c), listing) if listing else ""
        if request.method == "POST":
            body = clean(request.form.get("body"))
            if body:
                now = utc_now_naive().isoformat()
                conn.execute("INSERT INTO activities(client_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?)",
                             (client_id, "Note", "AI draft (reviewed by broker before sending): " + body, now, session["user_id"]))
                log_audit(conn, "Saved AI draft as activity", "client", client_id, "")
                conn.commit()
                flash(t("flash.ai_draft_saved", current_lang()), "success")
                return redirect(url_for("client_detail", client_id=client_id))
        return render_template("ai_assist.html", client=c, score=score, reasons=reasons,
                               draft_followup=draft_followup, draft_match=draft_match, listing=listing)
    finally:
        conn.close()
