"""Broker Portal v20 — inventory blueprint: projects and listings."""
import json

from flask import (
    Blueprint, abort, flash, jsonify, redirect, render_template, request,
    session, url_for,
)

from ..auth import login_required, log_audit
from ..core import _feature_enabled
from ..db import db
from ..i18n import current_lang, t, terr
from ..inventory import (
    _attachments_for_listing,
    _attachments_for_project,
    build_project_groups,
    fetch_live_inventory,
    row_to_listing,
)
from ..utils import (
    canonical_unit_type,
    clean,
    display_range,
    normalize_location,
    normalize_name,
    normalize_text,
    parse_additional_fields,
    utc_now_naive,
)

bp = Blueprint("inventory", __name__)

@bp.route("/projects")
@login_required()
def projects():
    conn = db()
    inventory, live = fetch_live_inventory(conn)
    q = normalize_text(request.args.get("q"))
    developer = clean(request.args.get("developer"))
    location = clean(request.args.get("location"))
    unit_type = clean(request.args.get("unit_type"))
    project = clean(request.args.get("project"))
    total_min = request.args.get("total_min", type=float)
    total_max = request.args.get("total_max", type=float)
    m2_min = request.args.get("m2_min", type=float)
    m2_max = request.args.get("m2_max", type=float)
    space_min = request.args.get("space_min", type=float)
    space_max = request.args.get("space_max", type=float)
    favs = {r[0] for r in conn.execute("SELECT listing_id FROM favorites WHERE user_id=?", (session["user_id"],)).fetchall()}
    filtered = []
    for item in inventory:
        hay = " ".join([item.get(k) or "" for k in ["developer","project","location","unit_type","normalized_location","normalized_developer","normalized_project","normalized_unit_type"]]).lower()
        if q and q not in hay: continue
        if developer and item["normalized_developer"] != normalize_name(developer): continue
        if location and item["normalized_location"] != normalize_location(location): continue
        if project and item["normalized_project"] != normalize_name(project): continue
        if unit_type and (item.get("unit_type_canonical") or canonical_unit_type(item.get("unit_type"))) != canonical_unit_type(unit_type): continue
        if total_min is not None:
            hi=item["total_price_max"] if item["total_price_max"] is not None else item["total_price_min"]
            if hi is None or hi < total_min: continue
        if total_max is not None:
            lo=item["total_price_min"] if item["total_price_min"] is not None else item["total_price_max"]
            if lo is None or lo > total_max: continue
        if m2_min is not None:
            hi=item["price_m2_max"] if item["price_m2_max"] is not None else item["price_m2_min"]
            if hi is None or hi < m2_min: continue
        if m2_max is not None:
            lo=item["price_m2_min"] if item["price_m2_min"] is not None else item["price_m2_max"]
            if lo is None or lo > m2_max: continue
        if space_min is not None:
            hi=item["space_max"] if item["space_max"] is not None else item["space_min"]
            if hi is None or hi < space_min: continue
        if space_max is not None:
            lo=item["space_min"] if item["space_min"] is not None else item["space_max"]
            if lo is None or lo > space_max: continue
        item["favorite"] = item["id"] in favs
        filtered.append(item)
    groups = build_project_groups(filtered)
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 24
    total_groups = len(groups)
    total_pages = max(1, (total_groups + per_page - 1) // per_page)
    page = min(page, total_pages)
    paged_groups = groups[(page-1)*per_page:page*per_page]
    all_groups = build_project_groups(inventory)
    filters = {
        "developers": sorted({x["normalized_developer"] for x in inventory if x["normalized_developer"]}),
        "locations": sorted({x["normalized_location"] for x in inventory if x["normalized_location"]}),
        "projects": sorted({x["normalized_project"] for x in inventory if x["normalized_project"]}),
        "unit_types": sorted({x.get("unit_type_canonical") or canonical_unit_type(x.get("unit_type")) for x in inventory if x.get("unit_type")}),
    }
    conn.close()
    return render_template("projects.html", projects=paged_groups, live=live, filters=filters, listing_count=len(filtered), page=page, total_pages=total_pages, total_projects=total_groups)


@bp.route("/project")
@login_required()
def project_detail():
    conn=db()
    manual_id=request.args.get("manual_project_id",type=int)
    inventory, live=fetch_live_inventory(conn)
    project_record=None
    if manual_id:
        project_record=conn.execute("SELECT * FROM manual_projects WHERE id=? AND active=1",(manual_id,)).fetchone()
        if not project_record:
            conn.close(); abort(404)
        units=[x for x in inventory if x.get("source_type")=="manual" and x.get("manual_project_id")==manual_id]
    else:
        project_name=clean(request.args.get("project")); developer=clean(request.args.get("developer")); location=clean(request.args.get("location"))
        if not project_name:
            conn.close(); abort(404)
        pkey=(normalize_name(project_name),normalize_name(developer),normalize_location(location))
        units=[x for x in inventory if (x.get("normalized_project"),x.get("normalized_developer"),x.get("normalized_location"))==pkey and x.get("source_type")!="manual"]
        project_record={"project":project_name,"developer":developer,"location":location,"description":"","project_location":"","company_location":""}
    conn.close()
    if not units and not project_record:
        abort(404)
    unit_types=sorted({x.get("unit_type") for x in units if x.get("unit_type")})
    attachments=[]
    if manual_id:
        c2=db()
        attachments=_attachments_for_project(c2, manual_id)
        c2.close()
    return render_template("project_detail.html", project=project_record, units=units, unit_types=unit_types, manual_id=manual_id, attachments=attachments)


@bp.route("/listing/<int:listing_id>/favorite", methods=["POST"])
@login_required()
def toggle_favorite(listing_id):
    conn = db()
    visible = conn.execute("""SELECT l.id FROM listings l LEFT JOIN versions v ON v.id=l.version_id
        WHERE l.id=? AND ((l.source_type='manual' AND EXISTS(SELECT 1 FROM manual_projects mp WHERE mp.id=l.manual_project_id AND mp.active=1)) OR v.status='live')""",(listing_id,)).fetchone()
    if not visible:
        conn.close(); abort(404)
    exists = conn.execute("SELECT id FROM favorites WHERE user_id=? AND listing_id=?", (session["user_id"], listing_id)).fetchone()
    if exists:
        conn.execute("DELETE FROM favorites WHERE id=?", (exists["id"],))
        state = False
    else:
        conn.execute("INSERT OR IGNORE INTO favorites(user_id,listing_id,created_at) VALUES(?,?,?)", (session["user_id"], listing_id, utc_now_naive().isoformat()))
        state = True
    conn.commit(); conn.close()
    return jsonify({"favorite": state})


@bp.route("/listing/<int:listing_id>")
@login_required()
def listing_detail(listing_id):
    conn = db()
    r = conn.execute("""SELECT l.* FROM listings l LEFT JOIN versions v ON v.id=l.version_id
                      WHERE l.id=? AND ((l.source_type='manual' AND EXISTS(SELECT 1 FROM manual_projects mp WHERE mp.id=l.manual_project_id AND mp.active=1)) OR v.status='live')""", (listing_id,)).fetchone()
    if not r:
        conn.close(); abort(404)
    listing = row_to_listing(r)
    listing['favorite'] = bool(conn.execute("SELECT 1 FROM favorites WHERE user_id=? AND listing_id=?", (session['user_id'], listing_id)).fetchone())
    listing_attachments = _attachments_for_listing(conn, listing_id)
    if listing.get("manual_project_id"):
        listing["manual_project"] = conn.execute("SELECT * FROM manual_projects WHERE id=?",(listing["manual_project_id"],)).fetchone()
    if session.get("role") == "admin":
        available_clients = conn.execute("SELECT id,name,phone FROM clients ORDER BY id DESC LIMIT 500").fetchall()
    else:
        available_clients = conn.execute("SELECT id,name,phone FROM clients WHERE assigned_to=? ORDER BY id DESC LIMIT 500", (session["user_id"],)).fetchall()
    conn.close()
    wa_text = (
        f"Project: {listing['project']}\n"
        f"Developer: {listing['developer']}\n"
        f"Location: {listing['location']}\n"
        f"Unit: {listing['unit_type']}\n"
        f"Size: {listing['space_display']}\n"
        f"Total Price: {listing['price_display']}\n"
        f"Payment Plan: {listing['payment_plan']}\n"
        f"Delivery: {listing['delivery']}"
    )
    return render_template("listing.html", listing=listing, wa_text=wa_text, available_clients=available_clients, attachments=listing_attachments)


@bp.route("/listing/<int:listing_id>/offer-to-client", methods=["POST"])
@login_required()
def offer_listing_to_client(listing_id):
    client_id = request.form.get("client_id", type=int)
    if not client_id:
        flash(t("flash.choose_client", current_lang()), "error")
        return redirect(url_for("listing_detail", listing_id=listing_id))
    conn = db()
    listing = conn.execute("""SELECT l.* FROM listings l LEFT JOIN versions v ON v.id=l.version_id
        WHERE l.id=? AND ((l.source_type='manual' AND EXISTS(
            SELECT 1 FROM manual_projects mp WHERE mp.id=l.manual_project_id AND mp.active=1
        )) OR (l.source_type!='manual' AND v.status='live'))""", (listing_id,)).fetchone()
    client_scope = "" if session.get("role") == "admin" else " AND assigned_to=?"
    args = (client_id,) if session.get("role") == "admin" else (client_id, session["user_id"])
    client = conn.execute("SELECT * FROM clients WHERE id=?" + client_scope, args).fetchone()
    if not listing or not client:
        conn.close()
        abort(404)
    now = utc_now_naive().isoformat()
    project = listing["project"] or "Property"
    offered = request.form.get("offered_price") or display_range(listing["total_price_min"], listing["total_price_max"])
    cur = conn.execute("""INSERT INTO opportunities(client_id,listing_id,project,offered_price,status,temperature,notes,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?)""", (client_id, listing_id, project, offered, "New", client["temperature"] or "Warm", clean(request.form.get("notes")), now, now))
    conn.execute("INSERT INTO activities(client_id,opportunity_id,activity_type,body,created_at,created_by) VALUES(?,?,?,?,?,?)",
                 (client_id, cur.lastrowid, "Offer", f"Added unit from inventory: {project} · {offered or 'Price not set'}", now, session["user_id"]))
    log_audit(conn, "Added inventory unit to client", "opportunity", cur.lastrowid, f"Client {client_id}; Listing {listing_id}")
    conn.commit()
    conn.close()
    flash(t("flash.unit_offered", current_lang()), "success")
    return redirect(url_for("client_detail", client_id=client_id))


@bp.route("/listing/<int:listing_id>/edit", methods=["GET", "POST"])
@login_required("admin")
def edit_listing(listing_id):
    conn = db()
    r = conn.execute("SELECT l.* FROM listings l LEFT JOIN versions v ON v.id=l.version_id WHERE l.id=? AND (l.source_type='manual' OR v.status='live')", (listing_id,)).fetchone()
    if not r:
        conn.close()
        abort(404)
    listing = row_to_listing(r)
    if request.method == "POST":
        f = request.form
        text_fields = ["developer","project","location","unit_type","payment_plan","delivery","finishing","maintenance","project_location","company_location"]
        numeric_fields = ["total_price_min","total_price_max","price_m2_min","price_m2_max","space_min","space_max"]
        fields = text_fields + numeric_fields
        manual = json.loads(r["manual_json"] or "{}")
        history = manual.get("_history", [])
        changes = {}
        new_manual = dict(manual)
        for field in fields:
            if field not in f:
                continue
            raw = f.get(field, "").strip()
            if field in numeric_fields:
                if raw == "":
                    new_value = None
                else:
                    try:
                        new_value = float(raw)
                        if new_value < 0:
                            raise ValueError
                    except ValueError:
                        flash(t("flash.invalid_value_field", current_lang()).format(field=field.replace('_',' ')), "error")
                        conn.close()
                        return redirect(url_for("edit_listing", listing_id=listing_id))
            else:
                new_value = raw
            old_value = row_to_listing(r).get(field)
            if old_value != new_value:
                changes[field] = {"old": old_value, "new": new_value}
                new_manual[field] = new_value
        for minimum, maximum, label in (("total_price_min", "total_price_max", "total price"),
                                        ("price_m2_min", "price_m2_max", "price per m²"),
                                        ("space_min", "space_max", "space")):
            low_value = new_manual.get(minimum, r[minimum])
            high_value = new_manual.get(maximum, r[maximum])
            if low_value is not None and high_value is not None and low_value > high_value:
                flash(t("flash.min_gt_max", current_lang()).format(label=label), "error")
                conn.close()
                return redirect(url_for("edit_listing", listing_id=listing_id))
        if "additional_fields" in f:
            try:
                new_additional = parse_additional_fields(f.get("additional_fields", ""))
            except ValueError as exc:
                flash(terr(str(exc), current_lang()), "error")
                conn.close()
                return redirect(url_for("edit_listing", listing_id=listing_id))
            old_additional = row_to_listing(r).get("additional_fields", {})
            if old_additional != new_additional:
                changes["additional_fields"] = {"old": old_additional, "new": new_additional}
                new_manual["_additional_fields"] = new_additional
        if changes:
            now = utc_now_naive().isoformat()
            history.append({"by": session.get("email", "Admin"), "at": now, "fields": changes})
            new_manual["_history"] = history[-50:]
            conn.execute("UPDATE listings SET manual_json=?, manual_updated_at=?, updated_by=? WHERE id=?", (json.dumps(new_manual, ensure_ascii=False), now, session["user_id"], listing_id))
            log_audit(conn, "Updated listing values", "listing", listing_id, json.dumps(changes, ensure_ascii=False, default=str))
            conn.commit()
            flash(t("flash.saved_overrides", current_lang()).format(count=len(changes)), "success")
        else:
            flash(t("flash.no_changes", current_lang()), "success")
        manual_project_id = r["manual_project_id"] if r["source_type"] == "manual" else None
        conn.close()
        if manual_project_id:
            return redirect(url_for("admin_manual_project", project_id=manual_project_id))
        return redirect(url_for("listing_detail", listing_id=listing_id))
    manual_project_id = listing.get("manual_project_id") if listing.get("source_type") == "manual" else None
    conn.close()
    return render_template("listing_edit.html", listing=listing, manual_project_id=manual_project_id)


@bp.route("/listing/<int:listing_id>/reset-override", methods=["POST"])
@login_required("admin")
def reset_listing_override(listing_id):
    field = clean(request.form.get("field"))
    allowed = {"developer","project","location","unit_type","total_price_min","total_price_max","price_m2_min","price_m2_max","space_min","space_max","payment_plan","delivery","finishing","maintenance","project_location","company_location"}
    if field not in allowed:
        abort(400)
    conn = db()
    r = conn.execute("SELECT l.* FROM listings l LEFT JOIN versions v ON v.id=l.version_id WHERE l.id=? AND (l.source_type='manual' OR v.status='live')", (listing_id,)).fetchone()
    if not r:
        conn.close()
        abort(404)
    manual = json.loads(r["manual_json"] or "{}")
    if field in manual:
        old_value = manual.get(field)
        original = json.loads(r["original_json"] or "{}")
        original_map = {
            "developer":"Developer Name", "project":"Project Name", "location":"Location",
            "unit_type":"unit type", "payment_plan":"payment plan", "delivery":"Dlivery date",
            "finishing":"Finshing", "maintenance":"Maintenance", "project_location":"Porject Location",
            "company_location":"Compeny loction"
        }
        raw_original = original.get(original_map.get(field, ""), None)
        if field in {"total_price_min","total_price_max","price_m2_min","price_m2_max","space_min","space_max"}:
            original_value = r[field]
        else:
            original_value = r[field]
        history = manual.get("_history", [])
        history.append({"by": session.get("email", "Admin"), "at": utc_now_naive().isoformat(), "fields": {field: {"old": old_value, "new": original_value, "action": "reset"}}})
        del manual[field]
        manual["_history"] = history[-50:]
        conn.execute("UPDATE listings SET manual_json=?, manual_updated_at=?, updated_by=? WHERE id=?", (json.dumps(manual, ensure_ascii=False), utc_now_naive().isoformat(), session["user_id"], listing_id))
        log_audit(conn, "Reset listing override", "listing", listing_id, field)
        conn.commit()
        flash(t("flash.reset_override", current_lang()).format(field=field.replace('_',' ')), "success")
    manual_project_id = r["manual_project_id"] if r["source_type"] == "manual" else None
    conn.close()
    if manual_project_id:
        return redirect(url_for("admin_manual_project", project_id=manual_project_id))
    return redirect(url_for("edit_listing", listing_id=listing_id))
