# SPIMAS staff portal security review

## Scope and verification

Scope was limited to this Django project and the user's local site at `http://localhost:3456`. The local staff login returned HTTP 200 after the changes, displayed **Institutional email**, did not show a phone field, and returned no-store headers, CSP, frame denial, nosniff, same-origin referrer policy, and the configured staff session cookie.

The Django test suite passes **25 tests**. `manage.py check` passes. `manage.py check --deploy` passes with a temporary test secret, explicit hosts/origins, and a non-guessable admin path. `pip-audit --local` reports no known vulnerabilities after upgrading Django, Pillow, cryptography, and pip. Bandit on the project's Python source directories reports no medium or high findings. A literal `bandit -r .` also traverses `.venv`; its high/medium reports were from installed third-party source, so the source-only result is the relevant application result.

An OWASP ZAP baseline scan was **not run**: this environment has neither Docker, Java, nor `zap-baseline.py`. No scan was sent to a non-local host. Re-run ZAP after installing one of those runtimes, targeting only `http://localhost:3456`.

### Scanner findings and limits

The project-source Bandit run (`accounts core config audit budgets geography reports workorders`) found **0 medium/high** issues. The requested recursive `bandit -r .` also scanned `.venv` (about 671k lines) and reported medium/high patterns inside installed dependency source such as Bandit test fixtures, CFFI, Cryptography, and Pygments. Those findings are third-party implementation details, not SPIMAS call sites; the affected direct package versions were upgraded and `pip-audit` is clean. The two documented `# nosec B310` lines use fixed HTTPS URLs for the sector dataset and SMS provider; neither accepts a client-controlled URL.

ZAP's missing runtime could not be installed with `apt` because this account has no sudo terminal authentication. This leaves the dynamic baseline scan outstanding; no ZAP findings are claimed.

## Threats considered and controls

| Threat | Control | Main implementation |
|---|---|---|
| Staff/citizen credential crossover | Separate citizen-phone and staff-email backends and forms; wrong-role, unavailable, unknown, and wrong-password failures use the same staff message | `core/forms.py`, `accounts/backends.py` |
| Email case/whitespace variations and unauthorized domains | Normalize before lookup; configurable exact domain allowlist | `accounts/staff_security.py`, `accounts/backends.py`, `config/settings/base.py` |
| Account enumeration and timing | Generic errors, do not echo submitted identifier, and run a dummy password-hash check for missing accounts | `accounts/backends.py`, `templates/core/staff_login.html` |
| Credential stuffing and spraying | Five failures per email-hash/IP in 30 minutes, 10 requests per IP/minute (429), progressive delay, arithmetic challenge after three session failures. Lockout and challenge are checked before the password, apply equally to unknown emails, and say how long to wait | `accounts/models.py`, `core/views.py`, `core/security_middleware.py`, `core/forms.py` |
| Spoofed client IP headers | Ignore forwarding headers unless the immediate peer is in `TRUSTED_PROXY_CIDRS`; parse forwarded chains from the trusted side | `accounts/staff_security.py`, `core/security_middleware.py` |
| MFA bypass and TOTP replay | All staff roles enter a pending state; middleware redirects protected requests to MFA; TOTP accepts ±1 step and records the last accepted step; five failed MFA attempts per user/IP in 15 minutes. `STAFF_MFA_REQUIRED=False` switches codes off in local demo mode only: the app refuses to start with it in production mode, and sessions opened without a code end when codes are switched back on | `core/views.py`, `core/security_middleware.py`, `accounts/models.py` |
| Recovery-code theft/reuse | Ten generated recovery codes are password-hashed, one-use, audited, and trigger an email alert | `accounts/models.py`, `core/views.py` |
| Session fixation/theft | Session key rotates after password login and MFA; separate citizen/staff cookies; 15-minute idle and 8-hour absolute staff limits; user-agent binding; two-session cap; sign-out-everywhere | `core/security_middleware.py`, `core/views.py`, `accounts/models.py` |
| Password reuse and forced changes | Argon2 is the first password hasher; 12-character minimum and Django similarity/common/numeric validators; last five password hashes checked; first-login and reset changes are forced | `config/settings/base.py`, `core/forms.py`, `core/views.py`, `accounts/models.py` |
| Reset-token abuse | Only a superuser can issue a random one-time code; it is stored hashed, expires in 15 minutes, submitted in the POST body, marked used under a row lock, and invalidates sessions | `core/views.py`, `accounts/models.py` |
| CSRF and open redirects | CSRF middleware/forms remain enabled; logout is POST-only; staff redirect targets must be same-host and on staff paths | `config/settings/base.py`, `core/views.py`, `config/urls.py` |
| Browser-side data exposure | Local scripts only; strict CSP with self-hosted assets, no inline script allowance; no-store on staff auth/password pages | `core/security_middleware.py`, `templates/core/base.html` |
| Admin URL discovery and access | `/admin/` is not mounted; production requires a 24+ character `STAFF_ADMIN_URL`; Django admin requests require a superuser and pass the same MFA gate; optional IP allowlist | `config/urls.py`, `config/settings/prod.py`, `core/security_middleware.py` |
| Audit gaps and suspicious activity | Append-only application audit records for staff success/failure, lockout, MFA, recovery, reset, and session events; admin dashboard shows 24-hour counts and source IPs | `audit/models.py`, `accounts/staff_security.py`, `core/views.py`, `templates/core/dashboard.html` |

