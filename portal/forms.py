from django import forms
from django.forms import BaseModelFormSet, modelformset_factory

from mt5.models import MAX_LEVERAGE, GroupMapping, LeverageOption, ProductTier


class GroupMappingForm(forms.ModelForm):
    class Meta:
        model = GroupMapping
        fields = ["product", "kind", "book", "default_leverage", "open_for_new_accounts", "notes"]
        widgets = {"notes": forms.TextInput(attrs={"placeholder": "optional note", "size": 24})}

    def __init__(self, *args, shared_choices=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = ProductTier.objects.filter(active=True)
        self.fields["product"].empty_label = "-- no product --"
        self.fields["default_leverage"].queryset = LeverageOption.objects.filter(active=True, value__lte=MAX_LEVERAGE)
        self.fields["default_leverage"].empty_label = "-- group default --"
        if shared_choices:      # the lists of products and leverages are read once for all the rows, not once per row
            self.fields["product"].choices = shared_choices["product"]
            self.fields["default_leverage"].choices = shared_choices["default_leverage"]


class BaseGroupMappingFormSet(BaseModelFormSet):
    """About 290 rows share the same two drop-down lists: read them from the database once."""

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        if getattr(self, "_shared_choices", None) is None:
            probe = GroupMappingForm()
            self._shared_choices = {"product": list(probe.fields["product"].choices), "default_leverage": list(probe.fields["default_leverage"].choices)}
        kwargs["shared_choices"] = self._shared_choices
        return kwargs


GroupMappingFormSet = modelformset_factory(GroupMapping, form=GroupMappingForm, formset=BaseGroupMappingFormSet, extra=0)


class LeverageOptionForm(forms.ModelForm):
    class Meta:
        model = LeverageOption
        fields = ["value", "active", "sort_order"]


LeverageFormSet = modelformset_factory(LeverageOption, form=LeverageOptionForm, extra=1, can_delete=True)


class ProductTierForm(forms.ModelForm):
    class Meta:
        model = ProductTier
        fields = ["name", "spread_label", "min_deposit", "max_leverage", "features", "description", "active", "sort_order"]
        widgets = {"features": forms.Textarea(attrs={"rows": 5})}


ProductFormSet = modelformset_factory(ProductTier, form=ProductTierForm, extra=1, can_delete=True)


class GroupFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Search", widget=forms.TextInput(attrs={"placeholder": "part of the group name"}))
    user = forms.CharField(required=False, label="User", widget=forms.TextInput(attrs={"placeholder": "user: name, login or email"}))
    kind = forms.ChoiceField(required=False, choices=[("", "Live and demo")] + list(GroupMapping.Kind.choices))
    book = forms.ChoiceField(required=False, choices=[("", "Any book"), ("A", "A-book"), ("B", "B-book"), ("mixed", "Mixed (split)"), ("unset", "Book not set")])
    status = forms.ChoiceField(
        required=False,
        choices=[("", "Mapped and no product"), ("mapped", "Mapped to a product"), ("no_product", "No product"), ("unmapped", "Not set up (no product or kind)"), ("with_accounts", "With accounts"), ("gone", "No longer on server")],
    )
