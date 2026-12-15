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


STATUS_TONE = {'submitted': 'warn', 'uploaded': 'info', 'issued': 'info', 'expected': 'muted', 'paid': 'ok',
               'lost': 'bad', 'cancelled': 'bad', 'approved': 'ok', 'imported': 'warn'}
BUCKET_TONE = {'A': 'ok', 'A0': 'muted', 'B': 'info', 'C': 'warn', 'D': 'bad', 'M': 'info'}


@register.simple_tag
def status_pill(term):
    return format_html('<span class="pill pill-{}">{}</span>', STATUS_TONE.get(term.status, 'muted'), term.get_status_display())


@register.simple_tag
def bucket_pill(code, label=''):
    return format_html('<span class="pill pill-{}" title="{}">{}</span>', BUCKET_TONE.get(code, 'muted'), label, code or '-')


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
