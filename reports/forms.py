from django import forms
from .models import Report
from geography.models import Sector
from .validators import validate_photo_size


class ReportForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        district_id = self.data.get("district") or getattr(self.instance, "district_id", None)
        self.fields["sector"].queryset = Sector.objects.filter(district_id=district_id) if district_id else Sector.objects.none()
        self.fields["district"].widget.attrs.update({"data-sector-district": "id_sector", "data-sector-url": "/geography/sectors/"})
        self.fields["sector"].widget.attrs.update({"data-sector-select": "true"})
        self.fields["district"].empty_label = "Choose a district"
        self.fields["sector"].empty_label = "Choose a sector"
        self.fields["photo"].validators.append(validate_photo_size)
        self.fields["severity"].choices = Report.Severity.choices  # no empty "---" option
    class Meta:
        model = Report
        fields = ["category", "district", "sector", "latitude", "longitude", "severity", "description", "tags", "photo"]
        widgets = {"category": forms.RadioSelect, "severity": forms.RadioSelect, "tags": forms.CheckboxSelectMultiple,
                   "photo": forms.FileInput(attrs={"accept": "image/*", "aria-labelledby": "photo-label"}), "description": forms.Textarea(attrs={"maxlength": 500, "rows": 4, "placeholder": "What is broken, and how does it affect people?"}), "latitude": forms.HiddenInput(), "longitude": forms.HiddenInput()}


class DecisionForm(forms.Form):
    ACTIONS = {
        Report.Status.SUBMITTED: [("review", "Begin review"), ("reject", "Reject report")],
        Report.Status.UNDER_REVIEW: [("assign", "Assign to company"), ("reject", "Reject report")],
        Report.Status.IN_PROGRESS: [("resolve", "Verify and resolve")],
    }
    action = forms.ChoiceField(error_messages={"invalid_choice": "That action is not valid for this report's current status."})
    company = forms.IntegerField(required=False, widget=forms.HiddenInput())
    note = forms.CharField(required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, status="", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["action"].choices = self.ACTIONS.get(status, [])

    def clean(self):
        data = super().clean()
        if data.get("action") == "assign" and not data.get("company"):
            raise forms.ValidationError("Choose a company to assign this report.")
        if data.get("action") == "reject" and not data.get("note"):
            raise forms.ValidationError("Write a note that explains why the report is rejected.")
        return data
