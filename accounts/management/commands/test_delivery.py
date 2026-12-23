from django.core.management.base import BaseCommand, CommandError

from accounts.phone import normalize_rwanda_phone
from accounts.sms import SMSDeliveryError, send_sms
from core.background import try_mail


class Command(BaseCommand):
    help = "Send a real test SMS and email with the current settings, for example after changing the provider."

    def add_arguments(self, parser):
        parser.add_argument("--sms", metavar="PHONE")
        parser.add_argument("--email", metavar="ADDRESS")

    def handle(self, *args, sms, email, **options):
        if not sms and not email:
            raise CommandError("Pass --sms PHONE, --email ADDRESS or both.")
        failed = []
        if sms:
            try:
                send_sms(normalize_rwanda_phone(sms), "SPIMAS test message. No action is needed.")
                self.stdout.write("SMS: accepted by the provider. Check that it arrives.")
            except (SMSDeliveryError, ValueError) as exc:
                failed.append(f"SMS: {exc}")
        if email:
            if try_mail("SPIMAS test message", "This is a test. No action is needed.", email):
                self.stdout.write("Email: accepted by the mail server. Check that it arrives, also in the spam folder.")
            else:
                failed.append("Email: not accepted. The log shows the reason.")
        if failed:
            raise CommandError("\n".join(failed))
