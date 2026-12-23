"""Custom SPIMAS identity model."""
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone

from .phone import normalize_rwanda_phone


class UserManager(BaseUserManager):
    def create_user(self, full_name, role, password=None, **extra_fields):
        if not full_name:
            raise ValueError("A full name is required.")
        if extra_fields.get("email"):
            extra_fields["email"] = extra_fields["email"].strip().lower()
        user = self.model(full_name=full_name.strip(), role=role, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, full_name="SPIMAS Administrator", password=None, **extra_fields):
        extra_fields.update(is_staff=True, is_superuser=True, is_verified=True, is_approved=True)
        extra_fields.pop("role", None)  # Always an administrator; passing it twice raises TypeError.
        return self.create_user(full_name, User.Role.ADMIN, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        CITIZEN = "citizen", "Citizen"
        COMPANY = "company", "Company"
        NGO = "ngo", "NGO"
        ENGINEER = "engineer", "District Engineer"
        PAC = "pac", "PAC Member"
        MINISTER = "minister", "Minister / Cabinet"
        ADMIN = "admin", "System Administrator"

    full_name = models.CharField(max_length=100)
    phone_number = models.CharField(max_length=20, unique=True, null=True, blank=True)
    email = models.EmailField(max_length=254, unique=True, null=True, blank=True)
    national_id = models.CharField(max_length=20, unique=True, null=True, blank=True)
    sector = models.ForeignKey("geography.Sector", null=True, blank=True, on_delete=models.PROTECT)
    role = models.CharField(max_length=16, choices=Role.choices)
    district = models.ForeignKey("geography.District", null=True, blank=True, on_delete=models.PROTECT, related_name="engineers")
    is_verified = models.BooleanField(default=False)
    is_approved = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    must_change_password = models.BooleanField(default=False)
    password_changed_at = models.DateTimeField(null=True, blank=True)
    mfa_secret = models.TextField(blank=True)
    mfa_enabled = models.BooleanField(default=False)
    last_totp_step = models.BigIntegerField(default=-1)
    last_mfa_at = models.DateTimeField(null=True, blank=True)
    token_version = models.PositiveIntegerField(default=0, editable=False)  # Raising it ends every API token.
    is_demo = models.BooleanField(default=False, editable=False)  # Set only by the demo_data command.
    created_at = models.DateTimeField(auto_now_add=True)
    objects = UserManager()
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    def save(self, *args, **kwargs):
        # Citizens sign in by phone, so always store one format: +2507XXXXXXXX.
        if self.role == self.Role.CITIZEN and self.phone_number:
            try:
                self.phone_number = normalize_rwanda_phone(self.phone_number)
            except ValueError:
                pass  # The registration form is what rejects invalid numbers.
        super().save(*args, **kwargs)

    def __str__(self):
        return self.full_name


class Profile(models.Model):
    """Optional personal details. One-to-one: the database allows a single profile per user."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    bio = models.TextField(max_length=500, blank=True)
    location = models.CharField(max_length=100, blank=True)
    birth_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Profile of {self.user.full_name}"


class OTPCode(models.Model):
    class Purpose(models.TextChoices):
        VERIFY_PHONE = "verify_phone", "Verify phone"
        RESET_PASSWORD = "reset_password", "Reset password"
    # Codes belong to a phone number. Without a user it is a decoy: the number cannot use a code, but every page behaves
    # as if it could, so nobody learns which numbers have an account.
    phone_number = models.CharField(max_length=20, db_index=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE, related_name="otp_codes")
    purpose = models.CharField(max_length=24, choices=Purpose.choices)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at


class StaffLoginFailure(models.Model):
    """A minimal security event used for staff lockout and IP rate limiting."""
    identifier_hash = models.CharField(max_length=64)
    ip_address = models.GenericIPAddressField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["identifier_hash", "ip_address", "created_at"])]


class CitizenLoginFailure(models.Model):
    """The same for citizens. Kept apart, so citizens behind a shared address never lock the staff page."""
    identifier_hash = models.CharField(max_length=64)
    ip_address = models.GenericIPAddressField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["identifier_hash", "ip_address", "created_at"])]


class StaffRecoveryCode(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_recovery_codes")
    code_hash = models.CharField(max_length=128)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PasswordHistory(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="password_history")
    password_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)


class StaffSession(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_sessions")
    session_key_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)


class StaffPasswordResetToken(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_password_reset_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class StepUpGrant(models.Model):
    """One staff change over the API, confirmed with an authenticator code. See api/stepup.py."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="step_up_grants")
    token_hash = models.CharField(max_length=64, unique=True)
    operation_hash = models.CharField(max_length=64)
    method = models.CharField(max_length=6)
    path = models.CharField(max_length=200)
    ip_address = models.GenericIPAddressField()
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)


class StaffMFAFailure(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="staff_mfa_failures")
    ip_address = models.GenericIPAddressField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
