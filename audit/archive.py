"""Copy audit entries to a second database that the site can add to but not change, and compare the two.

The archive (AUDIT_ARCHIVE_URL, deploy/audit-archive.sql) belongs to other people and should be on another server.
Each archived entry contains the hash of the one before, so a change inside the archive shows too.
"""
import hashlib
import json
from datetime import timedelta
from datetime import timezone as tz

from django.db import connections, transaction
from django.utils import timezone

from .models import AuditLog

ALIAS = "audit_archive"
START = "0" * 64
OVERLAP = 5000  # Entries can be saved in a slightly different order than their numbers.
GRACE = timedelta(minutes=10)


def as_text(entry) -> str:
    return json.dumps({
        "id": entry.pk, "actor": entry.actor_id, "action": entry.action, "entity_type": entry.entity_type, "entity_id": entry.entity_id,
        "old": entry.old_value, "new": entry.new_value, "ip": entry.ip_address, "agent": entry.user_agent,
        "at": entry.created_at.astimezone(tz.utc).isoformat(),
    }, sort_keys=True, ensure_ascii=False)


def chain(previous: str, record: str) -> str:
    return hashlib.sha256(f"{previous}\n{record}".encode()).hexdigest()


def ship() -> int:
    """Add the entries that are not archived yet. Returns how many."""
    with transaction.atomic(using=ALIAS), connections[ALIAS].cursor() as cursor:
        if connections[ALIAS].vendor == "postgresql":
            cursor.execute("select pg_advisory_xact_lock(7310041)")  # one at a time, or the chain would fork
        cursor.execute("select coalesce(max(source_id), 0) from spimas_audit_archive")
        since = cursor.fetchone()[0] - OVERLAP
        cursor.execute("select source_id from spimas_audit_archive where source_id > %s", [since])
        known = {row[0] for row in cursor.fetchall()}
        cursor.execute("select position, hash from spimas_audit_archive order by position desc limit 1")
        position, last = cursor.fetchone() or (0, START)
        added = 0
        for entry in AuditLog.objects.filter(pk__gt=since).order_by("pk").iterator():
            if entry.pk in known:
                continue
            record = as_text(entry)
            position, last, added = position + 1, chain(last, record), added + 1
            cursor.execute("insert into spimas_audit_archive (position, source_id, record, hash) values (%s, %s, %s, %s)", [position, entry.pk, record, last])
    return added


def verify(expected_head: str = "") -> tuple[list[str], str]:
    """Return (problems, head). Note the head somewhere else: passing it next time proves the archive was only added to."""
    problems, archived, last, position, seen = [], {}, START, 0, set()
    with connections[ALIAS].cursor() as cursor:
        cursor.execute("select position, source_id, record, hash from spimas_audit_archive order by position")
        for number, source_id, record, saved in cursor:
            position += 1
            if number != position:
                problems.append(f"archive: position {position} is missing")
                position = number
            elif saved != chain(last, record):
                problems.append(f"archive: position {number} (entry {source_id}) was altered")
            last = saved
            archived[source_id] = hashlib.sha256(record.encode()).digest()
            seen.add(f"{number}:{saved}")
    if expected_head and expected_head not in seen:
        problems.append(f"archive: the noted head {expected_head[:20]}... is gone, so the archive was cut or rewritten")
    for entry in AuditLog.objects.order_by("pk").iterator():
        copy = archived.pop(entry.pk, None)
        if copy is None:
            if entry.created_at < timezone.now() - GRACE:
                problems.append(f"entry {entry.pk} ({entry.action}) was never archived")
        elif copy != hashlib.sha256(as_text(entry).encode()).digest():
            problems.append(f"entry {entry.pk} ({entry.action}) was altered in the site's database")
    problems += [f"entry {pk} was deleted from the site's database" for pk in archived]
    return problems, f"{position}:{last}"
