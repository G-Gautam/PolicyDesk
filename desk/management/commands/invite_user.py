"""Create a login and email a link to set the password.

    python manage.py invite_user kevin@example.com --owner --name "Kevin Parmar"
    python manage.py invite_user staff@example.com --staff
    python manage.py invite_user gurpreet@example.com --broker Gurpreet"""
from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand, CommandError

from desk.invites import send_invite
from desk.models import Broker
from desk.roles import OWNERS, STAFF


class Command(BaseCommand):
    help = 'Create a user (owner, office staff or broker) and email them a set-password link.'

    def add_arguments(self, p):
        p.add_argument('email')
        p.add_argument('--owner', action='store_true')
        p.add_argument('--staff', action='store_true')
        p.add_argument('--broker', help="Broker's name in the app")
        p.add_argument('--name', default='')
        p.add_argument('--base-url', default='', help='e.g. https://desk.example.com (for the link)')

    def handle(self, email, owner, staff, broker, name, base_url, **o):
        if not (owner or staff or broker):
            raise CommandError('Say --owner, --staff or --broker NAME')
        u, made = User.objects.get_or_create(username=email.lower(), defaults=dict(email=email.lower()))
        if name:
            first, _, last = name.partition(' ')
            u.first_name, u.last_name = first, last
        if made:
            u.set_unusable_password()
        u.save()
        if owner:
            u.groups.add(Group.objects.get_or_create(name=OWNERS)[0])
        if staff:
            u.groups.add(Group.objects.get_or_create(name=STAFF)[0])
        if broker:
            b = Broker.objects.filter(name__iexact=broker).first()
            if not b:
                raise CommandError('No broker named %s' % broker)
            b.user, b.email = u, email.lower()
            b.save(update_fields=['user', 'email'])
        link = send_invite(u, base_url)
        self.stdout.write('Invited %s. Set-password link (also emailed): %s' % (email, link))
