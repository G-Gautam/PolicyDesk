import datetime as dt

from django.core.management.base import BaseCommand

from desk import services


class Command(BaseCommand):
    help = 'Create "renewal expected" terms for policies renewing in a month (default: next month).'

    def add_arguments(self, p):
        p.add_argument('--month', help='YYYY-MM')

    def handle(self, month, **o):
        if month:
            m = dt.date.fromisoformat(month + '-01')
        else:
            m = services.add_months(dt.date.today().replace(day=1), 1)
        made = services.create_expected_renewals(m)
        self.stdout.write('%d renewals expected in %s' % (len(made), m.strftime('%B %Y')))
