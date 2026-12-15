"""Import and match one head office statement from the command line (the web page does the same).

    python manage.py import_statement 1201_1126.Orangeville.PrdRpt.pdf --month 2026-11 --paid-on 2026-12-14 \\
        --overrides 6233.36 --eo 3027.13 --voip 85.71 --transfer 112989.98"""
import datetime as dt
import os
from decimal import Decimal

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from desk import services
from desk.models import Statement


class Command(BaseCommand):
    help = 'Import a head office commission statement (PrdRpt PDF) and match it.'

    def add_arguments(self, p):
        p.add_argument('pdf')
        p.add_argument('--month', required=True, help='YYYY-MM')
        p.add_argument('--paid-on')
        for f in ('overrides', 'eo', 'voip', 'other', 'transfer'):
            p.add_argument('--' + f, default='0')
        p.add_argument('--ar', default='', help='File with AR charge-backs: client | policy # | balance | account executive')

    def handle(self, pdf, month, paid_on, overrides, eo, voip, other, transfer, ar, **o):
        m = dt.date.fromisoformat(month + '-01')
        if Statement.objects.filter(month=m).exists():
            raise CommandError('%s is already imported' % m.strftime('%B %Y'))
        rows = services.parse_statement_pdf(pdf)
        s = Statement(month=m, paid_on=dt.date.fromisoformat(paid_on) if paid_on else None, overrides=Decimal(overrides),
                      eo_premium=Decimal(eo), voip=Decimal(voip), other_deductions=Decimal(other),
                      transfer_total=Decimal(transfer), parsed=rows)
        s.pdf.save(os.path.basename(pdf), File(open(pdf, 'rb')), save=True)
        services.run_matching(s)
        if ar:
            added, problems = services.add_ar_chargebacks(s, open(ar).read(), None)
            for p in problems:
                self.stderr.write(p)
        r = services.reconciliation(s)
        self.stdout.write('%s: %s | commission %s | broker pay %s | house %s | held %s | transfer check %s' % (
            s.label, services.summary_text(s), r['commission'], r['broker_pay'], r['house_keep'], r['held'],
            'ok' if r['transfer_ok'] else 'expected %s, entered %s' % (r['expected_transfer'], r['transfer'])))
