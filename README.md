# Broker Portal — v20

A private real-estate brokerage workspace for Admins and Brokers. It
combines the company's Excel inventory with Admin-created projects/units
and a broker CRM in one application.

> **v20:** professionalisation release — the app is now split into the
> `portal` package (see `ARCHITECTURE.md`), the UI uses one design system,
> and dead code was removed. No behaviour changed. See `CHANGES_V20.md`.
>
> **v19:** full Arabic UI (755 keys, RTL), Smart Match multi-type fix,
> real server-generated PDF export. **v18:** reports & export, in-app
> reminders, attachments + map, Kanban + commissions, saved Smart Match,
> client Excel import with duplicate merge, Arabic toggle + PWA, automatic
> backup, local AI assist. All behind `BROKER_PORTAL_FEATURES` flags.

## What it does

### Inventory and projects
- One Projects view groups inventory by project; opening a project shows
  its units.
- Excel `.xlsx` / `.xlsm` upload, draft validation, publish, archive and
  restore. The importer understands the workbook's original headers
  (including existing misspellings such as `Sapce`, `Dlivery date`,
  `Finshing`, `Porject Location`, and `Compeny loction`). Original source
  values and extra columns are retained.
- Admin-only manual project creation, project editing, unit creation, unit
  editing, and project archive/restore. Manually created units are stored
  independently of Excel versions and remain available when a new Excel
  version is published.
- Admin-only listing overrides retain the original Excel values, show the
  final values, and keep a change history. Individual fields can be reset
  to the source value.
- The included workbook `data/projects Upated9-11 (1).xlsx` is a source copy
  for convenience; it is **not** imported or published automatically.
  Upload it through Data Management when ready.
- Attachments (images + PDF, 8 MB limit) on projects and listings, with an
  OpenStreetMap link when a project has coordinates.

### Smart Match
- Rule-based, local recommendations grouped as Best, Partial, and
  Near-Budget, with reasons for each result. Saved searches re-run on
  publish and notify the broker once per new matching unit.
- Client Preferred Location is a dropdown populated from the currently
  active Excel inventory plus active Admin-created units. It uses the
  portal's controlled area labels and keeps Sheikh Zayed and New Zayed
  separate.
- The workbook's `RES` unit category is represented in client qualification
  as `Residential (RES)`. It remains distinct from `Apartment`; the source
  does not label every `RES` row as an Apartment.
- Budget flexibility: Strict = 90–130% of target; Flexible = 80–160%;
  Very Flexible = 70–180%.
- Recommendations search the current published Excel inventory and active
  Admin-created units.

### CRM and ownership
- Client qualification, lead source, temperature, preferred area/unit/size,
  budget flexibility, next action, follow-up date, notes, activity timeline
  and opportunities.
- A broker sees only clients currently assigned to that broker. Admin can
  see all clients.
- `Created By` remains the original creator. `Assigned To` is the current
  owner and can be changed by Admin.
- When Admin transfers a client, the new broker gains access and the
  previous broker loses access. Activities and opportunities follow the
  same client access rules.
- Dashboard follow-ups, in-app notifications, global search, quick
  Add-to-Client, favorites, WhatsApp summaries and payment calculator.
- Opportunity Kanban with drag-and-drop; commission auto-calculated on Won
  (default 2.5%, set per broker or per deal by Admin).
- Reports page with period/broker/project filters and Excel + real PDF
  export (PDF uses English headings — Arabic does not shape in fpdf2; use
  Excel for full Arabic text). Every export is audit-logged.
- Client Excel import with draft review and duplicate detection by
  normalized phone, plus an Admin merge screen (never auto-deletes).
- Local AI assist: transparent lead-seriousness score and message drafts
  built only from real data in the system. Nothing is sent anywhere;
  no external AI service is used.

### Roles and permissions

**Admin** can manage Excel inventory, publish/restore versions, create and
manage manual projects/units, edit/reset listing overrides, create/disable
broker accounts, reset broker passwords, transfer clients, set commission
rates, and view the Audit Log.

**Broker** can browse published/active inventory, use Smart Match and the
payment calculator, and manage only their assigned clients, opportunities,
activities and follow-ups. Brokers cannot create/edit/delete inventory or
access Admin routes. These restrictions are checked on the server as well
as hidden in the interface.

