"""Broker Portal v20 — matching: Smart Match scoring, saved-search runs,
broker commission rate and offered-amount parsing."""
import json
import re

from .inventory import fetch_live_inventory
from .utils import (
    canonical_unit_type,
    classify_listing_category,
    clean,
    format_money_compact,
    normalize_location,
    normalize_name,
    parse_budget_text,
    parse_number_token,
    utc_now_naive,
)


# Budget matching policy (percentage-based, defensible):
#   - Exact/best: property starting price <= stated budget.
#   - Near-budget (alternative): stated budget < starting price <= stated budget * (1 + NEAR_BUDGET_PCT).
#   - Excluded: starting price > stated budget * (1 + NEAR_BUDGET_PCT).
#   - Lower window bound: stated budget * BUDGET_LOWER_PCT (properties far below budget are excluded).
# Percentages keep the tolerance proportional across price levels (2M, 5M, 10M, ...).
BUDGET_NEAR_PCT = 0.10   # near-budget band: up to 10% above the stated budget


BUDGET_LOWER_PCT = 0.60  # lower window bound: 60% of the stated budget


def recommendation_window_for(client):
    """(low, high, stated_budget_top).

    low  = stated budget * BUDGET_LOWER_PCT  (60%)
    high = stated budget * (1 + BUDGET_NEAR_PCT)  (110%)
    stated_budget_top = the client's stated top budget.
    """
    bmin,bmax=parse_budget_text(client["budget"] or "")
    if bmin is None and bmax is None:
        return None
    top=bmax if bmax is not None else bmin
    bottom=bmin if bmin is not None else bmax
    low = max(0.0, bottom * BUDGET_LOWER_PCT)
    high = top * (1.0 + BUDGET_NEAR_PCT)
    return (low, high, top)


