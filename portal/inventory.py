"""Broker Portal v20 — inventory: workbook import, live inventory,
project groups, location matching and listing attachments."""
import json
import logging
import re
import uuid
from pathlib import Path

from openpyxl import load_workbook

logger = logging.getLogger(__name__)

from .core import UPLOADS
from .db import db
from .utils import (
    CANON,
    canonical_mapping,
    canonical_unit_type,
    clean,
    display_compact_range,
    display_range,
    listing_uid,
    norm_header,
    normalize_location,
    normalize_name,
    normalize_text,
    normalize_unit,
    split_numeric_range,
)

def refresh_listing_location_matches():
    """Rebuild stored normalized locations after matching-area rules change.

    The raw Excel Location is never changed. This only refreshes the derived
    value used by filters/search/Smart Match so old imports receive the same
    controlled location rules as new imports.
    """
    conn = db()
    try:
        rows = conn.execute("SELECT id, location FROM listings").fetchall()
        for row in rows:
            conn.execute("UPDATE listings SET normalized_location=? WHERE id=?",
                         (normalize_location(row["location"]), row["id"]))
        conn.commit()
    finally:
        conn.close()


def client_locations_for(conn, client_id):
    rows = conn.execute("SELECT location FROM client_locations WHERE client_id=? ORDER BY location", (client_id,)).fetchall()
    return [r["location"] for r in rows]


# Areas the brokerage works in. These are always offered as location
# choices, even before any workbook is imported — otherwise the
# Preferred-locations list is empty on a fresh install and the broker
# cannot pick an area at all. Inventory areas are merged in on top.
DEFAULT_LOCATION_OPTIONS = (
    "Sheikh Zayed",
    "New Zayed",
    "6 October",
    "New October",
    "Hadayek October",
    "October Gardens",
    "New Cairo",
    "New Administrative Capital",
    "Mostakbal City",
    "Madinaty",
    "El Shorouk",
    "Ain Sokhna",
    "North Coast",
)


def location_options_for_inventory(inventory):
    """Return the controlled area labels available in current broker inventory.

    Default brokerage areas are always included; areas from the live
    inventory are merged in so newly imported areas appear too.
    """
    options = {normalize_location(area) for area in DEFAULT_LOCATION_OPTIONS}
    options |= {
        normalize_location(item.get("location"))
        for item in inventory
        if normalize_location(item.get("location")) not in {"", "No Info"}
    }
    return sorted(options, key=str.casefold)