Passwords, one-time codes, session tokens, and reset tokens are not written to the audit log. Staff login identifiers are represented by a SHA-256 fingerprint in the rate-limit table.

## Local development and production-only settings

Local development remains plain HTTP on `localhost:3456`; `config/settings/dev.py` uses `DEBUG=True` unless `DEBUG=False` is set, and secure-cookie/SSL redirect/HSTS settings are not enabled there. Staff and citizen sessions use different cookies (`spimas_staff_session` and `spimas_citizen_session`). A short-lived `spimas_portal` marker selects the active portal for shared dashboard URLs. With `AUTH_MODE=demo` and `DEBUG=True`, citizen verification codes are printed in the local terminal and shown on the verification page. The app refuses to start with `AUTH_MODE=demo` when `DEBUG=False`, and `AUTH_MODE=production` (the default) requires real SMS credentials.

`config/settings/prod.py` enables HTTPS redirect, one-year HSTS with subdomains and preload, secure session and CSRF cookies, and strict SameSite cookies. `SECURE_PROXY_SSL_HEADER` is only safe when Gunicorn is reachable only through the configured reverse proxy. Set `TRUSTED_PROXY_CIDRS` to the proxy's actual address/CIDR. Set `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `STAFF_EMAIL_DOMAINS`, `STAFF_ADMIN_URL`, and `ADMIN_ALERT_EMAILS` explicitly for production. The admin path must be at least 24 characters in production. Optional `STAFF_ADMIN_IP_ALLOWLIST` is off by default.

The MFA encryption key is derived from `SECRET_KEY`; keep it stable and secret. Rotating it requires a controlled migration/re-enrollment plan for staff TOTP secrets. Production should use PostgreSQL, SMTP/SendGrid, a process manager, and a private app socket. The console email backend is intended for local development.

## Nginx and fail2ban

`deploy/nginx-staff.conf` provides the staff-login `limit_req` rule (10/minute plus a small burst), 429 status, and the proxy headers expected by Django. Put the `limit_req_zone` and `log_format` directives in `http {}`; put the location and access log in the TLS `server {}`. For same-host Nginx, set `TRUSTED_PROXY_CIDRS=127.0.0.1/32` (and the needed IPv6 loopback CIDR if applicable). Keep Gunicorn bound to loopback/private socket. If another load balancer precedes Nginx, configure Nginx `real_ip` only for that load balancer's known CIDRs. Never copy arbitrary inbound `X-Forwarded-For` directly into the trusted header.

`deploy/fail2ban-filter-spimas.conf` and `deploy/fail2ban-jail-spimas.conf` contain separate filter/jail examples for events written by the `spimas.security` logger. Route the Gunicorn/systemd output to `/var/log/spimas/security.log`, create that file with restrictive ownership/mode, then install the filter and jail under `/etc/fail2ban/`. Nginx's 429 access log can also be used for a separate rate-limit jail. The database audit log remains the source of application events; retain and back it up independently.

## Remaining operational risks

- Install and run ZAP baseline against the local app before release; the scanner runtime is absent here.
- Set production TLS certificates, firewall policy, database/network isolation, secure backups, log rotation, and alert delivery.
- Configure and verify the real institutional and district email-domain allowlist; the sample values are not a Rwanda government directory.
- There is no bundled offline breached-password corpus. Current password checks use Django's similarity, common-password, numeric-only, and minimum-length validators.
- Configure production SMTP and admin alert recipients; delivery is deliberately fail-silent so mail outages do not expose sign-in outcomes.
- Citizen verification codes appear on screen and in the terminal in demo mode only. Configure a real SMS provider (`AUTH_MODE=production`, `SMS_BACKEND=africastalking`) for production; staff TOTP remains fully implemented and does not rely on SMS.
- Set a strong, unique `SECRET_KEY` and protect it with a secret manager. Plan TOTP secret re-enrollment before rotating it.
- Schedule retention/cleanup for old login/MFA attempt rows and audit-log backups; do not delete audit records to clear a lockout.
- A lockout expires after the configured 30-minute window. Staff reset codes expire after 15 minutes. Ensure administrators are available to handle legitimate lockouts and MFA resets.
- Nginx/fail2ban are examples only; validate paths, service names, proxy addresses, and log permissions on the actual host before enabling bans.
