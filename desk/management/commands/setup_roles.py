from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from desk.roles import ACCOUNTING, OWNERS, STAFF


class Command(BaseCommand):
    help = 'Create the Owners, Office staff and Accounting groups (safe to run again).'

    def handle(self, *a, **o):
        for g in (OWNERS, STAFF, ACCOUNTING):
            Group.objects.get_or_create(name=g)
        self.stdout.write('Groups ready: %s, %s, %s' % (OWNERS, STAFF, ACCOUNTING))
