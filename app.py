"""Broker Portal v20 — thin entry point.

The implementation now lives in the `portal` package (see REFACTOR_NOTES.md).
This module exists so existing imports keep working unchanged:
`import app` gives the same Flask app (`app.app`) and every public
name the v19 module exposed, with identical behaviour.
"""
from portal import app, create_app
from portal.notifications import generate_followup_notifications
from portal.utils import coerce_now_utc as _coerce_now_utc

# Original v19 imports, kept verbatim so imported names stay available.
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, abort, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from pathlib import Path
from io import BytesIO
import sqlite3, json, re, os, uuid, secrets, traceback, time, hmac
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from openpyxl import load_workbook, Workbook
try:
    # v19: real PDF export. Guarded so a missing optional dependency never
    # takes the whole portal down; the PDF route returns 503 without it.
    from fpdf import FPDF as _FPDF
except ImportError:  # pragma: no cover - fpdf2 is in requirements.txt
    _FPDF = None
from portal_i18n import t as _i18n_t, lang_for as _lang_for, direction as _lang_dir
from portal_ai import lead_seriousness_score as _lead_score, followup_message as _followup_msg, match_message as _match_msg
from portal_notifications import generate_followup_notifications as _gen_followup_notifications

from portal import (
    budget_filter,
    inject,
    money_compact_filter,
    money_filter,
    upload_too_large,
)

from portal.auth import (
    VALID_ROLES,
    load_session_user,
    log_audit,
    login_required,
)

from portal.blueprints.admin import (
    _client_duplicates,
    _parse_client_import,
    admin,
    admin_add_manual_unit,
    admin_ai_project_create,
    admin_ai_project_import,
    admin_archive_manual_project,
    admin_audit,
    admin_delete_manual_unit,
    admin_edit_manual_project,
    admin_manual_project,
    admin_new_project,
    admin_upload_debug_log,
    client_duplicates,
    client_import_confirm,
    client_import_page,
    client_import_upload,
    create_manual_unit,
    find_duplicate_clients,
    merge_client,
    publish,
    restore,
    update_intelligence,
    upload,
    users,
    version_detail,
)

from portal.blueprints.auth import (
    change_password,
    index,
    login,
    logout,
    set_language,
)

from portal.blueprints.clients import (
    KANBAN_STATUSES,
    add_activity,
    add_client,
    add_opportunity,
    ai_assist,
    client_detail,
    client_notifications,
    clients,
    complete_followup,
    delete_attachment,
    delete_client,
    edit_client,
    get_client_or_404,
    global_search,
    opportunities_kanban,
    save_saved_search,
    serve_attachment,
    set_broker_commission,
    update_client_status,
    update_opportunity_status,
    upload_listing_attachment,
    upload_project_attachment,
)

from portal.blueprints.dashboard import (
    dashboard,
)

from portal.blueprints.inventory import (
    edit_listing,
    listing_detail,
    offer_listing_to_client,
    project_detail,
    projects,
    reset_listing_override,
    toggle_favorite,
)

from portal.blueprints.notifications import (
    _notification_or_404,
    notification_handle,
    notification_seen,
    notifications_page,
)

from portal.blueprints.reports import (
    reports,
    reports_export,
)

from portal.core import (
    BASE,
    CAIRO_TZ,
    DATA,
    DB,
    DEFAULT_PASSWORDS,
    FEATURES,
    LOGIN_MAX_FAILS,
    LOGIN_WINDOW,
    UPLOADS,
    _FEATURE_KEYS,
    _FORM_POST_RE,
    _LOGIN_FAILS,
    _feature_enabled,
    _feature_or_404,
    _load_features,
    _load_timezone,
    _login_key,
    _resolve_data_dir,
    cairo_day_utc_bounds,
    cairo_local_to_utc_naive,
    cairo_now,
    csrf_protect,
    display_dt,
    get_csrf_token,
    login_failed,
    login_locked,
    login_succeeded,
    security_headers,
    session_secret,
    upload_log,
    utc_naive_to_cairo_local_str,
)

from portal.db import (
    _rebuild_listings_for_manual_inventory,
    db,
    init_db,
)

from portal.intelligence import (
    _money_numbers,
    _update_type,
    analyze_update_text,
    parse_project_summary,
    update_summary_text,
)

from portal.inventory import (
    ATTACHMENT_ALLOWED_EXTS,
    ATTACHMENT_MAX_BYTES,
    _attachments_for_listing,
    _attachments_for_project,
    _save_attachment_file,
    build_project_groups,
    client_locations_for,
    fetch_live_inventory,
    import_workbook,
    live_version,
    location_options_for_inventory,
    refresh_listing_location_matches,
    row_to_listing,
)

from portal.matching import (
    BUDGET_LOWER_PCT,
    BUDGET_NEAR_PCT,
    _parse_offered_amount,
    _parse_saved_search_list,
    broker_commission_rate,
    recommendation_score,
    recommendation_window_for,
    run_saved_matches,
)

from portal.reports import (
    _broker_sales_target,
    _build_report_pdf,
    _build_xlsx,
    _money_value,
    _parse_report_period,
    _pdf_safe_text,
    _report_bounds,
    _report_data,
    _report_export_rows,
    _report_filters,
)

from portal.utils import (
    CANON,
    CANONICAL_UNIT_TYPES,
    COMMERCIAL_UNIT_KEYWORDS,
    LOCATION_ALIASES,
    _g,
    canonical_mapping,
    canonical_unit_type,
    classify_listing_category,
    clean,
    display_compact_range,
    display_range,
    format_money,
    format_money_compact,
    listing_uid,
    norm_header,
    normalize_location,
    normalize_name,
    normalize_phone,
    normalize_phone_key,
    normalize_text,
    normalize_unit,
    parse_additional_fields,
    parse_budget_text,
    parse_number_token,
    parse_space_text,
    split_numeric_range,
    utc_now_naive,
    utc_now_sql,
)

if __name__ == "__main__":
    # Simple log rotation for office deployments.
    for _log_name in ("portal.log", "upload_debug.log"):
        _lp = DATA / "logs" / _log_name
        try:
            if _lp.exists() and _lp.stat().st_size > 5 * 1024 * 1024:
                _lp.replace(_lp.with_suffix(_lp.suffix + ".1"))
        except Exception:
            pass
    init_db()
    refresh_listing_location_matches()
    host = os.environ.get("BROKER_PORTAL_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("BROKER_PORTAL_DEBUG", "0") == "1"
    if debug:
        app.run(host=host, port=port, debug=True)
    else:
        try:
            from waitress import serve
            serve(app, host=host, port=port, threads=8)
        except ImportError:
            print("Waitress is not installed; falling back to Flask's local server. Install requirements.txt for team use.")
            app.run(host=host, port=port, debug=False)
