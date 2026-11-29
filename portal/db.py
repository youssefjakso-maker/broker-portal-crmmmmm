"""Broker Portal v20 — db: SQLite connection, schema and migrations."""
import os
import secrets
import sqlite3
import tempfile

from werkzeug.security import check_password_hash, generate_password_hash

from .core import DATA, DB, DEFAULT_PASSWORDS
from .utils import (
    canonical_unit_type,
    classify_listing_category,
    listing_uid,
    normalize_location,
    normalize_name,
    normalize_unit,
    utc_now_naive,
)

def db():
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        # WAL cannot be enabled on a read-only filesystem (e.g. Vercel):
        # ignore the failure and keep the connection usable in the
        # default journal mode instead of crashing connection creation.
        pass
    return conn


def _rebuild_listings_for_manual_inventory(conn):
    """Migrate the listings table so manually-created units can live outside Excel versions.

    Existing listing ids are preserved, and the legacy opportunities/favorites
    foreign-key targets continue to point to the rebuilt `listings` table.
    """
    info = conn.execute("PRAGMA table_info(listings)").fetchall()
    columns = {r[1]: r for r in info}
    needs_rebuild = (
        not info
        or columns.get("version_id", [None, None, None, 0])[3] == 1
        or "source_type" not in columns
        or "manual_project_id" not in columns
        or "created_by" not in columns
        or "updated_by" not in columns
    )
    if not needs_rebuild:
        return

    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("PRAGMA legacy_alter_table=ON")
    conn.execute("ALTER TABLE listings RENAME TO listings_before_manual_inventory")
    conn.executescript("""
    CREATE TABLE listings(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version_id INTEGER,
        source_sheet TEXT,
        source_row INTEGER,
        original_json TEXT NOT NULL DEFAULT '{}',
        developer TEXT,
        project TEXT,
        location TEXT,
        price_m2_min REAL,
        price_m2_max REAL,
        total_price_min REAL,
        total_price_max REAL,
        space_min REAL,
        space_max REAL,
        payment_plan TEXT,
        unit_type TEXT,
        unit_type_canonical TEXT,
        category TEXT DEFAULT '',
        delivery TEXT,
        finishing TEXT,
        maintenance TEXT,
        project_location TEXT,
        company_location TEXT,
        normalized_developer TEXT,
        normalized_project TEXT,
        normalized_location TEXT,
        normalized_unit_type TEXT,
        manual_json TEXT DEFAULT '{}',
        manual_updated_at TEXT,
        source_type TEXT NOT NULL DEFAULT 'excel',
        listing_uid TEXT,
        manual_project_id INTEGER,
        created_by INTEGER,
        updated_by INTEGER,
        FOREIGN KEY(version_id) REFERENCES versions(id),
        FOREIGN KEY(manual_project_id) REFERENCES manual_projects(id)
    );
    """)
    new_cols = {r[1] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
    old_cols = {r[1] for r in conn.execute("PRAGMA table_info(listings_before_manual_inventory)").fetchall()}
    shared = [c for c in [
        "id", "version_id", "source_sheet", "source_row", "original_json", "developer", "project", "location",
        "price_m2_min", "price_m2_max", "total_price_min", "total_price_max", "space_min", "space_max",
        "payment_plan", "unit_type", "delivery", "finishing", "maintenance", "project_location", "company_location",
        "normalized_developer", "normalized_project", "normalized_location", "normalized_unit_type", "manual_json", "manual_updated_at",
        "listing_uid", "unit_type_canonical"
    ] if c in old_cols and c in new_cols]
    target = shared + [c for c in ["source_type", "manual_project_id", "created_by", "updated_by"] if c not in shared]
    select = shared[:]
    for c in target[len(shared):]:
        if c == "source_type": select.append("'excel'")
        else: select.append("NULL")
    conn.execute(
        f"INSERT INTO listings({','.join(target)}) SELECT {','.join(select)} FROM listings_before_manual_inventory"
    )
    conn.execute("DROP TABLE listings_before_manual_inventory")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_listings_version ON listings(version_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_listings_manual_project ON listings(manual_project_id)")
    conn.execute("PRAGMA legacy_alter_table=OFF")
    conn.execute("PRAGMA foreign_keys=ON")


def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('admin','broker')),
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        must_change_password INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS versions(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        filename TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('draft','live','archived')),
        created_at TEXT NOT NULL,
        created_by INTEGER,
        total_rows INTEGER DEFAULT 0,
        imported_rows INTEGER DEFAULT 0,
        rejected_rows INTEGER DEFAULT 0,
        warnings INTEGER DEFAULT 0,
        serious_errors INTEGER DEFAULT 0,
        summary_json TEXT
    );

    CREATE TABLE IF NOT EXISTS manual_projects(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project TEXT NOT NULL,
        developer TEXT DEFAULT '',
        location TEXT DEFAULT '',
        project_location TEXT DEFAULT '',
        company_location TEXT DEFAULT '',
        description TEXT DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        created_by INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(created_by) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS listings(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        version_id INTEGER,
        source_sheet TEXT,
        source_row INTEGER,
        original_json TEXT NOT NULL DEFAULT '{}',
        developer TEXT,
        project TEXT,
        location TEXT,
        price_m2_min REAL,
        price_m2_max REAL,
        total_price_min REAL,
        total_price_max REAL,
        space_min REAL,
        space_max REAL,
        payment_plan TEXT,
        unit_type TEXT,
        unit_type_canonical TEXT,
        category TEXT DEFAULT '',
        delivery TEXT,
        finishing TEXT,
        maintenance TEXT,
        project_location TEXT,
        company_location TEXT,
        normalized_developer TEXT,
        normalized_project TEXT,
        normalized_location TEXT,
        normalized_unit_type TEXT,
        manual_json TEXT DEFAULT '{}',
        manual_updated_at TEXT,
        source_type TEXT NOT NULL DEFAULT 'excel',
        listing_uid TEXT,
        manual_project_id INTEGER,
        created_by INTEGER,
        updated_by INTEGER,
        FOREIGN KEY(version_id) REFERENCES versions(id),
        FOREIGN KEY(manual_project_id) REFERENCES manual_projects(id)
    );

    CREATE TABLE IF NOT EXISTS clients(
        id INTEGER PRIMARY KEY AUTOINCREMENT, broker_id INTEGER NOT NULL,
        name TEXT NOT NULL, phone TEXT NOT NULL, email TEXT DEFAULT '', project TEXT, offered_price TEXT,
        budget TEXT, unit_type TEXT, notes TEXT, followup_at TEXT,
        status TEXT NOT NULL DEFAULT 'Pending', source TEXT DEFAULT '', temperature TEXT DEFAULT 'Warm',
        preferred_location TEXT DEFAULT '', preferred_unit_type TEXT DEFAULT '', preferred_space_min REAL, preferred_space_max REAL,
        bedrooms TEXT DEFAULT '', bathrooms TEXT DEFAULT '', purpose TEXT DEFAULT '', budget_flexibility TEXT DEFAULT 'Flexible',
        next_action TEXT DEFAULT 'Follow Up', lost_reason TEXT DEFAULT '',
        property_category TEXT DEFAULT '', preferred_developer TEXT DEFAULT '', preferred_project TEXT DEFAULT '',
        priority TEXT DEFAULT 'Normal',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        created_by INTEGER, assigned_to INTEGER,
        FOREIGN KEY(broker_id) REFERENCES users(id),
        FOREIGN KEY(created_by) REFERENCES users(id),
        FOREIGN KEY(assigned_to) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS client_locations(
        client_id INTEGER NOT NULL,
        location TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(client_id, location),
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS opportunities(
        id INTEGER PRIMARY KEY AUTOINCREMENT, client_id INTEGER NOT NULL, listing_id INTEGER,
        project TEXT DEFAULT '', unit_label TEXT DEFAULT '', offered_price TEXT DEFAULT '',
        status TEXT DEFAULT 'New', temperature TEXT DEFAULT 'Warm', notes TEXT DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        commission_rate REAL, commission_value REAL,
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE,
        FOREIGN KEY(listing_id) REFERENCES listings(id)
    );

    -- v18: file attachments for manual projects and listings (bytes live on
    -- disk under DATA/uploads, never in the DB).
    CREATE TABLE IF NOT EXISTS attachments(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK(kind IN ('project','listing')),
        project_id INTEGER, listing_id INTEGER,
        filename TEXT NOT NULL, original_name TEXT NOT NULL,
        content_type TEXT DEFAULT '', size_bytes INTEGER DEFAULT 0,
        uploaded_by INTEGER, uploaded_at TEXT NOT NULL,
        FOREIGN KEY(project_id) REFERENCES manual_projects(id) ON DELETE CASCADE,
        FOREIGN KEY(listing_id) REFERENCES listings(id) ON DELETE CASCADE,
        FOREIGN KEY(uploaded_by) REFERENCES users(id)
    );

    -- v18: per-broker default commission rate (percent). Absent = 2.5%.
    CREATE TABLE IF NOT EXISTS broker_settings(
        user_id INTEGER PRIMARY KEY,
        commission_rate REAL NOT NULL DEFAULT 2.5,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );

    -- v18: saved Smart Match searches and their matched listings.
    CREATE TABLE IF NOT EXISTS saved_searches(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER NOT NULL, owner_id INTEGER NOT NULL,
        budget_min REAL, budget_max REAL,
        locations TEXT NOT NULL DEFAULT '[]',
        unit_types TEXT NOT NULL DEFAULT '[]',
        space_min REAL, space_max REAL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE,
        FOREIGN KEY(owner_id) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS match_results(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        saved_search_id INTEGER NOT NULL, listing_id INTEGER NOT NULL,
        created_at TEXT NOT NULL, notified INTEGER NOT NULL DEFAULT 0,
        UNIQUE(saved_search_id, listing_id),
        FOREIGN KEY(saved_search_id) REFERENCES saved_searches(id) ON DELETE CASCADE,
        FOREIGN KEY(listing_id) REFERENCES listings(id) ON DELETE CASCADE
    );

    -- v18: in-app notifications (also used by other v18 work; IF NOT EXISTS
    -- keeps both writers compatible).
    CREATE TABLE IF NOT EXISTS notifications(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER, client_id INTEGER,
        kind TEXT DEFAULT '', title TEXT DEFAULT '', body TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','seen','handled')),
        created_at TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE
    );

    -- Task 2: password-reset tokens (raw token is never stored, only its
    -- SHA-256 hash; see portal/password_reset.py).
    CREATE TABLE IF NOT EXISTS password_resets(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        token_hash TEXT UNIQUE NOT NULL,
        expires_at TEXT NOT NULL,
        used_at TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );

    -- Task 6: follow-up reminder email delivery log (idempotency + retries).
    CREATE TABLE IF NOT EXISTS email_deliveries(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER,
        followup_at TEXT,
        recipient_kind TEXT CHECK(recipient_kind IN ('broker','client')),
        recipient_email TEXT,
        status TEXT CHECK(status IN ('sent','failed','skipped')),
        attempts INTEGER DEFAULT 0,
        error TEXT DEFAULT '',
        sent_at TEXT,
        created_at TEXT,
        UNIQUE(client_id, followup_at, recipient_kind, recipient_email)
    );

    CREATE TABLE IF NOT EXISTS activities(
        id INTEGER PRIMARY KEY AUTOINCREMENT, client_id INTEGER NOT NULL, opportunity_id INTEGER,
        activity_type TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, created_by INTEGER,
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE,
        FOREIGN KEY(opportunity_id) REFERENCES opportunities(id)
    );

    CREATE TABLE IF NOT EXISTS favorites(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, listing_id INTEGER NOT NULL,
        created_at TEXT NOT NULL, UNIQUE(user_id, listing_id),
        FOREIGN KEY(user_id) REFERENCES users(id), FOREIGN KEY(listing_id) REFERENCES listings(id)
    );

    CREATE TABLE IF NOT EXISTS audit_logs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_id INTEGER,
        action TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        entity_id TEXT,
        details TEXT DEFAULT '',
        created_at TEXT NOT NULL,
        FOREIGN KEY(actor_id) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS update_intelligence(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_text TEXT NOT NULL,
        summary_json TEXT NOT NULL DEFAULT '{}',
        created_by INTEGER,
        created_at TEXT NOT NULL,
        FOREIGN KEY(created_by) REFERENCES users(id)
    );

    -- P1.7.1: ownership transfer history foundation (schema only).
    -- Existing clients keep their current clients.assigned_to; no backfill is performed.
    CREATE TABLE IF NOT EXISTS broker_ownership_history(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        client_id INTEGER NOT NULL,
        previous_owner_id INTEGER,
        new_owner_id INTEGER NOT NULL,
        admin_id INTEGER NOT NULL,
        reason TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE,
        FOREIGN KEY(previous_owner_id) REFERENCES users(id),
        FOREIGN KEY(new_owner_id) REFERENCES users(id),
        FOREIGN KEY(admin_id) REFERENCES users(id)
    );

    -- v18 reminders (in-app only): one row per follow-up reminder.
    CREATE TABLE IF NOT EXISTS notifications(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        client_id INTEGER,
        kind TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','seen','handled')),
        created_at TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE CASCADE
    );
    """)
    _rebuild_listings_for_manual_inventory(conn)

    # v18 migrations: lat/lng on manual projects; commission on opportunities.
    existing_projects = {r[1] for r in conn.execute("PRAGMA table_info(manual_projects)").fetchall()}
    for col, ddl in {"lat": "REAL", "lng": "REAL"}.items():
        if col not in existing_projects:
            conn.execute(f"ALTER TABLE manual_projects ADD COLUMN {col} {ddl}")
    existing_opps = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)").fetchall()}
    for col, ddl in {"commission_rate": "REAL", "commission_value": "REAL"}.items():
        if col not in existing_opps:
            conn.execute(f"ALTER TABLE opportunities ADD COLUMN {col} {ddl}")

    # Migrate fields added in CRM and controlled-matching iterations.
    existing_users = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "must_change_password" not in existing_users:
        conn.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
    # Any account still using a shipped default password must change it at next login.
    for u in conn.execute("SELECT id,email,password_hash FROM users").fetchall():
        default = DEFAULT_PASSWORDS.get((u["email"] or "").lower())
        if default and check_password_hash(u["password_hash"], default):
            conn.execute("UPDATE users SET must_change_password=1 WHERE id=?", (u["id"],))

    existing_clients = {r[1] for r in conn.execute("PRAGMA table_info(clients)").fetchall()}
    for col, ddl in {
        "email":"TEXT DEFAULT ''",
        "source":"TEXT DEFAULT ''", "temperature":"TEXT DEFAULT 'Warm'", "preferred_location":"TEXT DEFAULT ''",
        "preferred_unit_type":"TEXT DEFAULT ''", "preferred_space_min":"REAL", "preferred_space_max":"REAL",
        "bedrooms":"TEXT DEFAULT ''", "bathrooms":"TEXT DEFAULT ''", "purpose":"TEXT DEFAULT ''",
        "budget_flexibility":"TEXT DEFAULT 'Flexible'", "next_action":"TEXT DEFAULT 'Follow Up'",
        "lost_reason":"TEXT DEFAULT ''", "created_by":"INTEGER", "assigned_to":"INTEGER",
        "property_category":"TEXT DEFAULT ''", "preferred_developer":"TEXT DEFAULT ''",
        "preferred_project":"TEXT DEFAULT ''", "priority":"TEXT DEFAULT 'Normal'"
    }.items():
        if col not in existing_clients:
            conn.execute(f"ALTER TABLE clients ADD COLUMN {col} {ddl}")
    conn.execute("UPDATE clients SET assigned_to=COALESCE(assigned_to,broker_id)")
    conn.execute("UPDATE clients SET created_by=COALESCE(created_by,broker_id)")
    conn.execute("UPDATE clients SET broker_id=assigned_to WHERE assigned_to IS NOT NULL")

    # Backfill multi-location junction from legacy single preferred_location.
    for r in conn.execute("SELECT id, preferred_location FROM clients").fetchall():
        loc = (r["preferred_location"] or "").strip()
        if loc:
            try:
                conn.execute("INSERT OR IGNORE INTO client_locations(client_id, location, created_at) VALUES(?,?,?)",
                             (r["id"], loc, utc_now_naive().isoformat()))
            except Exception:
                pass

    existing_listings = {r[1] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
    for col, ddl in {
        "normalized_developer":"TEXT", "normalized_project":"TEXT", "normalized_location":"TEXT", "normalized_unit_type":"TEXT",
        "manual_json":"TEXT DEFAULT '{}'", "manual_updated_at":"TEXT", "source_type":"TEXT NOT NULL DEFAULT 'excel'",
        "manual_project_id":"INTEGER", "created_by":"INTEGER", "updated_by":"INTEGER",
        "category":"TEXT DEFAULT ''", "listing_uid":"TEXT",
        "unit_type_canonical":"TEXT"
    }.items():
        if col not in existing_listings:
            conn.execute(f"ALTER TABLE listings ADD COLUMN {col} {ddl}")

    # Backfill listing_uid for any row that does not have one yet.
    for r in conn.execute("SELECT * FROM listings WHERE listing_uid IS NULL OR listing_uid=''").fetchall():
        uid = listing_uid(r, is_db=True)
        conn.execute("UPDATE listings SET listing_uid=? WHERE id=?", (uid, r["id"]))

    # Backfill unit_type_canonical (additive; identity unaffected).
    for r in conn.execute("SELECT id, unit_type, unit_type_canonical FROM listings").fetchall():
        if (r["unit_type_canonical"] or "").strip():
            continue
        c = canonical_unit_type(r["unit_type"] or "")
        if c:
            conn.execute("UPDATE listings SET unit_type_canonical=? WHERE id=?", (c, r["id"]))

    # Targeted correction: clear canonical/category for previously-stored unknown
    # values (idempotent; does not touch raw unit_type, listing_uid, or ids).
    for r in conn.execute("SELECT id, unit_type, unit_type_canonical FROM listings").fetchall():
        if canonical_unit_type(r["unit_type"] or "") == "" and (r["unit_type_canonical"] or "").strip():
            conn.execute("UPDATE listings SET unit_type_canonical='' WHERE id=?", (r["id"],))
    for r in conn.execute("SELECT id, unit_type, category FROM listings").fetchall():
        if classify_listing_category(r["unit_type"] or "") == "" and (r["category"] or "").strip():
            conn.execute("UPDATE listings SET category='' WHERE id=?", (r["id"],))

    # Backfill listing category from unit_type when empty (derived, not invented).
    for r in conn.execute("SELECT id, unit_type, category FROM listings").fetchall():
        if (r["category"] or "").strip():
            continue
        cat = classify_listing_category(r["unit_type"] or "")
        if cat:
            conn.execute("UPDATE listings SET category=? WHERE id=?", (cat, r["id"]))

    # Rebuild normalized search/filter fields for older imports.
    rows_to_norm = conn.execute("SELECT id,developer,project,location,unit_type FROM listings WHERE normalized_location IS NULL OR normalized_location='' OR normalized_developer IS NULL OR normalized_developer='' OR normalized_project IS NULL OR normalized_project='' OR normalized_unit_type IS NULL OR normalized_unit_type=''").fetchall()
    for rr in rows_to_norm:
        conn.execute("UPDATE listings SET normalized_developer=?,normalized_project=?,normalized_location=?,normalized_unit_type=? WHERE id=?",(normalize_name(rr["developer"]),normalize_name(rr["project"]),normalize_location(rr["location"]),normalize_unit(rr["unit_type"]),rr["id"]))

    # Repair legacy price ranges stored as negative or reversed values.
    conn.execute("""
        UPDATE listings
        SET total_price_min = CASE
                WHEN total_price_min IS NULL AND total_price_max IS NULL THEN NULL
                WHEN total_price_min IS NULL THEN ABS(total_price_max)
                WHEN total_price_max IS NULL THEN ABS(total_price_min)
                ELSE MIN(ABS(total_price_min), ABS(total_price_max))
            END,
            total_price_max = CASE
                WHEN total_price_min IS NULL AND total_price_max IS NULL THEN NULL
                WHEN total_price_min IS NULL THEN ABS(total_price_max)
                WHEN total_price_max IS NULL THEN ABS(total_price_min)
                ELSE MAX(ABS(total_price_min), ABS(total_price_max))
            END
        WHERE (total_price_min IS NOT NULL AND total_price_min < 0)
           OR (total_price_max IS NOT NULL AND total_price_max < 0)
           OR (total_price_min IS NOT NULL AND total_price_max IS NOT NULL AND total_price_min > total_price_max)
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_clients_assigned_to ON clients(assigned_to)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_clients_followup ON clients(followup_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_user_status ON notifications(user_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(created_at)")
    conn.commit()

    admin = conn.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone()
    if not admin:
        # Fresh install only: no shipped default password. Use an explicit
        # override when provided, otherwise generate a one-time password.
        # Existing databases never reach this branch (an admin already exists).
        password = os.environ.get("BROKER_PORTAL_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        conn.execute(
            "INSERT INTO users(email,password_hash,role,created_at,must_change_password) VALUES(?,?,?,?,1)",
            ("admin@local", generate_password_hash(password), "admin", utc_now_naive().isoformat())
        )
        print(
            "Broker Portal first run: admin login is admin@local / "
            f"{password} (one-time password — change it at first login; "
            f"also saved in {DATA / '.admin_password_once'})",
            flush=True,
        )
        _write_one_time_admin_password(password)
    conn.commit()
    conn.close()


def _write_one_time_admin_password(password):
    """Atomically write the fresh-install admin password with mode 0o600.

    A failure must not break startup: the password is also printed to the
    console, so warn and continue instead of raising.
    """
    path = DATA / ".admin_password_once"
    tmp_name = None
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(DATA), prefix=".admin_password_once.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(password)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        print(f"WARNING: could not write one-time admin password file {path}: {exc}", flush=True)