def import_workbook(path, version_id):
    wb = load_workbook(path, data_only=False, read_only=True)
    warnings = []
    info_messages = []
    serious = []
    rows = []
    total_rows = 0

    for ws in wb.worksheets:
        values = ws.iter_rows(values_only=True)
        try:
            headers = next(values)
        except StopIteration:
            continue

        headers = list(headers)
        mapping = canonical_mapping(headers)
        if "project" not in mapping:
            serious.append(f"{ws.title}: sheet has no Project Name column")
            continue

        for excel_row, vals in enumerate(values, start=2):
            vals = list(vals)
            # Ignore fully empty trailing/formatting-only rows. They are not listings
            # and must not block publication as "missing Project Name" errors.
            if not any(v is not None and clean(v) for v in vals):
                continue
            total_rows += 1
            original = {}
            for i, h in enumerate(headers):
                if h is not None:
                    original[str(h)] = vals[i] if i < len(vals) else None

            project = clean(vals[mapping["project"]]) if mapping.get("project") is not None and mapping["project"] < len(vals) else ""
            if not project:
                serious.append(f"{ws.title}, row {excel_row}: missing Project Name")
                continue

            def get(key):
                i = mapping.get(key)
                return vals[i] if i is not None and i < len(vals) else None

            developer = clean(get("developer"))
            location = clean(get("location"))
            price_raw = clean(get("total_price"))
            m2_raw = clean(get("price_m2"))
            space_raw = clean(get("space"))

            pmin, pmax, pw = split_numeric_range(price_raw, "price")
            mmin, mmax, mw = split_numeric_range(m2_raw, "price_m2")
            smin, smax, sw = split_numeric_range(space_raw, "space")

            # Separate genuinely invalid data from normal unavailable/status values.
            unavailable = {"sold", "sold out", "no info", "tba", "n/a", "na", "not available", "call for price", "hold", "by request", "-", "launching", "lunching"}
            if price_raw == "" and mmin is not None:
                info_messages.append(f'{ws.title}, row {excel_row}: No total price (only a price per m²)')
            if price_raw and pw:
                if price_raw.lower() in unavailable:
                    info_messages.append(f'{ws.title}, row {excel_row}: Total price unavailable/status: "{price_raw}"')
                else:
                    warnings.append(f'{ws.title}, row {excel_row}: Total price "{price_raw}" could not be parsed; original text is kept')
            if m2_raw and mw:
                if m2_raw.lower() in unavailable or m2_raw.lower() in {"villa", "townhouse", "twin house", "chalet", "apartment", "admin", "res"}:
                    info_messages.append(f'{ws.title}, row {excel_row}: Price/m² is text/status: "{m2_raw}"')
                else:
                    warnings.append(f'{ws.title}, row {excel_row}: Price/m² "{m2_raw}" could not be parsed; original text is kept')
            if space_raw and sw:
                if space_raw.lower() in unavailable or re.search(r'\b(studio|bedroom|bedrooms)\b', space_raw, re.I):
                    info_messages.append(f'{ws.title}, row {excel_row}: Size is descriptive/status text: "{space_raw}"')
                else:
                    warnings.append(f'{ws.title}, row {excel_row}: Size "{space_raw}" could not be parsed; original text is kept')
            if price_raw == "" and mmin is None:
                info_messages.append(f'{ws.title}, row {excel_row}: No total price')

            rows.append({
                "source_sheet": ws.title,
                "source_row": excel_row,
                "original": original,
                "developer": developer,
                "project": project,
                "location": location,
                "price_m2_min": mmin,
                "price_m2_max": mmax,
                "total_price_min": pmin,
                "total_price_max": pmax,
                "space_min": smin,
                "space_max": smax,
                "payment_plan": clean(get("payment_plan")),
                "unit_type": clean(get("unit_type")),
                "delivery": clean(get("delivery")),
                "finishing": clean(get("finishing")),
                "maintenance": clean(get("maintenance")),
                "project_location": clean(get("project_location")),
                "company_location": clean(get("company_location")),
                "normalized_developer": normalize_name(developer),
                "normalized_project": normalize_name(project),
                "normalized_location": normalize_location(location),
                "normalized_unit_type": normalize_unit(get("unit_type")),
            })

    wb.close()
    conn = db()
    try:
        old_live = conn.execute("""SELECT source_sheet,source_row,original_json,developer,project,location,
        unit_type,space_min,space_max,project_location,company_location,manual_json,manual_updated_at
        FROM listings WHERE version_id=(SELECT id FROM versions WHERE status='live' ORDER BY id DESC LIMIT 1)
        ORDER BY source_sheet,source_row,id""").fetchall()

        # Preserve overrides by listing identity, not row number. If a real reference
        # code exists in an additional Excel column, use it; otherwise use the known
        # identity fields and pair true duplicate rows in their source order.
        from collections import defaultdict
        override_map = defaultdict(list)
        stable_id_headers = {"project id", "unit id", "listing id", "reference id", "unit code", "listing code", "reference", "ref", "code"}

        for old in old_live:
            old_manual = (old["manual_json"] or "{}").strip()
            if old_manual not in ("", "{}", "null"):
                override_map[listing_uid(old, is_db=True)].append((old_manual, old["manual_updated_at"]))

        conn.execute("DELETE FROM listings WHERE version_id=?", (version_id,))
        for r in rows:
            uid = listing_uid(r)
            candidates = override_map.get(uid, [])
            manual_json, manual_updated_at = candidates.pop(0) if candidates else ("{}", None)
            conn.execute("""INSERT INTO listings(
                version_id,source_sheet,source_row,original_json,developer,project,location,
                price_m2_min,price_m2_max,total_price_min,total_price_max,space_min,space_max,
                payment_plan,unit_type,delivery,finishing,maintenance,project_location,company_location,
                normalized_developer,normalized_project,normalized_location,normalized_unit_type,manual_json,manual_updated_at,
                listing_uid,unit_type_canonical
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                version_id,r["source_sheet"],r["source_row"],json.dumps(r["original"], ensure_ascii=False, default=str),
                r["developer"],r["project"],r["location"],r["price_m2_min"],r["price_m2_max"],
                r["total_price_min"],r["total_price_max"],r["space_min"],r["space_max"],
                r["payment_plan"],r["unit_type"],r["delivery"],r["finishing"],r["maintenance"],
                r["project_location"],r["company_location"],r["normalized_developer"],r["normalized_project"],
                r["normalized_location"],r["normalized_unit_type"],manual_json,manual_updated_at,uid,
                canonical_unit_type(r["unit_type"])
            ))
        summary = {
            "total_rows": total_rows,
            "imported_rows": len(rows),
            "rejected_rows": total_rows - len(rows),
            "warnings": len(warnings),
            "info": len(info_messages),
            "serious_errors": len(serious),
            "warning_messages": warnings[:500],
            "info_messages": info_messages[:500],
            "serious_messages": serious[:500],
        }
        conn.execute("""UPDATE versions SET total_rows=?, imported_rows=?, rejected_rows=?, warnings=?, serious_errors=?, summary_json=? WHERE id=?""",
                     (total_rows,len(rows),total_rows-len(rows),len(warnings),len(serious),json.dumps(summary,ensure_ascii=False),version_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return summary


def live_version(conn):
    return conn.execute("SELECT * FROM versions WHERE status='live' ORDER BY id DESC LIMIT 1").fetchone()


def fetch_live_inventory(conn):
    """Return published Excel rows plus permanent manually-created units."""
    live = live_version(conn)
    if live:
        rows = conn.execute("""
            SELECT l.* FROM listings l
            WHERE (l.source_type='manual' AND EXISTS(SELECT 1 FROM manual_projects mp WHERE mp.id=l.manual_project_id AND mp.active=1))
               OR l.version_id=?
            ORDER BY COALESCE(l.project,''), COALESCE(l.developer,''), l.id
        """, (live["id"],)).fetchall()
    else:
        rows = conn.execute("SELECT l.* FROM listings l WHERE l.source_type='manual' AND EXISTS(SELECT 1 FROM manual_projects mp WHERE mp.id=l.manual_project_id AND mp.active=1) ORDER BY l.project,l.developer,l.id").fetchall()
    return [row_to_listing(r) for r in rows], live


def row_to_listing(row):
    d = dict(row)
    try:
        d["original"] = json.loads(d.pop("original_json", "{}") or "{}")
    except (json.JSONDecodeError, TypeError):
        logger.warning("row_to_listing: corrupt original_json for listing id=%s; using {}", d.get("id"))
        d["original"] = {}
    try:
        manual = json.loads(d.get("manual_json") or "{}") if d.get("manual_json") else {}
    except (json.JSONDecodeError, TypeError):
        logger.warning("row_to_listing: corrupt manual_json for listing id=%s; using {}", d.get("id"))
        manual = {}
    d["manual"] = manual
    d["manual_updated"] = d.get("manual_updated_at")
    excluded_original_headers = set(CANON) | {"source", "total price", "price/m²", "space", "delivery", "finishing", "maintenance"}
    additional = {k: v for k, v in d["original"].items()
                  if norm_header(k) not in excluded_original_headers and v is not None and clean(v)}
    if "_additional_fields" in manual:
        additional = manual.get("_additional_fields") or {}
    d["additional_fields"] = additional
    for k, v in manual.items():
        if k != "_history" and k in {"developer","project","location","unit_type","total_price_min","total_price_max","price_m2_min","price_m2_max","space_min","space_max","payment_plan","delivery","finishing","maintenance","project_location","company_location"}:
            d[k] = v
    d["price_display"] = display_range(d.get("total_price_min"), d.get("total_price_max"))
    d["price_display_compact"] = display_compact_range(d.get("total_price_min"), d.get("total_price_max"))
    d["m2_display"] = display_range(d.get("price_m2_min"), d.get("price_m2_max"))
    if not d["m2_display"]:
        # Task 17: a NULL numeric price/m² (e.g. a commercial multi-category
        # cell such as "GF 168K- FF115K- AD 63K") falls back to the raw cell
        # text kept in `original`, instead of rendering blank. Stored numeric
        # values are untouched and nothing is parsed here.
        raw_m2 = next(
            (v for k, v in d["original"].items() if norm_header(k) == "price by meter"),
            None,
        )
        d["m2_display"] = clean(raw_m2)
    d["space_display"] = display_range(d.get("space_min"), d.get("space_max"), " m²")
    d["normalized_location"] = normalize_location(d.get("location"))
    d["normalized_developer"] = normalize_name(d.get("developer"))
    d["normalized_project"] = normalize_name(d.get("project"))
    d["normalized_unit_type"] = normalize_unit(d.get("unit_type"))
    d["display_developer"] = d.get("developer") or "Developer not specified"
    d["display_project"] = d.get("project") or "Project not specified"
    d["display_location"] = d["normalized_location"] or d.get("location") or "Location not specified"
    d["display_unit_type"] = d.get("unit_type") or "Listing"
    d["source_type"] = d.get("source_type") or "excel"
    return d


def build_project_groups(listings):
    groups = {}
    for item in listings:
        if item.get("source_type") == "manual" and item.get("manual_project_id"):
            key = ("manual", int(item["manual_project_id"]))
        else:
            key = ("excel", item.get("normalized_project") or normalize_name(item.get("project")),
                   item.get("normalized_developer") or normalize_name(item.get("developer")),
                   item.get("normalized_location") or normalize_location(item.get("location")))
        if key not in groups:
            groups[key] = {
                "key": key, "project": item.get("project") or "Project not specified",
                "developer": item.get("developer") or "Developer not specified",
                "location": item.get("normalized_location") or item.get("location") or "Location not specified",
                "manual_project_id": item.get("manual_project_id"), "unit_count": 0,
                "unit_types": set(), "size_min": None, "size_max": None,
                "price_min": None, "price_max": None, "delivery": item.get("delivery") or "",
                "source_type": item.get("source_type", "excel"), "project_location": item.get("project_location") or ""
            }
        g = groups[key]
        g["unit_count"] += 1
        if item.get("unit_type"): g["unit_types"].add(canonical_unit_type(item["unit_type"]) or item["unit_type"])
        for field, agg in (("space_min", "size_min"), ("space_max", "size_max"),
                           ("total_price_min", "price_min"), ("total_price_max", "price_max")):
            val = item.get(field)
            if val is not None:
                g[agg] = val if g[agg] is None else (min(g[agg], val) if agg.endswith("min") else max(g[agg], val))
    out=[]
    for g in groups.values():
        g["unit_types"] = sorted(g["unit_types"])
        g["unit_types_display"] = " · ".join(g["unit_types"][:4]) or "Units"
        g["size_display"] = display_range(g["size_min"], g["size_max"], " m²")
        g["price_display"] = display_compact_range(g["price_min"], g["price_max"])
        out.append(g)
    return sorted(out, key=lambda x: (x["project"].lower(), x["developer"].lower(), x["location"].lower()))


ATTACHMENT_MAX_BYTES = 8 * 1024 * 1024


ATTACHMENT_ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf"}


def _attachments_for_project(conn, project_id):
    return conn.execute(
        "SELECT * FROM attachments WHERE kind='project' AND project_id=? ORDER BY id DESC",
        (project_id,)).fetchall()


def _attachments_for_listing(conn, listing_id):
    return conn.execute(
        "SELECT * FROM attachments WHERE kind='listing' AND listing_id=? ORDER BY id DESC",
        (listing_id,)).fetchall()


def _save_attachment_file(uploaded_file):
    """Validate and store an uploaded image/PDF; returns (stored_name, content_type, size) or raises ValueError."""
    original = Path(uploaded_file.filename or "").name
    ext = Path(original).suffix.lower()
    if ext not in ATTACHMENT_ALLOWED_EXTS:
        raise ValueError("Only images (PNG, JPG, GIF, WebP) and PDF files are allowed.")
    data = uploaded_file.read(ATTACHMENT_MAX_BYTES + 1)
    if len(data) > ATTACHMENT_MAX_BYTES:
        raise ValueError("File is larger than the 8 MB limit.")
    if not data:
        raise ValueError("The uploaded file is empty.")
    stored = f"{uuid.uuid4().hex}{ext}"
    (UPLOADS / stored).write_bytes(data)
    ctype = "application/pdf" if ext == ".pdf" else f"image/{'jpeg' if ext in ('.jpg', '.jpeg') else ext.lstrip('.')}"
    return stored, ctype, len(data)