## First run on Windows

1. Install Python 3.10 or newer and enable **Add Python to PATH**.
2. Extract the ZIP into a folder where the team account can read/write.
3. Double-click `run_portal.bat`. It creates a local virtual environment
   and installs the packages in `requirements.txt`.
4. On the host computer, open `http://127.0.0.1:5000`.
5. On first run, the portal creates the admin account with a one-time
   password. It is printed on the console at startup and saved in
   `data/.admin_password_once` (readable only by the file owner). Log in
   as `admin@local` with that password; the portal forces you to change
   it at first login. Delete the file once you have logged in. To choose
   the initial admin password yourself instead, set
   `BROKER_PORTAL_ADMIN_PASSWORD` before the first startup.

For a fresh database, the only account is the admin:

| Role | Email | Initial password |
|---|---|---|
| Admin | `admin@local` | One-time password (see step 5 above) |

There is no default broker account: an admin creates broker accounts
from inside the portal (Admin → Users). New and reset broker passwords
must be at least 10 characters. Existing databases keep their existing
accounts and password hashes; the default admin is created only when
the database has no Admin account.

## Using it with the broker team

The batch file listens on `127.0.0.1` (this computer only) by default. To
let other computers on the office network connect, set
`BROKER_PORTAL_HOST=0.0.0.0` before running. Other computers on the **same
private office network** can connect. On the host computer, run `ipconfig`
and find its IPv4 address. Brokers open `http://HOST-PC-IP:5000` in their
browsers. Allow inbound TCP port `5000` through Windows Firewall on the
host if required. See `OFFICE_SETUP.md` for static IP, auto-start and the
daily backup schedule.

Keep the host computer running while the team uses the portal. Everyone
must connect to this **one hosted instance** so that all users share the
same `data/broker_portal.db`; do not run separate copies on every broker's
computer, or their data will diverge.

This package is intended for a private LAN or private VPN. It is not
configured for direct public-Internet exposure or HTTPS. Do not forward
port 5000 to the public Internet. For remote access, use an
organization-managed VPN/private network.

## Data, upgrades and backups

- The SQLite database, uploaded Excel files and session secret are stored
  in `data/`.
- Back up the entire `data/` folder regularly. For a consistent backup,
  stop the portal before copying it. `backup_portal_v18.py` makes a
  verified copy (14-day retention); the Admin page shows the latest backup
  status. The older `backup_portal.py` / `backup_portal.bat` pair is the
  scheduled daily backup (30 copies).
- When installing a newer release, stop the portal, keep the existing
  `data/` folder, replace the application files (`app.py`, `portal/`,
  `portal_i18n.py`, `portal_ai.py`, `portal_notifications.py`,
  `templates/`, `static/`), then start it again. Do not overwrite the live
  database with a blank one.
- On first startup, the app initializes/migrates the database. Existing
  user accounts, imported versions and CRM records are preserved by the
  supported migrations (additive only).
- The session secret is generated locally on first startup and saved in
  `data/.session_secret`; keep it with the database between
  restarts/backups.

## Workbook validation note

The included source workbook was checked with the current importer: 218
rows imported, 0 rejected, 0 serious errors, 2 warnings and 68
informational notes. Informational notes do not block publishing; serious
errors do. Review the actual draft summary in Data Management before
publishing any updated workbook.

## Project layout

```
app.py                    Thin entry point (from portal import app)
portal/                   The application package (see ARCHITECTURE.md)
  core.py                 Flask app, config, time, CSRF, feature flags
  db.py                   SQLite schema / migrations
  utils.py                Pure helpers (parsing, money, unit types)
  auth.py                 Session, login_required, audit log
  inventory.py            Workbook import, live inventory, attachments
  matching.py             Smart Match, saved searches, commissions
  intelligence.py         WhatsApp update analysis
  reports.py              Report data, XLSX + PDF export
  i18n.py / ai.py / notifications.py
  blueprints/             auth, dashboard, inventory, clients,
                          reports, notifications, admin
portal_i18n.py            Shim — re-exports portal.i18n
portal_ai.py              Shim — re-exports portal.ai
portal_notifications.py   Shim — re-exports portal.notifications
templates/                24 Jinja2 pages (Arabic + English, RTL)
static/                   style.css (one design system), PWA files
tests/                    pytest suite (see below)
data/                     Database, uploads, session secret (not shipped)
```