def recommendation_score(client, listing, recommendation_window=None):
    """Score a unit as Best Match, Good Alternative, Near-Budget or Stretch.

    Controlled areas stay strict: New Zayed is never treated as Sheikh Zayed.
    Budget uses the project's starting price and range against the client's
    budget window; wide ranges stay in the results (capped at Good Alternative
    when only the range, not the starting price, reaches the budget).
    """
    score=0
    reasons=[]
    band="stretch"
    cap_alternative=False
    budget_fits=False
    pmin=None; pmax=None; stated_top=None; low=None; high=None

    # Multiple preferred locations: a unit matches if its area is in the client's set.
    locs = client.get("preferred_locations_list") if isinstance(client, dict) else None
    if not locs:
        single = client["preferred_location"] if "preferred_location" in client.keys() else ""
        locs = [single] if (single or "").strip() else []
    norm_locs = [normalize_location(x) for x in (locs or []) if (x or "").strip()]
    norm_locs = [x for x in norm_locs if x and x != "No Info"]
    listing_location = normalize_location(listing.get("location") or "")
    if not norm_locs:
        # Missing location information must not count as a successful location match.
        return 0, [], "", False, False
    if not listing_location or listing_location not in norm_locs:
        return 0, [], "", False, False
    if len(norm_locs) == 1:
        score += 30
        reasons.append(f"Preferred area: {listing_location}")
    else:
        score += 30
        reasons.append(f"Preferred area: {listing_location} (one of {len(norm_locs)} selected)")
    # Property category (Residential/Commercial) filter.
    client_cat = (client.get("property_category") if isinstance(client, dict) else client["property_category"]) if ("property_category" in (client.keys() if hasattr(client, "keys") else [])) else ""
    client_cat = (client_cat or "").strip()
    listing_cat = (listing.get("category") or "").strip() or classify_listing_category(listing.get("unit_type"))
    if client_cat:
        if not listing_cat or listing_cat != client_cat:
            return 0, [], "", False, False
        score += 8
        reasons.append(f"Category: {client_cat}")
    elif not listing_cat:
        reasons.append("Category not classified")
    # Preferred developer / project (soft boosts).
    pref_dev = (client.get("preferred_developer") if isinstance(client, dict) else "") or ""
    if pref_dev and normalize_name(pref_dev) == normalize_name(listing.get("developer") or ""):
        score += 6
        reasons.append(f"Preferred developer: {pref_dev}")
    pref_proj = (client.get("preferred_project") if isinstance(client, dict) else "") or ""
    if pref_proj and normalize_name(pref_proj) == normalize_name(listing.get("project") or ""):
        score += 6
        reasons.append(f"Preferred project: {pref_proj}")

    if recommendation_window:
        low,high=recommendation_window[0],recommendation_window[1]
        stated_top=recommendation_window[2] if len(recommendation_window)>2 else high
        pmin=listing.get("total_price_min")
        pmax=listing.get("total_price_max")
        if pmin is None and pmax is None:
            return 0, [], "", False, False
        pmin=pmin if pmin is not None else pmax
        pmax=pmax if pmax is not None else pmin
        if pmin > pmax:
            pmin,pmax=pmax,pmin
        wide = pmin > 0 and pmax / pmin > 3.0
        # Projects are sold "starting from X": a wide range (e.g. 7.8M–61M) is NOT excluded.
        # What matters is whether the starting price (or the range) reaches the client's budget window.
        # Hard cap: listing is excluded unless the whole range is within the
        # approved budget window [60% of budget, 110% of budget].
        if pmax < low or pmin > high:
            return 0, [], "", False, False
        if low <= pmin <= high:
            budget_fits=True
            over_stated = pmin > stated_top   # starts above the budget the client actually said (within the +2M margin)
            if over_stated:
                pct = (pmin / stated_top - 1.0) * 100.0 if stated_top else 0.0
                score += 16
                cap_alternative=True
                reasons.append(f"Starts at {format_money_compact(pmin)} — exceeds the stated budget by {pct:.0f}% (near-budget)")
            elif pmax <= high:
                score += 30
                reasons.append("Full price range fits the budget window")
            else:
                score += 28
                reasons.append(f"Starts at {format_money_compact(pmin)} — inside the budget window")
            if wide and not over_stated:
                reasons.append(f"Wide range ({format_money_compact(pmin)}–{format_money_compact(pmax)}): confirm the exact unit")
        elif pmin < low <= pmax:
            overlap=max(0.0,min(pmax,high)-low)
            overlap_ratio=overlap/max(1.0,pmax-pmin)
            if wide:
                score += 22
                cap_alternative=True
                reasons.append(f"Range {format_money_compact(pmin)}–{format_money_compact(pmax)} reaches the budget: confirm the exact unit")
            else:
                score += 23 if overlap_ratio >= 0.45 else 18
                reasons.append("Price range overlaps the budget window")
        else:
            score += 12
            reasons.append("Below the preferred budget")
        if not wide:
            midpoint=(pmin+pmax)/2
            if abs(midpoint-stated_top)/max(stated_top,1) < 0.10:
                score += 4
                reasons.append("Price is close to the target budget")
    else:
        score += 12

    # Category is handled above (property_category vs listing category).
    raw_unit_pref = clean(client["preferred_unit_type"] or client["unit_type"] or "")
    has_unit_pref = bool(raw_unit_pref)
    desired_unit = canonical_unit_type(raw_unit_pref) if raw_unit_pref else ""
    unit = listing.get("unit_type_canonical") or canonical_unit_type(listing.get("unit_type") or "")
    if has_unit_pref and not desired_unit:
        # Unrecognized client preference cannot satisfy any listing.
        return 0, [], "", False, False
    if desired_unit:
        if unit != desired_unit:
            return 0, [], "", False, False
        score += 20
        reasons.append(f"Unit type: {desired_unit}")
    else:
        score += 10
        if not unit:
            reasons.append("Unit type not classified")

    smin=client["preferred_space_min"] if "preferred_space_min" in client.keys() else None
    smax=client["preferred_space_max"] if "preferred_space_max" in client.keys() else None
    lmin=listing.get("space_min")
    lmax=listing.get("space_max")
    required_missing = False
    if smin is not None or smax is not None:
        target_min=smin if smin is not None else smax
        target_max=smax if smax is not None else smin
        desired_mid=(target_min+target_max)/2
        tolerance_low=target_min*0.80
        tolerance_high=target_max*1.20
        if lmin is not None or lmax is not None:
            lo=lmin if lmin is not None else lmax
            hi=lmax if lmax is not None else lmin
            if lo>hi: lo,hi=hi,lo
            if hi>=tolerance_low and lo<=tolerance_high:
                overlap=max(0,min(hi,tolerance_high)-max(lo,tolerance_low))
                score += 15 if overlap>0 or (lo<=desired_mid<=hi) else 11
                reasons.append("Size is close to the requested area")
            elif lo >= target_min*0.65 and hi <= target_max*1.35:
                score += 7
                reasons.append("Size is a nearby alternative")
            else:
                score += 2
                reasons.append("Size differs from the preferred area")
        else:
            # Client specified an area requirement but the listing lacks size data.
            required_missing = True
            reasons.append("Size not available")
    else:
        score += 8

    if clean(client["bedrooms"] if "bedrooms" in client.keys() else ""):
        wanted=re.sub(r"\D", "", clean(client["bedrooms"]))
        observed=re.sub(r"\D", "", clean(listing.get("unit_type") or ""))
        if wanted and not observed:
            required_missing = True
            reasons.append("Bedrooms not confirmed")
        elif wanted and observed and wanted in observed:
            score += 4
            reasons.append("Bedroom preference appears to fit")

    if client["project"] and normalize_name(client["project"]) == listing.get("normalized_project"):
        score += 5
        reasons.append("Same project already discussed")

    score=min(int(round(score)),100)
    if required_missing:
        band = "alternative" if score >= 50 else "stretch"
    elif cap_alternative:
        band = "alternative"
    elif score >= 80 and (stated_top and pmin is not None and pmin <= stated_top):
        band = "best"
    elif score >= 60 or (budget_fits and score >= 50):
        band = "alternative"
    else:
        band = "stretch"
    return score, reasons, band, True, cap_alternative




