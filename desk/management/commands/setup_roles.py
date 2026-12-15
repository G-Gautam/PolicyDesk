from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from desk.roles import OWNERS, STAFF


class Command(BaseCommand):
    help = 'Create the Owners and Office staff groups (safe to run again).'

    def handle(self, *a, **o):
        for g in (OWNERS, STAFF):
            Group.objects.get_or_create(name=g)
        self.stdout.write('Groups ready: %s, %s' % (OWNERS, STAFF))
