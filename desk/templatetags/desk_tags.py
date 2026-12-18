from decimal import Decimal

from django import template
from django.utils.html import format_html

register = template.Library()


@register.filter
def money(x):
    if x is None or x == '':
        return ''
    x = Decimal(str(x))
    s = '{:,.2f}'.format(abs(x))
    return ('-$' if x < 0 else '$') + s


@register.filter
def pct(x):
    if x is None or x == '':
        return ''
    s = ('%.2f' % (float(x) * 100)).rstrip('0').rstrip('.')
    return s + '%'


# Colours follow the AR sheet: a Paid row is green (#b7e1cd), unpaid is white; red and yellow are the same sheet's
# conditional-format colours. See app.css.
# Pending follow-up is orange; pending payment is blue; settled is the sheet's paid green. A PCH uses the same colours.
STATUS_TONE = {'submitted': 'wait', 'processing': 'proc', 'followup': 'fol', 'uploaded': 'up', 'payment': 'up',
               'expected': 'exp', 'paid': 'paid', 'settled': 'paid', 'lost': 'lost', 'cancelled': 'lost',
               'approved': 'paid', 'imported': 'proc', 'done': 'paid'}
BUCKET_TONE = {'A': 'paid', 'A0': 'exp', 'B': 'added', 'C': 'pch', 'D': 'wait', 'M': 'proc'}


@register.simple_tag
def cust(client, big=False):
    """The client's customer # as a badge: it's what staff and brokers look up in SIG."""
    n = getattr(client, 'customer_number', '') or ''
    if not n:
        return format_html('<span class="cust none">{}</span>', 'no customer #')
    return format_html('<span class="cust{}">#{}</span>', ' big' if big else '', n)


@register.simple_tag
def status_pill(term):
    return format_html('<span class="pill st-{}">{}</span>', STATUS_TONE.get(term.status, 'exp'), term.get_status_display())


@register.simple_tag
def change_pill(change):
    return format_html('<span class="pill st-{}">{}</span>', STATUS_TONE.get(change.status, 'exp'), change.get_status_display())


@register.simple_tag
def urgency_pill(change):
    return format_html('<span class="urg urg-{}" title="Urgency"><i></i>{}</span>', change.urgency, change.urgency_word)


@register.simple_tag
def pch_tag():
    return format_html('<span class="pill st-pch">PCH</span>')


@register.filter
def tot(statement, key):
    """A figure from an uploaded payroll month's totals: {{ s|tot:'commission'|money }}."""
    return statement.total(key)


@register.filter
def lines_text(statement):
    """'431 Paid · 40 Added · 733 PCH · 8 Held' from the uploaded totals."""
    c = (statement.totals or {}).get('lines') or {}
    order = ['Paid', 'Reversed', 'Added', 'PCH', 'Held', 'Assigned']
    return ' · '.join('%s %s' % (c[k], k) for k in order if c.get(k))


@register.filter
def row_status(status):
    """CSS class that tints a whole table row like the AR sheet does."""
    return 'row-' + STATUS_TONE.get(status, 'exp')


@register.filter
def row_bucket(code):
    return 'row-' + BUCKET_TONE.get(code, 'exp')


@register.filter
def ago(when):
    """'3 h' / '2 d' since a moment; red-flag styling is done in the template."""
    from django.utils import timezone
    if not when:
        return ''
    secs = (timezone.now() - when).total_seconds()
    if secs < 3600:
        return '%d min' % max(1, secs // 60)
    if secs < 86400:
        return '%d h' % (secs // 3600)
    return '%d d' % (secs // 86400)


@register.filter
def old(when):
    """True when something has waited more than a day."""
    from django.utils import timezone
    return bool(when) and (timezone.now() - when).total_seconds() > 86400


@register.filter
def older(when, days):
    """True when something has waited more than `days` days: {% if t.uploaded_at|older:2 %}."""
    from django.utils import timezone
    return bool(when) and (timezone.now() - when).total_seconds() > 86400 * int(days)


@register.filter
def who(user, empty='—'):
    """A person's name for display, or `empty` when nobody is recorded (e.g. work done before the app tracked it)."""
    if not user:
        return empty
    from ..models import display_name
    return display_name(user) or user.username


@register.filter
def neg(x):
    try:
        return Decimal(str(x)) < 0
    except Exception:
        return False


@register.filter
def get(d, k):
    try:
        return d.get(k)
    except AttributeError:
        return None
