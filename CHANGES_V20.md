# CHANGES_V20 — Broker Portal v20 (2026-11-26)

Professionalisation release: same product, same behaviour, same routes,
same UI text — just organised. Built from `broker-portal-v19` (v19 tree
copied, never modified in place). The original ZIP was never touched
(sha256 `a93427cf…613`, re-verified).

## How to run

Unchanged: double-click `run_portal.bat` (Windows) or `python app.py`
with `requirements.txt` installed. No new dependency. First login still
forces a password change. Existing `data/broker_portal.db` is migrated
additively on first start; no existing rows are rewritten. No schema
change in v20.

## 1 — Code split: app.py → portal/ package

`app.py` was 4,456 lines. It is now a 255-line thin entry point; the
implementation lives in `portal/` (see `ARCHITECTURE.md` for the full
layout and layering rules):

- `portal/core.py` — Flask app, config, data-dir resolution, session
  secret, Cairo timezone helpers, CSRF, security headers, login throttle,
  feature flags.
- `portal/db.py` — `db()`, `init_db()`, schema/migrations.
- `portal/utils.py` — pure helpers (stdlib only).
- `portal/auth.py` — session user, `login_required`, `log_audit`.
- `portal/inventory.py` — workbook import, live inventory, attachments.
- `portal/matching.py` — Smart Match, saved searches, commissions.
- `portal/intelligence.py` — WhatsApp update analysis.
- `portal/reports.py` — report data, XLSX + PDF export.
- `portal/i18n.py`, `portal/ai.py`, `portal/notifications.py` — moved
  verbatim from `portal_i18n.py` etc.; the top-level files are now shims
  (`import portal_i18n` still works).
- `portal/blueprints/` — real Flask Blueprints: `auth`, `dashboard`,
  `inventory`, `clients`, `reports`, `notifications`, `admin`. Registered
  with `name=""` so endpoint names stay bare (`url_for("dashboard")`).

Compatibility is guarded by `tests/test_v20_refactor.py`: all **61 routes
identical** to v19 (methods, URLs, endpoints), and every public name the
v19 `app` module exposed is still present on the v20 `app` module (only
addition: `create_app`). No test needed changing for the split.

## 2 — One design system (templates + style.css)

Audited all 24 templates and `static/style.css` (822 → 773 lines).
Brand unchanged: Charcoal `#242424`, Bone `#F1EBDD`, Barber Red `#C62832`.

**Bugs fixed while unifying (visible behaviour, fixed deliberately):**
- `.card` was broken: a stray `}` closed the rule early, so every plain
  card rendered with no background, border, radius, padding or shadow.
  Repaired; all cards now render as designed.
- `.btn.danger` was byte-identical to `.btn.primary`. Danger is now an
  outlined red button (fills red on hover), distinct from solid-red primary.
- Kanban had **no CSS at all** — layout came from inline styles with
  foreign `--hatch-widget-*` variables. `.kanban-board` / `.kanban-column` /
  `.kanban-card` now live in `style.css`; all foreign variables removed.
- Dark theme used three different pinks for accents while buttons stayed
  `#C62832`. One dark accent now: `#F26B74`.

**Unification (no wording changed):**
- One card (`.card` + modifiers), one pill (`.status-pill` + semantic
  `.status.*` / `.temp-pill`), one stat grid (`.stat-grid`), one row
  (`.row-item`), one alert (`.alert` + `.alert-danger` / `.alert-warning`),
  one table wrapper (`.table-wrap`), one label rule (6px gap).
  Deleted: `.dashboard-card`, `.tag`, `.update-type`, `.unit-table-wrap`,
  `.table-scroll`, `.compact-empty`, `.btn.ghost`, `.text-link`,
  `.phone-link`, `.money`/`.money-compact` classes, duplicate
  `.empty-state` / `.stat-grid` / `.source-pill` / `.icon-btn` (32px copy),
  the global `:where(button…)` rule, and all empty stub rules.
- Inline `style="…"` reduced from 33 to **1** — the genuinely dynamic
  dashboard target width, now a CSS variable (`--pct`). The three
  copy-pasted attachment blocks are one `.attachment-row` + `.upload-form`.
  All previously classless forms now have a class; `client_import.html`
  table is wrapped.
- Headings: `project_detail.html` h3-before-h2 fixed; `login.html` 40px
  h2-before-h1 fixed (hero is now a `<p class="display">`);
  `dashboard.html` / `listing.html` keep `.dashboard-hero` /
  `.detail-title-row` as documented exceptions to `.page-head`.
- RTL: `.ltr-num` (`direction:ltr; unicode-bidi:isolate`) on phone numbers,
  money, percentages and lat/lng outputs; `reports_print.html` restyled to
  brand tokens (`text-align:left` → `start`); breakpoints unified to 900px.
- Fonts: IBM Plex Sans Arabic added alongside Manrope (Google Fonts link
  in `base.html`, `--font-sans` stack) — Manrope has no Arabic glyphs, so
  Arabic UI previously fell back to unbranded system fonts.
