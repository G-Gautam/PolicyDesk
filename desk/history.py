"""Turn form edits into readable before -> after rows for the history."""
import datetime as dt
from decimal import Decimal

from django import forms

MONTH_FIELDS = {'intake_month', 'month'}
NOT_MONEY = ('rate', 'pct', 'percent', 'split')


def money(x):
    """$1,234.50, or blank."""
    return '' if x is None else '${:,.2f}'.format(x)


def pct(fraction):
    """0.2 -> '20%', 0.125 -> '12.5%' (never scientific notation like 2E+1)."""
    if fraction is None:
        return ''
    text = '{:f}'.format(Decimal(fraction) * 100)
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text + '%'


def show(field, value, name=''):
    """How a form value reads in the history."""
    if value is None or value == '':
        return ''
    if isinstance(field, forms.ModelChoiceField):
        if hasattr(value, 'pk'):
            return str(value)
        obj = field.queryset.filter(pk=value).first()
        return str(obj) if obj else str(value)
    if isinstance(field, forms.ChoiceField):
        flat = {}
        for k, v in field.choices:
            if isinstance(v, (list, tuple)):
                flat.update(dict(v))
            else:
                flat[k] = v
        return str(flat.get(value, value))
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, dt.datetime):
        return value.strftime('%b %-d, %Y %H:%M')
    if isinstance(value, dt.date):
        return value.strftime('%B %Y') if name in MONTH_FIELDS else value.strftime('%b %-d, %Y')
    if isinstance(value, Decimal):
        return '{:,.2f}'.format(value) if any(w in name for w in NOT_MONEY) else money(value)
    return str(value)


def form_changes(form, prefix=''):
    """(field label, before, after) for every field the person changed. Call before form.save()."""
    out = []
    if form is None:
        return out
    for name in form.changed_data:
        f = form.fields[name]
        label = str(f.label or name.replace('_', ' ').capitalize())
        before = form.initial.get(name, f.initial)
        if callable(before):
            before = before()
        out.append((prefix + label, show(f, before, name), show(f, form.cleaned_data.get(name), name)))
    return out
