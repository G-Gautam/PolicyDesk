import datetime as dt
from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model

from .models import Broker, Insurer, Policy, PolicyChange, PolicyTerm, Rate, display_name


class PersonField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return display_name(obj)


class DateInput(forms.DateInput):
    input_type = 'date'


class MonthField(forms.DateField):
    widget = forms.DateInput(attrs={'type': 'month'})
    input_formats = ['%Y-%m', '%Y-%m-%d']

    def to_python(self, value):
        d = super().to_python(value)
        return d.replace(day=1) if d else d


class IntakeForm(forms.Form):
    """A new policy (or a new term for one) that needs to be uploaded to head office."""
    broker = forms.ModelChoiceField(queryset=Broker.objects.filter(active=True).exclude(role=Broker.HOUSE))
    client_name = forms.CharField(max_length=200, label='Client name', help_text='As it should appear on the policy')
    customer_number = forms.CharField(max_length=30, required=False, label='Customer #')
    field_order = ['broker', 'customer_number', 'client_name']
    line = forms.ChoiceField(choices=Policy.LINES[:3], label='Line')
    insurer = forms.ModelChoiceField(queryset=Insurer.objects.all(), required=False)
    new_insurer = forms.CharField(max_length=80, required=False, label='Or a new insurer')
    kind = forms.ChoiceField(choices=PolicyTerm.KINDS, initial=PolicyTerm.NBS, label='Type')
    term_start = forms.DateField(widget=DateInput, label='Start date')
    premium = forms.DecimalField(max_digits=12, decimal_places=2, required=False, min_value=Decimal('0'),
                                 help_text='Annual premium, if known')
    policy_number = forms.CharField(max_length=40, required=False, label='Policy # (if already issued)')
    notes = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), required=False)

    def __init__(self, *a, broker=None, **kw):
        super().__init__(*a, **kw)
        if broker is not None:              # a broker submits for themselves
            self.fields['broker'].initial = broker
            self.fields['broker'].disabled = True
            self.fields['broker'].queryset = Broker.objects.filter(pk=broker.pk)

    def clean(self):
        c = super().clean()
        if c.get('new_insurer') and c.get('insurer'):
            self.add_error('new_insurer', 'Pick an insurer or type a new one, not both.')
        return c


class TermEditForm(forms.ModelForm):
    account_rep = PersonField(queryset=get_user_model().objects.filter(is_active=True).order_by('first_name', 'username'),
                              required=False, label='Account rep')

    class Meta:
        model = PolicyTerm
        fields = ['kind', 'term_start', 'premium', 'intake_month', 'account_rep', 'notes']
        widgets = {'term_start': DateInput, 'intake_month': forms.DateInput(attrs={'type': 'month'}, format='%Y-%m'),
                   'notes': forms.Textarea(attrs={'rows': 3})}
        labels = {'intake_month': 'Payroll month', 'term_start': 'Start date', 'kind': 'Type'}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields['intake_month'].input_formats = ['%Y-%m', '%Y-%m-%d']


class PolicyEditForm(forms.ModelForm):
    class Meta:
        model = Policy
        fields = ['policy_number', 'line', 'insurer', 'broker']
        labels = {'broker': 'Account exec'}


class PolicyNumberForm(forms.Form):
    policy_number = forms.CharField(max_length=40, label='Policy #')


class ChangeRequestForm(forms.Form):
    request = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), label='Change needed', max_length=4000)
    urgency = forms.ChoiceField(choices=PolicyChange.URGENCIES, initial=PolicyChange.GREEN, widget=forms.RadioSelect,
                                label='How urgent?')


class UrgencyForm(forms.Form):
    urgency = forms.ChoiceField(choices=PolicyChange.URGENCIES)


class PayrollUploadForm(forms.Form):
    file = forms.FileField(label='Payroll upload ZIP',
                           help_text='The "payroll upload <month>.zip" file the payroll tool made.')


class BrokerForm(forms.ModelForm):
    class Meta:
        model = Broker
        fields = ['name', 'role', 'parent', 'email', 'ho_producer_name', 'aliases', 'active', 'left_on']
        widgets = {'aliases': forms.Textarea(attrs={'rows': 3}), 'left_on': DateInput}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        qs = Broker.objects.exclude(role=Broker.HOUSE).filter(parent__isnull=True)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        self.fields['parent'].queryset = qs
        if self.instance.pk and self.instance.children.exists():
            self.fields['parent'].disabled = True

    def clean_parent(self):
        p = self.cleaned_data.get('parent')
        if p and self.instance.pk and self.instance.children.exists():
            raise forms.ValidationError('This broker is a parent broker.')
        return p


class RateForm(forms.ModelForm):
    rate_pct = forms.DecimalField(max_digits=6, decimal_places=2, min_value=0, max_value=100, label='Rate (%)')
    field_order = ['rate_pct', 'effective_from', 'source', 'note']

    class Meta:
        model = Rate
        fields = ['effective_from', 'source', 'note']
        widgets = {'effective_from': DateInput}


class RoleForm(forms.Form):
    full_name = forms.CharField(max_length=150, required=False, label='Name')
    role = forms.ChoiceField(choices=[('broker', 'Broker'), ('staff', 'Office staff'), ('accounting', 'Accounting'), ('owner', 'Owner')])
    broker = forms.ModelChoiceField(queryset=Broker.objects.exclude(role=Broker.HOUSE), required=False,
                                    label='Linked broker',
                                    help_text='Which broker this person is. Required for a broker; optional for owners and '
                                              'staff who also sell (it gives them "My statements").')

    def clean(self):
        c = super().clean()
        if c.get('role') == 'broker' and not c.get('broker'):
            self.add_error('broker', 'Pick the broker this login belongs to.')
        return c


class InviteForm(forms.Form):
    email = forms.EmailField()
    full_name = forms.CharField(max_length=150, required=False, label='Name')
    role = forms.ChoiceField(choices=[('broker', 'Broker'), ('staff', 'Office staff'), ('accounting', 'Accounting'), ('owner', 'Owner')])
    broker = forms.ModelChoiceField(queryset=Broker.objects.exclude(role=Broker.HOUSE), required=False,
                                    help_text='For a broker login: which broker they are')

    def clean(self):
        c = super().clean()
        if c.get('role') == 'broker' and not c.get('broker'):
            self.add_error('broker', 'Pick the broker this login belongs to.')
        return c
