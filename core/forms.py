from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.validators import RegexValidator
from geography.models import District, Sector
from accounts.phone import normalize_rwanda_phone
from accounts.models import OTPCode
from accounts.staff_security import client_ip, email_domain_allowed, lockout_message, lockout_minutes, normalized_email
from accounts.backends import CitizenPhoneBackend, StaffEmailBackend
import secrets

User = get_user_model()


class LoginForm(AuthenticationForm):
    username = forms.CharField(label="Phone number", widget=forms.TextInput(attrs={"autocomplete": "username", "inputmode": "tel", "placeholder": "0788 123 456"}))
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Wrong phone number or password.",
    }

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.role != User.Role.CITIZEN:
            raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login")
        if user.role == User.Role.CITIZEN and not user.is_verified:
            raise forms.ValidationError("Your phone number is not verified yet. Verify it to continue", code="phone_unverified")

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if username and password:
            self.user_cache = CitizenPhoneBackend().authenticate(self.request, username=username, password=password)
            if self.user_cache is None:
                raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login")
            self.user_cache.backend = "accounts.backends.CitizenPhoneBackend"
            self.confirm_login_allowed(self.user_cache)
        return self.cleaned_data


class StaffLoginForm(LoginForm):
    username = forms.EmailField(
        label="Institutional email",
        widget=forms.EmailInput(attrs={"autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}),
    )
    website = forms.CharField(required=False, widget=forms.HiddenInput())
    captcha_answer = forms.CharField(required=False, label="Security check", max_length=3)

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Invalid credentials or account unavailable",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password"].widget.attrs.update({"autocomplete": "current-password"})
        self.refresh_challenge()

    def refresh_challenge(self):
        """Show an arithmetic question once this browser has failed three times."""
        session = self.request.session if self.request else {}
        self.show_captcha = session.get("staff_failures", 0) >= 3
        self.captcha_question = ""
        if self.show_captcha:
            question = session.setdefault("staff_captcha", {"a": secrets.randbelow(8) + 2, "b": secrets.randbelow(8) + 2})
            self.captcha_question = f"What is {question['a']} + {question['b']}?"

    def clean_username(self):
        return normalized_email(self.cleaned_data["username"])

    def clean(self):
        data = self.cleaned_data
        username, password = data.get("username"), data.get("password")
        if data.get("website"):
            raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login")
        # Both checks run before the password is tested, so their messages reveal nothing about it.
        if username and self.request:
            minutes = lockout_minutes(username, client_ip(self.request))
            if minutes:
                raise forms.ValidationError(lockout_message(minutes), code="locked")
        if self.show_captcha:
            question = self.request.session.pop("staff_captcha", {})
            if data.get("captcha_answer", "").strip() != str(question.get("a", 0) + question.get("b", 0)):
                raise forms.ValidationError("Answer the security question below, then sign in again.", code="security_question")
        if username and password:
            self.user_cache = StaffEmailBackend().authenticate(self.request, username=username, password=password)
            if self.user_cache is None:
                raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login")
            self.user_cache.backend = "accounts.backends.StaffEmailBackend"
            self.confirm_login_allowed(self.user_cache)
        return data

    def confirm_login_allowed(self, user):
        if (user.role not in (User.Role.ENGINEER, User.Role.PAC, User.Role.MINISTER, User.Role.ADMIN)
                or not user.is_approved or not user.is_active):
            raise forms.ValidationError(self.error_messages["invalid_login"], code="invalid_login")
        AuthenticationForm.confirm_login_allowed(self, user)


class StaffAccountForm(forms.ModelForm):
    temporary_password = forms.CharField(min_length=12, widget=forms.PasswordInput, help_text="Give this temporary password to the staff member securely.")
    class Meta:
        model = User
        fields = ["full_name", "email", "phone_number", "role", "district", "temporary_password"]
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["role"].choices = [(User.Role.ENGINEER, "District Engineer"), (User.Role.PAC, "PAC Member"), (User.Role.MINISTER, "Minister / Cabinet")]
        self.fields["district"].required = False
        self.fields["district"].empty_label = "Not assigned"
    def clean(self):
        data = super().clean()
        if data.get("role") == User.Role.ENGINEER and not data.get("district"):
            self.add_error("district", "A district is required for an engineer.")
        if data.get("role") != User.Role.ENGINEER:
            data["district"] = None
        return data
    def clean_email(self):
        email = normalized_email(self.cleaned_data["email"])
        if not email_domain_allowed(email):
            raise forms.ValidationError("Use an approved institutional email address.")
        return email
    def clean_temporary_password(self):
        password = self.cleaned_data["temporary_password"]
        candidate = User(full_name=self.cleaned_data.get("full_name", ""), email=self.cleaned_data.get("email", ""))
        try:
            validate_password(password, candidate)
        except forms.ValidationError as exc:
            raise forms.ValidationError("Choose a stronger temporary password.") from exc
        return password
    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["temporary_password"])
        user.must_change_password = True
        user.is_verified = True
        user.is_approved = True
        if commit: user.save()
        return user


class CitizenRegistrationForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, min_length=12)
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["phone_number"].required = True  # Without a phone there is no code and no sign-in.
        self.fields["national_id"].label = "National ID"
        self.fields["district"].empty_label = "Choose a district"
        self.fields["sector"].empty_label = "Choose a sector"
        district_id = self.data.get("district") or getattr(self.instance, "district_id", None)
        self.fields["sector"].queryset = Sector.objects.filter(district_id=district_id) if district_id else Sector.objects.none()
        self.fields["district"].widget.attrs.update({"data-sector-district": "id_sector", "data-sector-url": "/geography/sectors/"})
        self.fields["sector"].widget.attrs.update({"data-sector-select": "true"})
    class Meta:
        model = User
        fields = ["full_name", "phone_number", "national_id", "district", "sector"]
        widgets = {"phone_number": forms.TelInput(attrs={"autocomplete": "tel-national", "placeholder": "0788 123 456"})}
        error_messages = {"phone_number": {"unique": "An account with this phone number already exists. Sign in instead. If the phone is not verified yet, you can verify it from there."}}
    def clean(self):
        data = super().clean()
        if data.get("phone_number"):
            try:
                data["phone_number"] = normalize_rwanda_phone(data["phone_number"])
            except ValueError as exc:
                self.add_error("phone_number", str(exc))
        if data.get("sector") and data.get("district") and data["sector"].district_id != data["district"].id:
            self.add_error("sector", "Choose a sector in the selected district.")
        return data
    def save(self, commit=True):
        user = super().save(commit=False)
        user.role = User.Role.CITIZEN
        user.is_verified = False
        user.is_approved = True
        user.set_password(self.cleaned_data["password"])
        if commit: user.save()
        return user


class PhoneVerificationForm(forms.Form):
    code = forms.CharField(
        min_length=6, max_length=6, label="Verification code",
        validators=[RegexValidator(r"^[0-9]{6}$", "Enter the six digits of the code.")],
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "autofocus": True,
                                      "pattern": "[0-9]{6}", "class": "otp-input"}),
    )


class ResendCodeForm(forms.Form):
    phone_number = forms.CharField(label="Phone number", max_length=30)
    def clean_phone_number(self):
        try:
            return normalize_rwanda_phone(self.cleaned_data["phone_number"])
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
