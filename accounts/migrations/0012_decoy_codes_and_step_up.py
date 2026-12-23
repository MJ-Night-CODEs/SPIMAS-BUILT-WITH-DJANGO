import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def fill_phone_numbers(apps, schema_editor):
    codes = apps.get_model("accounts", "OTPCode").objects.using(schema_editor.connection.alias)
    for code in codes.select_related("user"):
        codes.filter(pk=code.pk).update(phone_number=code.user.phone_number or "")


def remove_decoys(apps, schema_editor):
    """The old version needs a user. Decoys belong to nobody and end after minutes."""
    apps.get_model("accounts", "OTPCode").objects.using(schema_editor.connection.alias).filter(user=None).delete()


class Migration(migrations.Migration):
    dependencies = [("accounts", "0011_password_reset_code")]
    # PostgreSQL does not change a table that still has unchecked rows from the same transaction.
    atomic = False

    operations = [
        migrations.AddField("otpcode", "phone_number", models.CharField(db_index=True, default="", max_length=20), preserve_default=False),
        migrations.RunPython(fill_phone_numbers, migrations.RunPython.noop),
        migrations.AlterField("otpcode", "user", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="otp_codes", to=settings.AUTH_USER_MODEL)),
        migrations.RunPython(migrations.RunPython.noop, remove_decoys),
        migrations.CreateModel(
            name="StepUpGrant",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("operation_hash", models.CharField(max_length=64)),
                ("method", models.CharField(max_length=6)),
                ("path", models.CharField(max_length=200)),
                ("ip_address", models.GenericIPAddressField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField()),
                ("used_at", models.DateTimeField(blank=True, null=True)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="step_up_grants", to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
