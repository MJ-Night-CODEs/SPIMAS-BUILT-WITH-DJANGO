"""Create a system admin from environment-provided credentials."""
import getpass
import os
import sys
from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils import timezone
from accounts.models import User
from accounts.staff_security import email_domain_allowed, normalized_email


class Command(BaseCommand):
    help = "Create a SPIMAS administrator from SPIMAS_ADMIN_EMAIL and SPIMAS_ADMIN_PASSWORD, or by asking for them."
    def handle(self, *args, **options):
        email, password = normalized_email(os.getenv("SPIMAS_ADMIN_EMAIL", "")), os.getenv("SPIMAS_ADMIN_PASSWORD")
        if not email and sys.stdin.isatty():
            email = normalized_email(input("Institutional email: "))
            password = getpass.getpass("Temporary password (12+ characters): ")
        if not email or not password or len(password) < 12 or not email_domain_allowed(email):
            raise CommandError("Use an approved institutional email and a password of 12+ characters.")
        if User.objects.filter(email=email).exists():
            raise CommandError("An account with that email already exists.")
        user = User(email=email, full_name="SPIMAS Administrator", role=User.Role.ADMIN)
        try:
            validate_password(password, user)
        except ValidationError as exc:
            raise CommandError("The administrator password does not meet the configured password rules.") from exc
        user = User.objects.create_superuser(email=email, full_name="SPIMAS Administrator", password=password)
        user.must_change_password = True
        user.password_changed_at = timezone.now()
        user.save(update_fields=["must_change_password", "password_changed_at"])
        self.stdout.write(self.style.SUCCESS("Administrator created."))
