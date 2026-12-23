# Deploying SPIMAS

Tested with Ubuntu 26.04 packages: PostgreSQL 18.7, Redis 8.0.5, nginx 1.28.3, and Python 3.14.

## Try it first: staging on your own computer

```bash
deploy/staging.sh start      # https://localhost:8443 (accept the test certificate)
deploy/staging.sh manage create_admin    # use an address @staging.example
deploy/staging.sh test       # the test suite on PostgreSQL and Redis
deploy/staging.sh backup     # an encrypted backup in .staging/backups
deploy/staging.sh stop
```

It needs no root, runs the production settings and the real nginx file, and never opens `db.sqlite3` or `media/`. Everything is in `.staging/` (not in git). SMS and emails are not sent: read them in `.staging/outbox.jsonl`. It has its own random keys and never uses your real SMS or mail account. Files named `sms-down`, `mail-down` or `sms-slow` (with seconds inside) in `.staging/` make the stand-ins fail or wait.

## Environment variables

Put them in `/etc/spimas/env`, readable by root only (`chmod 600`). `.env.example` explains the others. The site refuses to start when a value marked * is missing or unsafe.

| Variable | Production value |
| --- | --- |
| `DJANGO_SETTINGS_MODULE` | `config.settings.prod` |
| `SECRET_KEY` * | 50 or more random characters: `python -c "import secrets; print(secrets.token_urlsafe(60))"`. Keep a copy: staff authenticators cannot be read without it. |
| `ALLOWED_HOSTS` * | your exact host name |
| `DATABASE_URL` * | `postgres://spimas:PASSWORD@127.0.0.1:5432/spimas`. On another server add `?sslmode=verify-full`. |
| `CACHE_URL` * | `redis://:PASSWORD@127.0.0.1:6379/0`, for the rate limits |
| `TRUSTED_PROXY_CIDRS` | `127.0.0.1/32` with nginx on the same server |
| `MEDIA_ROOT`, `STATIC_ROOT` | `/srv/spimas/media`, `/srv/spimas/static` |
| `STAFF_ADMIN_URL` *, `STAFF_EMAIL_DOMAINS` * | a secret path of 24 or more characters; your staff email domains |
| `AUTH_MODE` *, `SMS_BACKEND` *, `AT_API_KEY` *, `AT_USERNAME` * | `production`, `africastalking`, and your live account |
| `EMAIL_BACKEND` *, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | the SMTP backend and your mail account. TLS is on by default. |
| `ADMIN_ALERT_EMAILS` | who receives security alerts |
| `AUDIT_ARCHIVE_URL` | the audit archive on another server, see below |
| `SECURE_HSTS_SECONDS` | start with `3600`; remove it (one year) when HTTPS works on every subdomain |

## First deployment

1. `apt install postgresql redis-server nginx python3-venv certbot fail2ban age`. In `/etc/redis/redis.conf` set `requirepass`; keep `bind 127.0.0.1`.
2. Create the user `spimas`, and put the code in `/srv/spimas/app` and the environment in `/srv/spimas/venv`. Install with `python -m pip install -r requirements.txt`.
3. Create the database. The application is not a database administrator:
   ```bash
   sudo -u postgres createuser --pwprompt spimas
   sudo -u postgres createdb --owner=spimas spimas
   ```
4. Load the variables (`set -a; . /etc/spimas/env; set +a`), then:
   ```bash
   python manage.py migrate
   psql "$DATABASE_URL" -c "revoke update, delete, truncate on audit_auditlog from spimas"
   for c in seed_geography sync_sectors seed_categories seed_tags; do python manage.py $c; done
   python manage.py create_admin
   python manage.py collectstatic --no-input
   python manage.py check --deploy
   ```
   The `revoke` stops the site, or somebody who breaks into it, from changing audit entries by mistake or with a simple query. The table owner could still give the right back, so also use the audit archive below.
5. Start the services (next section) and get the certificate (the section after it).
6. Send yourself a real SMS and a real email: `python manage.py test_delivery --sms 07... --email you@...`. The command shows whether the provider accepted them; check that they arrive.
7. Check: sign in as staff, and open a photo address in a private window (it must answer 401).

### Services

```bash
cp deploy/systemd/* /etc/systemd/system/ && systemctl daemon-reload
systemctl enable --now spimas spimas-audit-ship.timer spimas-audit-verify.timer spimas-backup.timer
cp deploy/fail2ban/filter-spimas.conf /etc/fail2ban/filter.d/spimas.conf
cp deploy/fail2ban/jail-spimas.conf /etc/fail2ban/jail.d/spimas.conf && systemctl restart fail2ban
```

`spimas.service` starts at boot, starts again within seconds after a crash, and gives up after 10 failures in 5 minutes (`systemctl status spimas`). When it stops, it first finishes the requests, SMS and emails under way. See the jobs with `systemctl list-timers` and failures with `systemctl --failed`. A failed backup sends no email, so let your server monitoring watch `systemctl --failed`.

fail2ban blocks an address for one hour after 20 failed staff sign-ins or refused API confirmations in 10 minutes. Undo it with `fail2ban-client unban ADDRESS`. Citizens are never banned by address, because mobile networks put many people behind one address; their limits are in Django and nginx.

### Certificate

nginx cannot start before the certificate exists, so the first one uses certbot's own web server. After that nginx serves the renewals.

```bash
systemctl stop nginx
certbot certonly --standalone -d YOUR-HOST
mkdir -p /var/www/certbot && cp deploy/nginx-spimas.conf /etc/nginx/conf.d/spimas.conf   # change names and paths
rm -f /etc/nginx/sites-enabled/default && nginx -t && systemctl start nginx
certbot reconfigure --cert-name YOUR-HOST --webroot -w /var/www/certbot --deploy-hook "systemctl reload nginx"
certbot renew --dry-run
```

