#!/usr/bin/env bash
# A complete staging site on this computer only: PostgreSQL, Redis, gunicorn and nginx with HTTPS.
# It needs no root, uses the production settings, and never opens db.sqlite3 or the media folder.
#   deploy/staging.sh start | stop | status | manage ARGS... | backup | test ARGS...
# Site: https://localhost:8443. "test" runs the test suite on PostgreSQL and Redis, in its own databases.
# Everything lives in .staging/. SMS and emails are not sent: see .staging/outbox.jsonl
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
S="$PWD/.staging"; R="$S/root"; PY="$PWD/.venv/bin/python"
PG=55432 REDIS=56379 APP=18000 HTTPS=8443 HTTP=18080 SMS=18081 MAIL=18025
export PATH="$R/usr/lib/postgresql/18/bin:$R/usr/bin:$R/usr/sbin:/usr/lib/postgresql/18/bin:/usr/sbin:$PATH"

get_programs() {  # Use the installed ones, or unpack Ubuntu's packages into .staging/root
    for tool in postgres redis-server nginx age; do command -v $tool >/dev/null || missing=1; done
    [ -n "${missing:-}" ] || return 0
    mkdir -p "$S/debs" "$R"
    (cd "$S/debs" && apt-get download postgresql-18 postgresql-client-18 redis-server redis-tools nginx nginx-common libpq5 age)
    for file in "$S"/debs/*.deb; do dpkg -x "$file" "$R"; done
}

setup() {
    mkdir -p "$S/acme" "$S/media" "$S/static" "$S/log" "$S/nginx"
    get_programs
    if [ ! -f "$S/env" ]; then
        random() { "$PY" -c "import secrets; print(secrets.token_urlsafe($1))"; }
        admin=$(random 24) db=$(random 24) test=$(random 24) redis=$(random 24)
        cat > "$S/env" <<ENV
DJANGO_SETTINGS_MODULE=config.settings.prod
SECRET_KEY=$(random 60)
DEBUG=False
ALLOWED_HOSTS=localhost
CSRF_TRUSTED_ORIGINS=https://localhost:$HTTPS
DATABASE_URL=postgres://spimas:$db@127.0.0.1:$PG/spimas_staging
CACHE_URL=redis://:$redis@127.0.0.1:$REDIS/0
MEDIA_ROOT=$S/media
STATIC_ROOT=$S/static
TRUSTED_PROXY_CIDRS=127.0.0.1/32
SECURE_HSTS_SECONDS=60
STAFF_ADMIN_URL=staff-control-$(random 24)
STAFF_EMAIL_DOMAINS=staging.example
ADMIN_ALERT_EMAILS=alerts@staging.example
AUTH_MODE=production
STAFF_MFA_REQUIRED=True
DEV_SMS_INBOX=False
SMS_BACKEND=africastalking
AT_API_URL=http://127.0.0.1:$SMS/
AT_API_KEY=staging
AT_USERNAME=staging
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=127.0.0.1
EMAIL_PORT=$MAIL
EMAIL_USE_TLS=False
GOOGLE_MAPS_API_KEY=
ENV
        # Not for the application: the database administrator, and a role that may only create test databases.
        cat > "$S/env.admin" <<ENV
ADMIN_DATABASE_URL=postgres://postgres:$admin@127.0.0.1:$PG/postgres
TEST_DATABASE_URL=postgres://spimas_test:$test@127.0.0.1:$PG/spimas_suite
TEST_CACHE_URL=redis://:$redis@127.0.0.1:$REDIS/15
APP_PASSWORD=$db
TEST_PASSWORD=$test
ENV
        printf 'bind 127.0.0.1\nport %s\nrequirepass %s\nsave ""\nmaxmemory 64mb\nmaxmemory-policy volatile-ttl\n' $REDIS "$redis" > "$S/redis.conf"
        echo "$admin" > "$S/pgpass.tmp"
        initdb -D "$S/pg" -U postgres --pwfile="$S/pgpass.tmp" --auth=scram-sha-256 --encoding=UTF8 --locale=C.UTF-8 >/dev/null
        rm "$S/pgpass.tmp"
        openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=localhost -addext subjectAltName=DNS:localhost \
            -keyout "$S/key.pem" -out "$S/cert.pem" 2>/dev/null
    fi
    if ! grep -q AUDIT_ARCHIVE_URL "$S/env"; then
        # Another role and database. In production: another server with another administrator.
        archive=$("$PY" -c "import secrets; print(secrets.token_urlsafe(24))")
        echo "AUDIT_ARCHIVE_URL=postgres://spimas_audit_writer:$archive@127.0.0.1:$PG/spimas_audit" >> "$S/env"
        echo "ARCHIVE_PASSWORD=$archive" >> "$S/env.admin"
        mkdir -p "$S/keys"; age-keygen -o "$S/keys/backup-identity" 2>/dev/null; age-keygen -y "$S/keys/backup-identity" > "$S/backup-recipients"
    fi
    # The real nginx file, with other names, ports and paths.
    sed -e "s/spimas\.example/localhost/; s/listen 80;/listen 127.0.0.1:$HTTP;/; s/listen 443 ssl/listen 127.0.0.1:$HTTPS ssl/" \
        -e 's|https://$host|&:'$HTTPS'|' -e "s#127.0.0.1:8000#127.0.0.1:$APP#; s#/srv/spimas/static/#$S/static/#; s#/var/www/certbot#$S/acme#" \
        -e "s#ssl_certificate .*#ssl_certificate $S/cert.pem;#; s#ssl_certificate_key .*#ssl_certificate_key $S/key.pem;#" \
        deploy/nginx-spimas.conf > "$S/nginx/site.conf"
    types=/etc/nginx/mime.types; [ -f $types ] || types="$R/etc/nginx/mime.types"
    temp=""; for kind in client_body proxy fastcgi uwsgi scgi; do temp+="${kind}_temp_path $S/nginx/$kind; "; done
    cat > "$S/nginx/nginx.conf" <<NGINX
pid $S/nginx/pid; error_log $S/log/nginx-error.log; worker_processes 2;
events {}
http { include $types; default_type application/octet-stream; access_log $S/log/nginx-access.log; $temp include $S/nginx/site.conf; }
NGINX
}

value() { sed -n "s/^$1=//p" "$S/env.admin"; }
load() { set -a; . "$S/env"; set +a; }
background() { nohup "${@:2}" >> "$S/log/$1.log" 2>&1 < /dev/null & echo $! > "$S/$1.pid"; }

start() {
    setup; load
    pg_ctl -D "$S/pg" status >/dev/null || pg_ctl -D "$S/pg" -w -l "$S/log/postgres.log" -o "-p $PG -c listen_addresses=127.0.0.1 -c unix_socket_directories=" start >/dev/null
    admin_url=$(value ADMIN_DATABASE_URL)
    if [ -z "$(psql "$admin_url" -XAtc "select 1 from pg_database where datname='spimas_staging'")" ]; then
        psql "$admin_url" -Xqv ON_ERROR_STOP=1 <<SQL
create role spimas login password '$(value APP_PASSWORD)';
create role spimas_test login createdb password '$(value TEST_PASSWORD)';
create database spimas_staging owner spimas;
revoke connect on database spimas_staging from public;
SQL
    fi
    if [ -z "$(psql "$admin_url" -XAtc "select 1 from pg_database where datname='spimas_audit'")" ]; then
        psql "$admin_url" -Xqc "create database spimas_audit"
        psql "${admin_url%/*}/spimas_audit" -Xqv ON_ERROR_STOP=1 -v password="'$(value ARCHIVE_PASSWORD)'" -f deploy/audit-archive.sql >/dev/null
    fi
    running redis || background redis redis-server "$S/redis.conf"
    running services || background services "$PY" deploy/staging_services.py "$S" $SMS $MAIL
    sleep 1
    "$PY" manage.py migrate --no-input -v 0
    psql "$DATABASE_URL" -Xqc "revoke update, delete, truncate on audit_auditlog from spimas"  # see DEPLOYMENT.md
    for command in seed_geography sync_sectors seed_categories seed_tags; do "$PY" manage.py $command >/dev/null; done
    "$PY" manage.py collectstatic --no-input -v 0
    running gunicorn || GUNICORN_BIND=127.0.0.1:$APP background gunicorn "$PY" -m gunicorn -c deploy/gunicorn.conf.py config.wsgi:application
    if running nginx; then nginx -c "$S/nginx/nginx.conf" -e "$S/log/nginx-error.log" -s reload; else background nginx nginx -c "$S/nginx/nginx.conf" -e "$S/log/nginx-error.log" -g "daemon off;"; fi
    for _ in $(seq 40); do curl -skf -o /dev/null https://localhost:$HTTPS/ && { echo "Ready: https://localhost:$HTTPS"; return; }; sleep .5; done
    echo "The site does not answer. See $S/log" >&2; exit 1
}

running() { [ -f "$S/$1.pid" ] && kill -0 "$(cat "$S/$1.pid")" 2>/dev/null; }
stop() {
    for name in nginx gunicorn services redis; do running $name && kill "$(cat "$S/$name.pid")"; rm -f "$S/$name.pid"; done
    if pg_ctl -D "$S/pg" status >/dev/null 2>&1; then pg_ctl -D "$S/pg" -m fast stop >/dev/null; fi
}

case "${1:-}" in
    start) start ;;
    stop) stop; echo "Stopped. The data stays in .staging/" ;;
    status) for name in redis services gunicorn nginx; do running $name && echo "$name: running" || echo "$name: stopped"; done; pg_ctl -D "$S/pg" status | head -1 ;;
    manage) load; shift; "$PY" manage.py "$@" ;;
    backup) load; BACKUP_RECIPIENTS="$S/backup-recipients" deploy/backup.sh "$S/backups" ;;
    test) shift; DATABASE_URL=$(value TEST_DATABASE_URL) TEST_CACHE_URL=$(value TEST_CACHE_URL) "$PY" manage.py test "$@" ;;
    *) sed -n 2,7p "$0"; exit 2 ;;
esac