- Tokens: added `--color-white`, `--color-text-on-accent`,
  `--color-panel`; all hardcoded `#fff` / `#141414` / `#1e1e1e` replaced;
  unused tokens removed (`--color-charcoal-2`, `--shadow-inset`,
  `--text-xl`, `--sp-10/--sp-12`, `--lh-tight`, `--tracking-normal`,
  `--font-serif`).

## 3 — Bug fix: the |money filter (behaviour change, documented)

In v19, `@app.template_filter("money")` decorated `normalize_phone_key`
instead of `money_filter`, so every `|money` use in templates ran the
phone-key function (digits only) instead of `format_money()`. The filter
is now correctly bound to `money_filter`. Money values in the UI now
render formatted (e.g. `2,000,000`) instead of digits-only. Guarded by
`tests/test_v20_refactor.py::test_money_filter_formats_money`.

## 4 — Cleanup: what was removed and why

- **Deleted file:** `cleanup_before_launch.py` — one-off pre-launch
  script, unreferenced, and it runs destructive prompts on import (no
  `__main__` guard). Archived copy sha256
  `ac9df5e537f0c2b1eee0430e04b43b3aadbedfe925d00f4781f3e0251c692014`
  (kept outside the delivered tree).
- **Dead functions:** `client_scope_sql()` (logic duplicated inline in
  `get_client_or_404()`); duplicate `_coerce_now_utc()` in `portal/reports.py`
  (live copy is `portal/notifications.py`); nested `_money()` in the
  dashboard handler consolidated into `portal/reports.py::_money_value()`.
- **Unused imports:** `shutil` (app.py shim), `date as _date`
  (portal/core.py), `import re` (portal/notifications.py,
  portal/blueprints/dashboard.py), `import os` (backup_portal_v18.py,
  build_release.py), redundant local `from flask import send_file`
  (admin blueprint).
- **Unused i18n keys (9):** `common.save`, `common.export`, `common.back`,
  `reports.title`, `reports.performance`, `notif.overdue`, `notif.due_today`,
  `notif.new_match`, `kanban.title`. One v19 test asserted `common.save`
  as a sample known key; it now asserts live key `common.cancel`
  (same intent, no weakening).
- **Fixed, not deleted:** `build_release.py` `INCLUDE_FILES` listed
  nonexistent `README.txt` and omitted the `portal/` package, the three
  `portal_*.py` shims and `start_office.bat` — a ZIP built from it would
  have failed on import. Fixed for the v20 layout.
- **Service worker:** cache name `broker-portal-v18` → `broker-portal-v20`.
- **Docs fixed:** `OFFICE_SETUP.md` (§1 `run_office.bat` does not create
  `.venv` — `start_office.bat` does; §7 backup retention clarified for
  both backup scripts; §8 update step now includes `portal/` +
  shims), `PROJECT_CONTEXT.md` (was 2026-11-21, 147 tests, single-file
  app — updated to v20), `PRODUCT.md` (UI is fully translated since v19,
  not English labels), `README.md` (rewritten, see below). `ARCHITECTURE.md`
  is new.
- **Kept deliberately:** both backup scripts (`backup_portal.py` for the
  scheduled daily backup, `backup_portal_v18.py` for the verified copy),
  `reports_print.html` and `project_form.html` (test-rendered, no route),
  `README_*.txt` history notes, `CHANGES_*` / `DEVELOPMENT_LOG.md`,
  `reset_admin_password.py`. `run_office.bat` kept (docs now point first
  install at `start_office.bat`).

## 5 — Documentation

- `README.md` rewritten: v20 banner, full feature list (correct Smart
  Match group names Best / Partial / Near-Budget), first run, team use,
  data/upgrades/backups, project layout, feature flags, tests.
- `ARCHITECTURE.md` is new: package layout, layering rules, blueprint
  table, where new code goes, design-system component list, data &
  deployment notes.

## What stayed identical

Routes (61/61), URLs, methods, endpoint names, form field names, template
names, session keys, DB schema, default accounts (`admin@local` /
`Admin123!`, `broker@local` / `Broker123!`), commission default (2.5%),
Arabic/English wording, feature flags. No new features, no new dependency.

## Tests

Baseline (v19 tree, before changes): **238 passed, 0 failed**.
Final suite: **243 passed, 0 failed** (238 baseline + 4
`tests/test_v20_refactor.py` route/layout guards + 1 CSS design-system
guard in the same file; the v19 `common.save` test assertion was moved to
a live key, see §4). Live smoke test: real server boot, `GET /login` →
200, Arabic dashboard + reports page renders. See `TEST_REPORT.md`.

## What was NOT done / deferred

- Automatic WhatsApp/email/Google Calendar sending, HTTPS hosting, full
  Arabic PDF, external AI provider — unchanged from v19.
- Translating stored enum values / notification bodies / audit text —
  unchanged from v19.
- Migrating off SQLite — unchanged.
- Unifying the two backup scripts into one canonical backup — both kept
  and documented; a future release can pick one.

## Rollback

Restore the v18 or v19 ZIP. v20 has no schema change, so a v19 database
works with v20 and vice versa. Disable any v18/v19 feature with
`BROKER_PORTAL_FEATURES` as before.
