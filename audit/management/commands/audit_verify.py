from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.staff_security import alert_administrators
from audit import archive


class Command(BaseCommand):
    help = "Compare the audit log with its archive. Fails, and alerts the administrators, when entries are missing or altered."

    def add_arguments(self, parser):
        parser.add_argument("--head", default="", help="The head that an earlier run printed.")

    def handle(self, *args, head, **options):
        if archive.ALIAS not in settings.DATABASES:
            raise CommandError("Set AUDIT_ARCHIVE_URL first. See DEPLOYMENT.md.")
        problems, new_head = archive.verify(head)
        if problems:
            shown = "\n".join(problems[:50]) + (f"\n... and {len(problems) - 50} more" if len(problems) > 50 else "")
            alert_administrators("SPIMAS audit log problem", shown)
            raise CommandError(f"{len(problems)} problems:\n{shown}")
        self.stdout.write(f"No missing or altered entries. Head: {new_head}")
