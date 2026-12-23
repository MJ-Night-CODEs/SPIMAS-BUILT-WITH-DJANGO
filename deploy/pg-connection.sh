# For backup.sh and restore.sh: hand DATABASE_URL to the PostgreSQL tools as PG* variables.
# As an argument, every user of the server could read the password in the process list.
eval "$(python3 - <<'PY'
import os, shlex
from urllib.parse import parse_qsl, unquote, urlsplit
url = urlsplit(os.environ["DATABASE_URL"])
found = {"PGHOST": url.hostname, "PGPORT": url.port, "PGUSER": url.username, "PGPASSWORD": url.password, "PGDATABASE": url.path[1:]}
found |= {"PG" + key.upper(): value for key, value in parse_qsl(url.query) if key in ("sslmode", "sslrootcert")}
for key, value in found.items():
    if value:
        print(f"export {key}={shlex.quote(unquote(str(value)))}")
PY
)"
