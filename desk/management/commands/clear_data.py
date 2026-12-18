"""Delete every policy, client, broker, rate, insurer, payroll month, statement, change request and history entry.
Login accounts (and their roles) are kept so people can still sign in.

    python manage.py clear_data --yes"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from desk.models import (AuditEvent, Broker, BrokerStatement, Client, Insurer, Policy, PolicyChange, PolicyTerm, Rate,
                         Statement, StoredFile)


class Command(BaseCommand):
    help = 'Delete all data except login accounts. Needs --yes.'

    def add_arguments(self, parser):
        parser.add_argument('--yes', action='store_true', help='Really delete everything')

    def handle(self, yes=False, **o):
        if not yes:
            raise CommandError('This deletes all policies, clients, brokers and payroll data. Run it again with --yes.')
        counts = []
        with transaction.atomic():
            for m in (AuditEvent, PolicyChange, BrokerStatement, Statement, PolicyTerm, Policy, Client, Rate, Insurer,
                      Broker, StoredFile):
                n = m.objects.count()
                if m is Broker:
                    Broker.objects.update(parent=None)
                m.objects.all().delete()
                counts.append('%s %d' % (m._meta.verbose_name_plural, n))
        self.stdout.write(self.style.SUCCESS('Deleted: ' + ', '.join(counts)))
        self.stdout.write('Login accounts were kept.')