## Feature flags

Every v18/v19 feature is behind a flag in `BROKER_PORTAL_FEATURES`
(comma list; unset = all on). A disabled feature's routes return 404.
Keys: `reports, reminders, attachments, kanban, saved_match,
client_import, i18n, ai_assist`.
Example: `BROKER_PORTAL_FEATURES=reports,reminders`.

## Email (Gmail SMTP) and reminders

Email features (forgot-password reset links, follow-up reminders to the
broker and the client) send through Gmail SMTP (`smtp.gmail.com:587`,
STARTTLS). There are no host/port variables — only these:

| Variable | Meaning |
|---|---|
| `BROKER_PORTAL_MAIL_USER` | The Gmail address that sends the mail (e.g. the admin's Gmail). |
| `BROKER_PORTAL_MAIL_PASSWORD` | A Gmail **App Password** (16 characters), **not** the account password. |
| `BROKER_PORTAL_MAIL_FROM` | Optional display sender address; defaults to `BROKER_PORTAL_MAIL_USER`. |
| `BROKER_PORTAL_REMINDER_TOKEN` | Shared secret for the reminder endpoint (below); at least 32 characters, randomly generated. |

The `email` feature flag (see Feature flags above) must be on, and the
mail user + password must be set, or no mail is sent.

### Gmail App Password steps

1. On the sending Gmail account, turn on **2-Step Verification**
   (Google Account → Security).
2. Still under Security, open **App Passwords**
   (`myaccount.google.com/apppasswords`), generate one (app: Mail,
   device: Other), and copy the 16-character code.
3. Set that code as `BROKER_PORTAL_MAIL_PASSWORD`. Never use the
   account's own password here.
4. **Changing the Gmail account password invalidates the App
   Password**: generate a new App Password and update
   `BROKER_PORTAL_MAIL_PASSWORD` afterwards, or mail stops working.

### Where to set the variables (security warning)

Set mail variables as **Windows user environment variables** on the
office host — via `setx` (e.g.
`setx BROKER_PORTAL_MAIL_USER "you@gmail.com"`) or System Properties →
Environment Variables — and, on the PythonAnywhere deployment, in the
**Web tab** (environment variables section). **Never put them in any
file inside the repo — not even `start_office.bat`**, because it is
pushed to GitHub and shipped inside the release zip. The same applies
to `BROKER_PORTAL_REMINDER_TOKEN`: generate it once, set the same
value on the host serving the endpoint, and share it only with whoever
configures the cron.

### Scheduler (chosen setup): free external cron

Reminder emails are sent by a free external cron service
([cron-job.org](https://cron-job.org)) calling the portal every
**15 minutes**:

- URL: `POST https://jaksoo.pythonanywhere.com/internal/reminders/run`
- Header: `X-Reminder-Token: <the BROKER_PORTAL_REMINDER_TOKEN value>`
- No login session and no CSRF token — the header is the only auth
  (wrong or missing token → 401; no token configured → 404).

The cron targets the **PythonAnywhere deployment** (the preferred
online copy). If the office copy later becomes the primary live copy,
the scheduler target changes accordingly.

### Fallback: no scheduler

Without a cron, email reminders simply do not go out — but **in-system
reminders already work today**: they are generated lazily (lazy
generation) when the follow-up dashboard is opened, so the team still
sees due follow-ups inside the portal.

## Tests

```bash
python -m pytest            # full suite, uses a temp BROKER_PORTAL_DATA dir
```

Tests never touch the project's `data/` folder. `tests/test_v20_refactor.py`
guards the v20 contract: all 61 routes identical to v19, the `|money`
filter formats money, and the `portal/` layout exists. See
`TEST_REPORT.md` for the latest results.

## Important operating notes

- The payment calculator is indicative only. Always confirm the
  developer's current payment plan, fees, maintenance and availability
  before quoting a client.
- Manual projects/units are part of the same broker inventory and
  recommendation search as the published Excel data, but are not deleted
  or replaced when Excel is republished.
- The PDF export uses English headings because Arabic does not shape
  correctly in fpdf2; use the Excel export for full Arabic text.
- This is a local internal workspace. Keep regular backups and restrict
  access to trusted team members.
