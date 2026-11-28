# ARCHITECTURE — Broker Portal v20

Broker Portal is a single-host Flask / Jinja2 / SQLite CRM. v20 split the
former 4,456-line `app.py` monolith into a `portal` package. Behaviour,
routes, URLs, form fields, templates, session keys and the database schema
are unchanged from v19 — only where the code lives changed.

## Entry points

| File | Role |
|---|---|
| `app.py` | Thin entry point. `from portal import app` + re-exports of every public name the v19 module exposed, so `import app` keeps working (tests included). Run with `python app.py` or `run_portal.bat`. |
| `portal/__init__.py` | `create_app()` — registers all blueprints (with bare endpoint names, see below), Jinja filters (`money`, `money_compact`, `budget`, `display_dt`), the context processor (`inject()`), and the 413 handler. Called once at import. |
| `portal/core.py` | The Flask app object, config, data-dir resolution (`BROKER_PORTAL_DATA`), session secret, Cairo timezone helpers, CSRF, security headers, login throttle, feature flags (`BROKER_PORTAL_FEATURES`). |

## Layers (import only downwards)

```
utils  (stdlib only, pure helpers)
  ↑
core   (Flask app, config, time, CSRF, flags)
  ↑
db     (db(), init_db(), schema / migrations)
  ↑
auth / inventory / matching / intelligence / reports
  ↑
blueprints  (HTTP routes only — thin handlers)
  ↑
portal/__init__  (assembly: filters, context, registration)
```

- `portal/utils.py` — pure helpers: text/phone/number parsing, money
  formatting, canonical unit types, listing identity. No Flask, no DB.
- `portal/db.py` — `db()` connection, `init_db()` and all `CREATE TABLE` /
  migration statements. New tables/columns are added here, additively.
- `portal/auth.py` — `load_session_user()`, `login_required()`, `log_audit()`.
- `portal/inventory.py` — workbook import (`import_workbook`), live
  inventory, project groups, location matching, attachments.
- `portal/matching.py` — Smart Match scoring (`recommendation_score`),
  saved-search runs (`run_saved_matches`), commissions.
- `portal/intelligence.py` — WhatsApp update analysis and project-summary
  parsing (`analyze_update_text`, `parse_project_summary`).
- `portal/reports.py` — report aggregation, XLSX export, real PDF export.
- `portal/i18n.py` — the 755-key Arabic/English dictionary, `t()`,
  `lang_for()`, `direction()`. Top-level `portal_i18n.py` is a shim.
- `portal/ai.py` — local lead-seriousness score + message drafts (no
  external service). Top-level `portal_ai.py` is a shim.
- `portal/notifications.py` — in-app follow-up notifications.
  Top-level `portal_notifications.py` is a shim.

## Blueprints (`portal/blueprints/`)

| Blueprint | Routes |
|---|---|
| `auth` | `/login`, `/logout`, `/account/password`, `/lang/<lang>` |
| `dashboard` | `/dashboard`, `/` |
| `inventory` | `/projects`, `/project`, `/listing/<id>…`, favourites, offers, overrides |
| `clients` | `/clients…`, activities, opportunities, Kanban, saved searches, attachments, `/api/search` |
| `reports` | `/reports`, `/reports/export`, `/reports/export.pdf` |
| `notifications` | `/notifications`, `/clients/notifications`, seen/handled |
| `admin` | `/admin…`, upload/versions/users/audit, manual projects, AI import, update intelligence |

Blueprints are registered with `register_blueprint(bp, name="")` so endpoint
names stay bare (`url_for("dashboard")`, not `dashboard.dashboard`); the
`app.blueprints` registry is then restored to the real names. The route
contract is guarded by `tests/test_v20_refactor.py` (61 routes, snapshot
from v19).

## Where new code goes

- New page/route → the matching blueprint; keep handlers thin, put logic
  in the matching `portal/*.py` module.
- New pure helper → `portal/utils.py`; needs the DB → `portal/db.py` or the
  domain module; needs request/session → the blueprint.
- New template string → `portal/i18n.py` dictionary (both `en` and `ar`),
  never a hardcoded string in a template.
- New DB table/column → `portal/db.py` `init_db()`, additive only
  (`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE … ADD COLUMN`), with a
  migration path for existing databases.
- New feature → behind a `BROKER_PORTAL_FEATURES` flag (see `portal/core.py`)
  so it can be disabled without stopping the portal.

## Design system

One system in `static/style.css`, documented in `CHANGES_V20.md`:
`.page-head`, `.card`, `.btn` (+ `.primary` / `.danger` / `.mini` / `.wide`),
`.linkbtn`, `.back`, `.status-pill` (+ `.status.live/.draft/.archived`,
`.temp-pill`), `.nav-badge`, `.table-wrap`, `.client-form` / `.form-two` /
`.inline-form`, `.filters`, `.empty-state`, `.flash.*`, `.alert` (+
`.alert-danger` / `.alert-warning`), `.stat-grid`, `.row-item`, `.actions`,
`.kanban-board` / `.kanban-column` / `.kanban-card`. Brand: Charcoal
`#242424`, Bone `#F1EBDD`, Barber Red `#C62832` (dark accent `#F26B74`).
Arabic font: Manrope + IBM Plex Sans Arabic. Do not add one-off styles;
extend the component set instead.

## Data & deployment

- SQLite in `data/` (`broker_portal.db`), uploads in `data/uploads/`,
  session secret in `data/.session_secret`. Never commit or ship a live
  database; tests use a temporary `BROKER_PORTAL_DATA` directory.
- Single host, office LAN / VPN only. No HTTPS in this build; do not expose
  port 5000 publicly.
- Backups: `backup_portal_v18.py` (verified copy, 14-day retention,
  surfaced on the Admin page); `backup_portal.py` is the older SQLite-API
  variant kept for the scheduled daily backup.
- Release packaging: `build_release.py` (fixed in v20 for the `portal/`
  package).
