from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model

from .fields import to_decimal
from .models import Addition, CustomField, Grain, MappingProposal, MappingReview, Outcome, Statement, WrongReason
from .roles import ROLES
from .sampling import DEFAULT_STRATA, STRATA_DIMENSIONS

SCALE_CHOICES = [("1", "Units (as is)"), ("1000", "Thousands"), ("1000000", "Millions"), ("1000000000", "Billions")]


class DecimalTextFormField(forms.CharField):
    """Accepts '1,234.5' or '(1,234.5)' (accounting negative) and returns an exact Decimal. Never float."""

    def to_python(self, value):
        value = super().to_python(value)
        if value in (None, ""):
            return None
        text = value.strip().replace(" ", "")
        negative = text.startswith("(") and text.endswith(")")
        if negative:
            text = text[1:-1]
        try:
            result = to_decimal(text)
        except Exception as exc:  # ValidationError or InvalidOperation
            raise forms.ValidationError("Enter a number such as 1,234.5 or (1,234.5).") from exc
        return -result if negative else result


class VerdictForm(forms.Form):
    outcome = forms.ChoiceField(choices=Outcome.choices, widget=forms.RadioSelect)
    reason = forms.ChoiceField(choices=[("", "— reason —")] + list(WrongReason.choices), required=False)
    reviewer_value = DecimalTextFormField(required=False, label="Value you believe is right (full units)")
    location_note = forms.CharField(required=False, max_length=500, label="Where in the filing")
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        data = super().clean()
        if data.get("outcome") == Outcome.WRONG:
            if not data.get("reason"):
                self.add_error("reason", "Pick a reason for a Wrong verdict.")
        else:
            data["reason"] = ""
            data["reviewer_value"] = None
        return data


class AdjudicationForm(VerdictForm):
    reviewer_value = DecimalTextFormField(required=False, label="Correct value (full units)")
    location_note = None