Ubuntu's certbot package renews automatically (`systemctl list-timers certbot.timer`). If a renewal fails, the old certificate stays in use until it ends, so watch its end date.

**Photos:** `/srv/spimas/media` belongs to `spimas` with mode 750, so nginx cannot even read it. Never add an nginx location for `/media/`, and never put photos in a public storage bucket. Django checks every photo request.

After a change of a `limit_req_zone` key, restart nginx. A reload keeps the old rules and only writes that to its error log.

### Moving the data from SQLite

```bash
python manage.py dumpdata -e contenttypes -e auth.permission -e sessions -e admin.logentry -o data.json   # with the SQLite DATABASE_URL
python manage.py loaddata data.json && python manage.py migrate   # with the PostgreSQL DATABASE_URL, after step 4's migrate, before create_admin
```

The second `migrate` writes the mark that blocks demo commands again, because `loaddata` replaces it. Do the `revoke` after this. Delete `data.json` afterwards: it holds personal data.

## Audit archive

A copy of the audit log on **another PostgreSQL server with another administrator**. The site can add and read entries there, but not change or remove them. Without that separation the archive does not protect against your own administrators.

1. On the other server, its administrator runs `deploy/audit-archive.sql` (the file explains how) and gives you the address with `sslmode=verify-full`.
2. Set `AUDIT_ARCHIVE_URL`. `spimas-audit-ship.timer` copies new entries every minute.
3. `spimas-audit-verify.timer` compares both every day. When entries are missing or altered, it emails the administrators and the job fails.

Every archived entry contains the hash of the one before it. `audit_verify` prints the newest hash as `Head: ...`. **Note it outside both servers, for example every week in the auditor's own file**, and later run `python manage.py audit_verify --head <noted head>`: this proves that nobody cut or rewrote the archive itself. To be independent of the site's server, the auditor runs this command from their own computer, with read-only accounts.

Check the rights once: with the site's `AUDIT_ARCHIVE_URL`, `delete from spimas_audit_archive` must answer "permission denied".

Limits: an entry removed within the first minute, before it is copied, is not noticed. Somebody who controls the site's server can add false entries, but not remove old ones. Opening the audit page is itself recorded (`audit_log_viewed`); direct database access is not, so also log connections in PostgreSQL (`log_connections = on`).

To change the archive password, its administrator runs `alter role spimas_audit_writer password '...'`, then change `/etc/spimas/env` and restart.

## Backup and restore

The database and the photos are encrypted with [age](https://age-encryption.org) while they are written. The server only has the public key, so somebody who breaks in cannot open old backups.

**Keys.** On an operator's computer, not on the server:

```bash
age-keygen -o spimas-backup-key.txt      # the secret key: keep two copies offline, in two places
age-keygen -y spimas-backup-key.txt      # the public key: put it in /etc/spimas/backup-recipients
```

Use two operators with a key each, one line per public key, so that losing one key does not lose the backups. **Without any secret key a backup can never be opened.** `backup.sh` refuses a recipients file with a secret key in it.

**Access.** Backups have their own system user and a database role that can only read:

```bash
adduser --system --ingroup spimas --no-create-home spimas-backup
install -d -m 700 -o spimas-backup -g spimas /var/backups/spimas
sudo -u postgres psql -c "create role spimas_backup login password '...'" -c "grant pg_read_all_data to spimas_backup"
# /etc/spimas/backup.env (mode 600, root): DATABASE_URL with this role, MEDIA_ROOT, BACKUP_RECIPIENTS
```

`spimas-backup.timer` runs every night. Copy the folder to another server that keeps old files even if this one asks to delete them, and remove backups after your retention period. Also keep `/etc/spimas/env` safe, in a password manager: staff authenticators cannot be read without its `SECRET_KEY`.

**Check and restore**, on a computer that has the secret key:

```bash
BACKUP_IDENTITY=spimas-backup-key.txt deploy/restore.sh --check /path/to/spimas-...
DATABASE_URL=<new empty database> MEDIA_ROOT=<new empty folder> BACKUP_IDENTITY=... deploy/restore.sh /path/to/spimas-...
```

`restore.sh` refuses a damaged, shortened or wrongly encrypted backup, and a database or folder that is not empty, so it cannot overwrite data. To switch, change `DATABASE_URL` and `MEDIA_ROOT` in `/etc/spimas/env` and restart. If you restore on the server, delete the key there afterwards. Practise a restore every few months.

**Change keys** once a year and when an operator leaves: make a new key, add its public key to the recipients file, make and check a backup, then remove the old public key. Keep the old secret key until the last backup made with it is gone. If a secret key was stolen, also delete or re-encrypt the old backups.

## Security alerts

Besides the lockout messages, `ADMIN_ALERT_EMAILS` gets one email per hour and source for: several citizen accounts locked from one address, many password resets or several completed ones, many registrations of existing numbers, many wrong staff codes, staff API changes without confirmation, and an address that is refused all the time. The limits are in `accounts/monitoring.py`. The audit log keeps them as `security_alert`.

## Updating and rolling back

1. Run `systemctl start spimas-backup`. Note the running version (`git rev-parse HEAD`).
2. Get the new code, `pip install -r requirements.txt`, `migrate`, `collectstatic`, `systemctl restart spimas`.
3. **If it fails without a migration:** go back to the old version, install its requirements and restart.
4. **If a migration ran:** first undo it with the new code (`python manage.py migrate APP PREVIOUS_NUMBER`), then go back. If it cannot be undone or damaged data, restore the backup of step 1 into a new database. That loses what people entered since then.
