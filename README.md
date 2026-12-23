# SPIMAS

Smart Public Infrastructure Monitoring & Accountability System for Rwanda.

## Source document summary

The source design defines seven roles: citizen, company, NGO, district engineer, PAC, minister/cabinet, and system administrator. Citizens submit geotagged infrastructure reports; engineers validate and assign repairs; companies record progress and evidence; engineers verify repairs; PAC and ministry users review national data and audits. The original schema has nine tables (users, districts, categories, reports, companies, work orders, audit log, notifications, assets) and dashboards for its six primary roles. This implementation adds the requested NGO dashboard, sectors, budgets and expenditures, report status history, evidence, OTP, SLAs, and notification templates.

Design decisions: the user's district is the source of truth for engineer assignment (districts do not store a second engineer foreign key); companies are linked to users through a one-to-one profile; a cancelled work order can be replaced; only one active work order per report is allowed. The original completion flow ambiguously says both company completion and engineer verification resolve a report. Resolution is reserved for engineer verification.

## Architecture

```text
Citizen / Company / NGO / Government browser
                    │ HTTPS, Django templates
          Django modular application
   accounts · geography · reports · assets · workorders
   budgets · notifications · audit · dashboards · exports
                    │ Django ORM
         PostgreSQL (production) / SQLite (local)
       Redis + Celery (optional background processing)
```

## Setup (Ubuntu)

Python 3.14 was used during initial setup. PostgreSQL client/server tools were not present in the development environment. SQLite is the local default; production requires PostgreSQL.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py seed_geography
python manage.py sync_sectors
python manage.py seed_categories
python manage.py seed_tags
python manage.py runserver
```

Set a unique random `SECRET_KEY` and `DEBUG=False` for deployments. Configure `DATABASE_URL` as a PostgreSQL URL, set strict `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, and provide SMTP and Africa's Talking credentials through environment variables. Production uses `config.settings.prod`.

Deployment, all variables, backups and rollback: [DEPLOYMENT.md](DEPLOYMENT.md). `deploy/staging.sh start` runs a complete staging site on your computer.

## Citizen verification: demo and production modes

`AUTH_MODE` in `.env` decides how citizens receive their verification code. The codes themselves work the same way in both modes: random, stored hashed, single use, 5 wrong attempts, one resend per minute and 5 codes per hour. Only the newest code is valid.

| Setting | Demo | Production |
| --- | --- | --- |
| `AUTH_MODE` | `demo` | `production` (the default when unset) |
| `DEBUG` | `True` (required) | `False` |
| `SMS_BACKEND` | `console` (the default) | `africastalking`; `console` is refused |
| `AT_API_KEY`, `AT_USERNAME`, `AT_SENDER_ID` | not used | key and live username required; sender optional |
| `OTP_EXPIRY_MINUTES` | 1 to 60, default 10 | same |
| `DEV_SMS_INBOX` | `True` = administrators can read the messages at `/admin-panel/dev-sms/` (default `False`) | must be `False` |
| `STAFF_MFA_REQUIRED` | `False` = staff sign in with email and password only | must be `True` (the default) |

The app refuses to start, with a message naming the setting, if demo options are combined with `DEBUG=False` or the production SMS credentials are missing. Restart the server after changing `.env`. `config/wsgi.py` and `config/asgi.py` use the production settings by default.

**Where is the code?** In demo mode no SMS is sent. The message is printed in the terminal that runs `runserver`:

```text
DEVELOPMENT MODE SMS (not really sent)
To:      +250788123456
Message: Your SPIMAS phone verification code is 482901. It expires in 5 minutes.
```

It never appears on the website or in the API. For a classroom, set `DEV_SMS_INBOX=True` and sign in as an administrator: **Administration → SMS inbox** shows the messages of the last hour. The inbox lives in the server's memory, and answers 404 when `DEBUG` is false. Administrator and citizen can be signed in at the same time in one browser. Sign in as administrator first: a sign-in makes forms that are already open in other tabs expire.

**A real provider later:** Africa's Talking is ready; it needs only settings. For MTN, Airtel or another one, add one function in `accounts/sms.py` (the steps are at its top). Registration and sign-in do not change.