class MappingReviewForm(forms.ModelForm):
    class Meta:
        model = MappingReview
        fields = ["outcome", "right_target_kind", "right_data_point", "note"]
        widgets = {"outcome": forms.RadioSelect, "note": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, data_points=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["outcome"] = forms.ChoiceField(choices=MappingReview._meta.get_field("outcome").choices, widget=forms.RadioSelect)
        self.fields["right_target_kind"] = forms.ChoiceField(choices=[("", "— if wrong —")] + list(MappingReview.Target.choices), required=False,
                                                             label="If wrong, it should be")
        self.fields["right_data_point"] = forms.ChoiceField(
            choices=[("", "— data point —")] + [(d, d) for d in data_points], required=False, label="Right data point")


class ProposalForm(forms.ModelForm):
    class Meta:
        model = MappingProposal
        fields = ["kind", "data_point", "custom_field", "new_field_name", "definition", "statement", "unit", "note"]
        widgets = {"kind": forms.RadioSelect, "definition": forms.Textarea(attrs={"rows": 2}), "note": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, data_points=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"] = forms.ChoiceField(choices=MappingProposal.Kind.choices, widget=forms.RadioSelect, initial=MappingProposal.Kind.EXISTING)
        self.fields["statement"] = forms.ChoiceField(choices=[("", "— statement —")] + list(Statement.choices), required=False)
        self.fields["data_point"] = forms.ChoiceField(
            choices=[("", "— existing data point —")] + [(d, d) for d in data_points], required=False)
        self.fields["custom_field"].queryset = CustomField.objects.filter(active=True)
        self.fields["custom_field"].required = False


class AdditionForm(forms.Form):
    kind = forms.ChoiceField(choices=Addition.Kind.choices, widget=forms.RadioSelect)
    label = forms.CharField(max_length=300, label="Line label as printed")
    statement = forms.ChoiceField(choices=Statement.choices)
    maps_to_data_point = forms.ChoiceField(required=False, label="Maps to our data point")
    custom_field = forms.ModelChoiceField(queryset=CustomField.objects.none(), required=False)
    unit = forms.CharField(max_length=40, initial="USD")
    scale = forms.ChoiceField(choices=SCALE_CHOICES, initial="1000000", label="Printed in")
    accession = forms.RegexField(regex=r"^\d{10}-\d{2}-\d{6}$", label="Filing accession", help_text="e.g. 0000320193-25-000079")
    location = forms.CharField(max_length=500, label="Location (page / R-report / table / line)")
    xbrl_tag = forms.CharField(max_length=200, required=False, label="XBRL tag (if known)")
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    PERIOD_ROWS = 5

    def __init__(self, *args, data_points=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["maps_to_data_point"].choices = [("", "— new field (none of ours) —")] + [(d, d) for d in data_points]
        self.fields["custom_field"].queryset = CustomField.objects.filter(active=True)
        for i in range(self.PERIOD_ROWS):
            self.fields[f"period_end_{i}"] = forms.DateField(required=False, label="Period end", widget=forms.DateInput(attrs={"type": "date"}))
            self.fields[f"grain_{i}"] = forms.ChoiceField(choices=Grain.choices, required=False, initial="FY", label="Grain")
            self.fields[f"value_{i}"] = DecimalTextFormField(required=False, label="Value as printed")

    def period_rows(self):
        return [(self[f"period_end_{i}"], self[f"grain_{i}"], self[f"value_{i}"]) for i in range(self.PERIOD_ROWS)]

    def clean(self):
        data = super().clean()
        periods = []
        for i in range(self.PERIOD_ROWS):
            end, grain, value = data.get(f"period_end_{i}"), data.get(f"grain_{i}"), data.get(f"value_{i}")
            if end is None and value is None:
                continue
            if end is None or value is None:
                raise forms.ValidationError(f"Period row {i + 1}: give both the period end and the value.")
            periods.append({"period_end": end, "grain": grain or "FY", "value": value})
        if not periods:
            raise forms.ValidationError("Enter at least one period and value.")
        data["periods"] = periods
        data["scale"] = Decimal(data.get("scale") or "1")
        if data.get("kind") == Addition.Kind.MISSING_PERIOD and not data.get("maps_to_data_point"):
            self.add_error("maps_to_data_point", "A missing period must name the line we show.")
        if data.get("kind") == Addition.Kind.CUSTOM_FIELD and not data.get("custom_field"):
            self.add_error("custom_field", "Pick the desk custom field.")
        return data


class LeadDecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=[("confirmed", "Confirm"), ("confirmed_corrected", "Confirm with correction"), ("rejected", "Reject")])
    corrected_value = DecimalTextFormField(required=False, label="Corrected value (full units)")
    corrected_target = forms.CharField(required=False, max_length=200, label="Corrected target")
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class CustomFieldForm(forms.ModelForm):
    class Meta:
        model = CustomField
        fields = ["name", "definition", "statement", "unit", "active"]
        widgets = {"definition": forms.Textarea(attrs={"rows": 2})}


class InviteForm(forms.Form):
    email = forms.EmailField()
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    role = forms.ChoiceField(choices=[(r, r) for r in ROLES])

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if get_user_model().objects.filter(username__iexact=email).exists():
            raise forms.ValidationError("A user with this email already exists.")
        return email


class BatchForm(forms.Form):
    name = forms.CharField(max_length=160)
    sample_size = forms.IntegerField(min_value=1, max_value=5000, initial=50)
    seed = forms.CharField(max_length=64, required=False, help_text="Leave blank for a random seed (stored with the batch).")
    double_share = DecimalTextFormField(initial="0.10", label="Double-review share (0 to 1)")
    strata = forms.MultipleChoiceField(choices=[(d, d) for d in STRATA_DIMENSIONS], initial=DEFAULT_STRATA,
                                       widget=forms.CheckboxSelectMultiple, required=False)
    tickers = forms.CharField(required=False, help_text="Optional: comma-separated tickers to limit the population.")
    statements = forms.MultipleChoiceField(choices=Statement.choices[:3], required=False, widget=forms.CheckboxSelectMultiple)
    grains = forms.MultipleChoiceField(choices=[("FY", "FY"), ("I", "Instant")], required=False, widget=forms.CheckboxSelectMultiple)
    reviewers = forms.ModelMultipleChoiceField(queryset=get_user_model().objects.none(), widget=forms.CheckboxSelectMultiple)
    hide_pipeline_verdict = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, reviewers=None, **kwargs):
        super().__init__(*args, **kwargs)
        if reviewers is not None:
            self.fields["reviewers"].queryset = reviewers

    def clean_double_share(self):
        value = self.cleaned_data["double_share"]
        if value is None or value < 0 or value > 1:
            raise forms.ValidationError("Enter a share between 0 and 1.")
        return value
