import datetime as dt
from decimal import Decimal

from django import forms

from .models import Adjustment, Broker, Insurer, Policy, PolicyChange, PolicyTerm, Rate, Statement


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
    class Meta:
        model = PolicyTerm
        fields = ['kind', 'term_start', 'premium', 'intake_month', 'notes']
        widgets = {'term_start': DateInput, 'intake_month': forms.DateInput(attrs={'type': 'month'}, format='%Y-%m'),
                   'notes': forms.Textarea(attrs={'rows': 3})}
        labels = {'intake_month': 'Payroll month'}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields['intake_month'].input_formats = ['%Y-%m', '%Y-%m-%d']


class PolicyEditForm(forms.ModelForm):
    class Meta:
        model = Policy
        fields = ['policy_number', 'line', 'insurer', 'broker']


class PolicyNumberForm(forms.Form):
    policy_number = forms.CharField(max_length=40, label='Policy #')


class ChangeRequestForm(forms.Form):
    request = forms.CharField(widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'What needs to change? e.g. add a driver, '
                              'new address, cancel effective Jan 5...'}), label='Change needed', max_length=4000)
    urgency = forms.ChoiceField(choices=PolicyChange.URGENCIES, initial=PolicyChange.GREEN, widget=forms.RadioSelect,
                                label='How urgent?')


class UrgencyForm(forms.Form):
    urgency = forms.ChoiceField(choices=PolicyChange.URGENCIES)


class StatementUploadForm(forms.Form):
    month = MonthField(label='Statement month', help_text='The month on the head office statement')
    pdf = forms.FileField(label='Head office statement (PrdRpt PDF)')
    paid_on = forms.DateField(widget=DateInput, required=False, label='Brokers paid on')
    overrides = forms.DecimalField(max_digits=12, decimal_places=2, initial=0, label='Overrides')
    eo_premium = forms.DecimalField(max_digits=12, decimal_places=2, initial=0, label='E&O premium')
    voip = forms.DecimalField(max_digits=12, decimal_places=2, initial=0, label='VOIP expense')
    other_deductions = forms.DecimalField(max_digits=12, decimal_places=2, initial=0, label='Other deductions')
    transfer_total = forms.DecimalField(max_digits=12, decimal_places=2, label='Total transfer',
                                        help_text='From page 1 of the Commission Summary')
    ar_chargebacks = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 4, 'placeholder': 'ACME LTD. | AB123456 | 250.00 | Kevin Parmar'}),
        required=False, label='AR charge-backs',
        help_text='One per line: client | policy # | balance | head office account executive')

    def clean_month(self):
        m = self.cleaned_data['month']
        if Statement.objects.filter(month=m).exists():
            raise forms.ValidationError('%s is already imported.' % m.strftime('%B %Y'))
        return m

    def clean_pdf(self):
        f = self.cleaned_data['pdf']
        if not f.name.lower().endswith('.pdf'):
            raise forms.ValidationError('Upload the PDF.')
        return f


class StatementFiguresForm(forms.ModelForm):
    class Meta:
        model = Statement
        fields = ['paid_on', 'overrides', 'eo_premium', 'voip', 'other_deductions', 'transfer_total']
        widgets = {'paid_on': DateInput}


class AssignForm(forms.Form):
    broker = forms.ModelChoiceField(queryset=Broker.objects.all())
    note = forms.CharField(max_length=200, required=False)


class AdjustmentForm(forms.ModelForm):
    class Meta:
        model = Adjustment
        fields = ['broker', 'kind', 'amount', 'description']


class ChargebackForm(forms.Form):
    text = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), label='AR charge-backs',
                           help_text='One per line: client | policy # | balance | head office account executive')


class BrokerForm(forms.ModelForm):
    class Meta:
        model = Broker
        fields = ['name', 'role', 'email', 'ho_producer_name', 'aliases', 'active', 'left_on']
        widgets = {'aliases': forms.Textarea(attrs={'rows': 3}), 'left_on': DateInput}


class RateForm(forms.ModelForm):
    rate_pct = forms.DecimalField(max_digits=6, decimal_places=2, min_value=0, max_value=100, label='Rate (%)')
    field_order = ['rate_pct', 'effective_from', 'source', 'note']

    class Meta:
        model = Rate
        fields = ['effective_from', 'source', 'note']
        widgets = {'effective_from': DateInput}


class InviteForm(forms.Form):
    email = forms.EmailField()
    role = forms.ChoiceField(choices=[('broker', 'Broker'), ('staff', 'Office staff'), ('owner', 'Owner')])
    broker = forms.ModelChoiceField(queryset=Broker.objects.exclude(role=Broker.HOUSE), required=False,
                                    help_text='For a broker login: which broker they are')

    def clean(self):
        c = super().clean()
        if c.get('role') == 'broker' and not c.get('broker'):
            self.add_error('broker', 'Pick the broker this login belongs to.')
        return c
