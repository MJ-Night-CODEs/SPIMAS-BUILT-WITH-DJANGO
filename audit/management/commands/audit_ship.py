from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from audit import archive


class Command(BaseCommand):
    help = "Copy new audit entries to the archive (AUDIT_ARCHIVE_URL). Run it every minute."

    def handle(self, *args, **options):
        if archive.ALIAS not in settings.DATABASES:
            raise CommandError("Set AUDIT_ARCHIVE_URL first. See DEPLOYMENT.md.")
        self.stdout.write(f"Archived {archive.ship()} entries.")
