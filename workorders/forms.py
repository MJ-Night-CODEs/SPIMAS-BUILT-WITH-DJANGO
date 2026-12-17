from django import forms
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from .models import Company, WorkOrder
from accounts.models import User


class CompanyForm(forms.ModelForm):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=12)
    class Meta:
        model = Company
        fields = ["name", "registration_number", "contact_person", "phone", "district", "email", "password"]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        if User.objects.filter(phone_number=phone).exists():
            raise forms.ValidationError("An account with this phone number already exists.")
        return phone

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
    evidence = forms.ImageField(required=False, label="Photo of the work", widget=forms.FileInput(attrs={"accept": "image/*"}))

    class Meta:
        model = WorkOrder
        fields = ["status", "progress_notes"]
        widgets = {"progress_notes": forms.Textarea(attrs={"rows": 3})}
