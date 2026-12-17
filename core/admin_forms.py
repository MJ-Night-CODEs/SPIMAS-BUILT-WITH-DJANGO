"""Forms for the administrator area."""
from django import forms
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from accounts.models import User
from accounts.staff_security import email_domain_allowed, normalized_email
from budgets.models import Budget, Expenditure
from reports.models import Category
from workorders.models import WorkOrder

STAFF_ROLE_CHOICES = [
    (User.Role.ENGINEER, "District Engineer"), (User.Role.PAC, "PAC Member"), (User.Role.MINISTER, "Minister / Cabinet"),
]


class StaffEditForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["full_name", "email", "phone_number", "role", "district"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["role"].choices = STAFF_ROLE_CHOICES
        self.fields["email"].required = True
        self.fields["district"].empty_label = "Not assigned"

    def clean_email(self):
        email = normalized_email(self.cleaned_data["email"])
        if not email_domain_allowed(email):
            raise forms.ValidationError("Use an approved institutional email address.")
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Another account already uses this email.")
        return email

    def clean(self):
        data = super().clean()
        if data.get("role") == User.Role.ENGINEER and not data.get("district"):
            self.add_error("district", "A district is required for an engineer.")
        elif data.get("role") != User.Role.ENGINEER:
            data["district"] = None
        return data


class TemporaryPasswordForm(forms.Form):
    temporary_password = forms.CharField(
        min_length=12, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="At least 12 characters. The staff member must change it after signing in.",
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_temporary_password(self):
        password = self.cleaned_data["temporary_password"]
        validate_password(password, self.user)
        return password


class BudgetForm(forms.ModelForm):
    class Meta:
        model = Budget
        fields = ["district", "category", "fiscal_year", "allocated_amount"]
        labels = {"allocated_amount": "Allocated amount (RWF)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["district"].empty_label = "Choose a district"
        self.fields["category"].empty_label = "Choose a category"
        self.fields["fiscal_year"].initial = timezone.localdate().year
        self.fields["fiscal_year"].min_value = 2000
        self.fields["allocated_amount"].widget.attrs["min"] = 1

    def clean_fiscal_year(self):
        year = self.cleaned_data["fiscal_year"]
        if not 2000 <= year <= timezone.localdate().year + 5:
            raise forms.ValidationError("Enter a valid fiscal year.")
        return year

    def clean_allocated_amount(self):
        amount = self.cleaned_data["allocated_amount"]
        if amount <= 0:
            raise forms.ValidationError("Enter an amount above zero.")
        return amount

    def clean(self):
        data = super().clean()
        same = {name: data.get(name) for name in ("district", "category", "fiscal_year")}
        if all(same.values()) and Budget.objects.filter(**same).exists():
            raise forms.ValidationError("A budget for this district, category and year already exists.")
        return data


class ExpenditureForm(forms.ModelForm):
    class Meta:
        model = Expenditure
        fields = ["spent_amount", "work_order"]
        labels = {"spent_amount": "Amount spent (RWF)"}

    def __init__(self, *args, budget, **kwargs):
        super().__init__(*args, **kwargs)
        orders = WorkOrder.objects.filter(report__district=budget.district).exclude(status=WorkOrder.Status.CANCELLED)
        self.fields["work_order"].queryset = orders.select_related("report__category", "company")
        self.fields["work_order"].label_from_instance = lambda o: f"Order {o.pk}: {o.report.category}, {o.company.name}"
        self.fields["work_order"].empty_label = "Not linked to a work order"
        self.fields["spent_amount"].widget.attrs["min"] = 1

    def clean_spent_amount(self):
        amount = self.cleaned_data["spent_amount"]
        if amount <= 0:
            raise forms.ValidationError("Enter an amount above zero.")
        return amount


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name"]

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Category.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError("This category already exists.")
        return name