Demo walkthrough: open `/accounts/register/`, submit the form, type the code from the terminal, and you reach the citizen dashboard. Sign out, then sign in with the phone number and password. If a registration was left unfinished, register again with the same phone number and password: it resumes the same account.

Registration, resending a code, password recovery and company applications give the same answer whether or not an account exists. The owner of a number that already has an account reads that in the SMS (demo mode: in the server terminal), and no code appears on the page.

## Administrator area

Open `/admin-panel/` (in local development `/admin` also leads there). It covers the overview, reports, work orders, users and staff, companies, budgets, report categories, the audit log and a CSV export.

Create the first administrator with `python manage.py create_admin`. It asks for an email on an approved domain (`STAFF_EMAIL_DOMAINS`) and a temporary password. At the first sign-in the administrator sets up an authenticator app, then chooses a new password. In demo mode, `STAFF_MFA_REQUIRED=False` skips the authenticator step for all staff accounts.

Company accounts cannot sign in yet, so administrators update work orders on their behalf.

Django serves uploaded photos and checks each time that the person may see the report or work order. Do not let the web server serve `MEDIA_ROOT` directly: that would make every photo public.

A citizen who forgot the password gets a reset code by SMS (`/accounts/password/forgot/`). It has the same limits as the verification code. Using it ends all sessions and API tokens of that account.

## Sample data for a demonstration

```bash
python manage.py demo_data add      # 45 reports, 7 companies, 32 work orders, 16 budgets, 29 accounts
python manage.py demo_data remove --dry-run   # shows what would be deleted
python manage.py demo_data remove             # asks you to type "remove demo data"
```

All people, companies and reports are invented, and both commands only work in demo mode, on a database on this computer that was never used in production. Every sample account has the password `Spimas-Demo-2026`. Staff sign in with `demo.gasabo@gov.rw` (engineer), `demo.pac@parliament.gov.rw` or `demo.minister@mininfra.gov.rw`, and a citizen with `0780000101`. `remove` deletes only rows marked `is_demo`. Anything people entered during the demo stays, and a sample row that such a record needs is kept but switched off. Sample accounts cannot sign in outside demo mode, because their password is public.

## Backup and restore

Stop the site before restoring, and keep the backup files private (`chmod 600`): they contain personal data.

```bash
# SQLite (local)
sqlite3 db.sqlite3 ".backup 'backup.sqlite3'"
cp backup.sqlite3 db.sqlite3 && python manage.py migrate     # restore; migrate updates an older backup
tar czf media.tgz media                                      # photos are not in the database
```

PostgreSQL, the move from SQLite, and rollback: see [DEPLOYMENT.md](DEPLOYMENT.md).

Management commands use the development settings by default. On the server, first run `export DJANGO_SETTINGS_MODULE=config.settings.prod`.

## REST API

A versioned, documented REST API for mobile apps and other systems is at `/api/v1/` and `/api/v2/`. Open `/api/docs/` to read and try it. [API.md](API.md) explains the endpoints, tokens, permissions and design decisions.

## Google Maps

The report form uses the Google Maps JavaScript API. Set these in `.env` and restart the server:

1. In the [Google Cloud console](https://console.cloud.google.com/google/maps-apis), create a project with billing, enable **Maps JavaScript API** and create an API key.
2. Restrict the key to that API and to your site addresses, for example `http://localhost:3456/*`. The key is visible in the browser, so this restriction is what protects it.
3. Set `GOOGLE_MAPS_API_KEY`. For production, also create a map ID and set `GOOGLE_MAPS_MAP_ID`.

Without a key, local development shows Google's watermarked preview and a warning dialog. With `DEBUG=False` the map is not loaded at all. "Use my location" works in every case.

## Interface

The design follows Material 3. `static/core/tokens.css` holds the colours, generated from the SPIMAS green for light and dark mode, and `static/core/components.css` holds the components. The font (Google Sans Flex, OFL) and icons (Material Symbols, Apache-2.0) are stored in the project, so only the map needs internet.

## Deployment

See [DEPLOYMENT.md](DEPLOYMENT.md) for the server, backups, audit archive, certificates and monitoring. SPIMAS is a university project and is not ready for public use: real SMS and email delivery and an independent security test are still outstanding.
