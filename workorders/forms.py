from django import forms
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import Q
from .models import Company, WorkOrder
from accounts.models import User
from reports.validators import validate_photo_size


class CompanyForm(forms.ModelForm):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=12)
    class Meta:
        model = Company
        fields = ["name", "registration_number", "contact_person", "phone", "district", "email", "password"]

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_phone(self):
        return self.cleaned_data["phone"].strip()

    def validate_unique(self):
        """Not shown on the page: the answer must not tell who has an account. See company_apply()."""
        data = self.cleaned_data
        self.already_used = (User.objects.filter(Q(email__iexact=data.get("email")) | Q(phone_number=data.get("phone"))).exists()
                             or Company.objects.filter(registration_number=data.get("registration_number")).exists())

    def clean_password(self):
        password = self.cleaned_data["password"]
        validate_password(password)
        return password

    @transaction.atomic
    def save(self, commit=True):
        data = self.cleaned_data
        user = User.objects.create_user(data["contact_person"], User.Role.COMPANY, data["password"], email=data["email"], phone_number=data["phone"], is_verified=True, is_approved=False)
        return Company.objects.create(user=user, name=data["name"], registration_number=data["registration_number"], contact_person=data["contact_person"], phone=data["phone"], district=data["district"], approved=False)


class WorkOrderUpdateForm(forms.ModelForm):
    evidence = forms.ImageField(required=False, validators=[validate_photo_size], label="Photo of the work", widget=forms.FileInput(attrs={"accept": "image/*"}))

    class Meta:
        model = WorkOrder
        fields = ["status", "progress_notes"]
        widgets = {"progress_notes": forms.Textarea(attrs={"rows": 3})}
