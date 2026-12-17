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
python manage.py runserver
```

Set a unique random `SECRET_KEY` and `DEBUG=False` for deployments. Configure `DATABASE_URL` as a PostgreSQL URL, set strict `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, and provide SMTP and Africa's Talking credentials through environment variables. Production uses `config.settings.prod`.

## Citizen verification: demo and production modes

`AUTH_MODE` in `.env` decides how citizens receive their verification code. The codes themselves work the same way in both modes: random, stored hashed, single use, 5 wrong attempts, one resend per minute and 5 codes per hour. Only the newest code is valid.

| Setting | Demo | Production |
| --- | --- | --- |
| `AUTH_MODE` | `demo` | `production` (the default when unset) |
| `DEBUG` | `True` (required) | `False` |
| `SMS_BACKEND` | leave empty | `africastalking` |
| `AT_API_KEY`, `AT_USERNAME`, `AT_SENDER_ID` | not used | key and live username required; sender optional |
| `OTP_EXPIRY_MINUTES` | 1 to 60, default 10 | same |
| `OTP_DEMO_DISPLAY` | `True` = code on the page, `False` = terminal only | ignored |
| `DEV_FIXED_OTP` | optional, for example `123456` | must be empty |
| `STAFF_MFA_REQUIRED` | `False` = staff sign in with email and password only | must be `True` (the default) |

The app refuses to start, with a message naming the setting, if demo options are combined with `DEBUG=False` or the production SMS credentials are missing. Restart the server after changing `.env`. `config/wsgi.py` and `config/asgi.py` use the production settings by default.

Demo walkthrough: open `/accounts/register/`, submit the form, type the code from the yellow DEVELOPMENT MODE box, and you reach the citizen dashboard. Sign out, then sign in with the phone number and password. If a registration was left unfinished, register again with the same phone number and password: it resumes the same account.

## Administrator area

Open `/admin-panel/` (in local development `/admin` also leads there). It covers the overview, reports, work orders, users and staff, companies, budgets, report categories, the audit log and a CSV export.

Create the first administrator with `python manage.py create_admin`. It asks for an email on an approved domain (`STAFF_EMAIL_DOMAINS`) and a temporary password. At the first sign-in the administrator sets up an authenticator app, then chooses a new password. In demo mode, `STAFF_MFA_REQUIRED=False` skips the authenticator step for all staff accounts.

Company accounts cannot sign in yet, so administrators update work orders on their behalf.

Uploaded photos are served by Django in development only. In production, configure the web server to serve `MEDIA_ROOT` at `/media/`.

## Sample data for a demonstration

```bash
python manage.py demo_data add      # 45 reports, 7 companies, 32 work orders, 16 budgets, 29 accounts
python manage.py demo_data remove   # takes out exactly what was added
```

All people, companies and reports are invented, and `add` only works in demo mode. Every sample account has the password `Spimas-Demo-2026`. Staff sign in with `demo.gasabo@gov.rw` (engineer), `demo.pac@parliament.gov.rw` or `demo.minister@mininfra.gov.rw`, and a citizen with `0780000101`. `remove` also deletes anything those accounts submitted during the demo. Always run it before real use, because the password is public.

## Google Maps

The report form uses the Google Maps JavaScript API. Set these in `.env` and restart the server:

1. In the [Google Cloud console](https://console.cloud.google.com/google/maps-apis), create a project with billing, enable **Maps JavaScript API** and create an API key.
2. Restrict the key to that API and to your site addresses, for example `http://localhost:3456/*`. The key is visible in the browser, so this restriction is what protects it.
3. Set `GOOGLE_MAPS_API_KEY`. For production, also create a map ID and set `GOOGLE_MAPS_MAP_ID`.

Without a key, local development shows Google's watermarked preview and a warning dialog. With `DEBUG=False` the map is not loaded at all. "Use my location" works in every case.

## Interface

The design follows Material 3. `static/core/tokens.css` holds the colours, generated from the SPIMAS green for light and dark mode, and `static/core/components.css` holds the components. The font (Google Sans Flex, OFL) and icons (Material Symbols, Apache-2.0) are stored in the project, so only the map needs internet.

## Current implementation status

Phase 1 scaffold is in place: split settings, custom account model, Argon2 password hashing, province/district/sector models, 30-district seed command, public landing page, initial migrations, and `.venv`. Remaining phases must add role-specific registration/MFA, operational models and services, access-controlled dashboards, exports/background jobs, deployment configuration, and the requested comprehensive tests.

## Security decisions

- The ORM is the persistence interface. Passwords use Argon2.
- Production settings fail closed when hosts or a secure secret are absent and enable HTTPS, HSTS, secure cookies, and proxy HTTPS handling.
- The custom admin account is not exposed through public registration (registration is not implemented yet).
- SQLite is for local development only; production must configure PostgreSQL.

## Deployment and future work

Before production use, add and review the remaining application phases, install a supported PostgreSQL service, configure HTTPS termination and firewall rules, use non-root Gunicorn containers, establish encrypted database backups and log rotation, and run security/deployment checks. Docker, Nginx, operational monitoring, and role-specific demo fixtures are future work.