# ---------------------------------------------------------------------------
# v18: commissions, attachments, saved Smart Match
# ---------------------------------------------------------------------------
def broker_commission_rate(conn, user_id):
    """Default commission rate (%) for a broker; 2.5 when unset."""
    if not user_id:
        return 2.5
    row = conn.execute("SELECT commission_rate FROM broker_settings WHERE user_id=?", (user_id,)).fetchone()
    if row is not None and row["commission_rate"] is not None:
        try:
            return float(row["commission_rate"])
        except (TypeError, ValueError):
            return 2.5
    return 2.5


def _parse_offered_amount(text):
    """Numeric value of an offered_price string (ranges, M/K, commas)."""
    a, b = parse_budget_text(text or "")
    if a is not None:
        return a
    if b is not None:
        return b
    return parse_number_token(text or "")


def _parse_saved_search_list(raw):
    """Unit types / locations stored for a saved search, as a list of strings.

    The save route stores a JSON array (``json.dumps``); form input arrives
    comma-separated and older rows may hold a plain comma-separated string,
    so accept both: JSON array first, comma-split fallback.
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    text = str(raw).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, list):
        return [str(x).strip() for x in parsed if str(x).strip()]
    if isinstance(parsed, str):
        return [parsed.strip()] if parsed.strip() else []
    return [p.strip() for p in text.split(",") if p.strip()]


def run_saved_matches(conn, version_id=None):
    """Re-run recommendation_score() for every saved search vs live inventory.

    Inserts new match_results rows; for each NEW match creates exactly one
    notifications row (kind='new_match') for the search owner and marks the
    match notified=1. Re-runs never duplicate (UNIQUE(saved_search_id,
    listing_id) + INSERT OR IGNORE). Returns the number of new matches.

    Multi-type (v19): a saved search with several unit types matches ANY of
    them — each listed type is tried with recommendation_score() and the best
    eligible score wins (threshold 42, as for a single type). Budget /
    location / space use the same rules as the live Smart Match.
    """
    inventory, _live = fetch_live_inventory(conn)
    searches = conn.execute("SELECT * FROM saved_searches").fetchall()
    new_count = 0
    now = utc_now_naive().isoformat()
    for s in searches:
        try:
            locs = json.loads(s["locations"] or "[]") or []
        except (ValueError, TypeError):
            locs = []
        unit_types = _parse_saved_search_list(s["unit_types"])
        if s["budget_min"] is not None and s["budget_max"] is not None:
            budget = f"{s['budget_min']}-{s['budget_max']}"
        elif s["budget_min"] is not None:
            budget = str(s["budget_min"])
        elif s["budget_max"] is not None:
            budget = str(s["budget_max"])
        else:
            budget = ""
        pseudo_base = {
            "preferred_locations_list": locs,
            "preferred_location": locs[0] if locs else "",
            "property_category": "",
            "preferred_developer": "",
            "preferred_project": "",
            "budget": budget,
            "preferred_unit_type": "",
            "unit_type": "",
            "preferred_space_min": s["space_min"],
            "preferred_space_max": s["space_max"],
            "bedrooms": "",
            "project": "",
        }
        # The budget window depends only on the budget, not the unit type,
        # so it is computed once per search.
        window = recommendation_window_for(pseudo_base)
        client_row = conn.execute("SELECT name FROM clients WHERE id=?", (s["client_id"],)).fetchone()
        client_name = client_row["name"] if client_row else f"Client #{s['client_id']}"
        for item in inventory:
            # Try every listed unit type; keep the best eligible score.
            # No listed type means "no unit-type preference" (one try, "").
            best_score = None
            for unit_type in (unit_types or [""]):
                pseudo = dict(pseudo_base)
                pseudo["preferred_unit_type"] = unit_type
                pseudo["unit_type"] = unit_type
                try:
                    score, _reasons, _band, eligible, _near = recommendation_score(pseudo, item, window)
                except Exception:
                    continue
                if not eligible:
                    continue
                if best_score is None or score > best_score:
                    best_score = score
            if best_score is None or best_score < 42:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO match_results(saved_search_id, listing_id, created_at) VALUES(?,?,?)",
                (s["id"], item["id"], now))
            if cur.rowcount == 0:
                continue
            title = f"New match for {client_name}"
            body = (f"{item.get('project') or 'Project'} · {item.get('location') or ''} · "
                    f"{item.get('unit_type') or 'Unit'} · {item.get('price_display_compact') or 'Price on request'}")
            conn.execute(
                "INSERT INTO notifications(user_id, client_id, kind, title, body, status, created_at) "
                "VALUES(?,?,?,?,?,'new',?)",
                (s["owner_id"], s["client_id"], "new_match", title, body, now))
            conn.execute(
                "UPDATE match_results SET notified=1 WHERE saved_search_id=? AND listing_id=?",
                (s["id"], item["id"]))
            new_count += 1
    conn.commit()
    return new_count
