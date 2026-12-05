from django import forms
from django.contrib.auth import get_user_model

from .models import Activity, AssignmentRule, Lead, MessageTemplate, ScoringRule, Stage, Task

User = get_user_model()


def staff_queryset():
    return User.objects.filter(is_staff=True, is_active=True).order_by("username")


class LeadForm(forms.ModelForm):
    class Meta:
        model = Lead
        fields = ["first_name", "last_name", "email", "phone", "country", "language", "timezone", "preferred_channel", "source",
                  "utm_source", "utm_medium", "utm_campaign", "tags", "owner", "stage", "consent_call", "consent_email", "consent_whatsapp", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = staff_queryset()
        self.fields["owner"].required = False
        self.fields["stage"].queryset = Stage.objects.filter(active=True)
        self.fields["stage"].required = False


class ActivityForm(forms.ModelForm):
    class Meta:
        model = Activity
        fields = ["type", "direction", "subject", "body", "outcome", "duration_sec"]
        widgets = {"body": forms.Textarea(attrs={"rows": 3, "placeholder": "what was said / agreed"}),
                   "duration_sec": forms.NumberInput(attrs={"placeholder": "seconds"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["type"].choices = [c for c in Activity.Type.choices if c[0] != "system"]


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = ["title", "due_at", "assigned_to"]
        widgets = {"due_at": forms.DateTimeInput(attrs={"type": "datetime-local"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"].queryset = staff_queryset()


class LeadFilterForm(forms.Form):
    q = forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "name, email, phone"}))
    stage = forms.ModelChoiceField(queryset=Stage.objects.all(), required=False, empty_label="All stages")
    owner = forms.ModelChoiceField(queryset=User.objects.filter(is_staff=True), required=False, empty_label="Any owner")
    source = forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "source"}))
    mine = forms.BooleanField(required=False, label="Mine only")


class ImportForm(forms.Form):
    file = forms.FileField(help_text="CSV with a header row. Columns: first_name, last_name, email, phone, country, language, source, utm_source, utm_medium, utm_campaign, tags, notes (or a single name column).")


StageFormSet = forms.modelformset_factory(Stage, fields=["name", "sort_order", "is_won", "is_lost", "requires_deposit", "active"], extra=1, can_delete=True)
TemplateFormSet = forms.modelformset_factory(MessageTemplate, fields=["channel", "name", "subject", "body", "approved", "active"], extra=1, can_delete=True,
                                             widgets={"body": forms.Textarea(attrs={"rows": 3, "cols": 40})})
ScoringFormSet = forms.modelformset_factory(ScoringRule, fields=["field", "op", "value", "points", "active"], extra=1, can_delete=True)


class AssignmentForm(forms.ModelForm):
    class Meta:
        model = AssignmentRule
        fields = ["country", "language", "user", "active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = staff_queryset()


AssignmentFormSet = forms.modelformset_factory(AssignmentRule, form=AssignmentForm, extra=1, can_delete=True)
