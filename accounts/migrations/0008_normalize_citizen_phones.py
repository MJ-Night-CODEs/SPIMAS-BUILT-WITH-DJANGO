"""Rewrite old citizen phone numbers (for example 0788...) as +250788..., the format login uses."""
from django.db import migrations

from accounts.phone import normalize_rwanda_phone


def normalize_phones(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    for user in User.objects.filter(role="citizen", phone_number__isnull=False):
        try:
            phone = normalize_rwanda_phone(user.phone_number)
        except ValueError:
            print(f"\n  Skipped user id {user.pk}: the phone number is not a valid Rwanda mobile number.")
            continue
        if phone == user.phone_number:
            continue
        if User.objects.filter(phone_number=phone).exists():
            print(f"\n  Skipped user id {user.pk}: another account already uses the same phone number.")
            continue
        User.objects.filter(pk=user.pk).update(phone_number=phone)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0007_staffmfafailure")]
    operations = [migrations.RunPython(normalize_phones, migrations.RunPython.noop)]
