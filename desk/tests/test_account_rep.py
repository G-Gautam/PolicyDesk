"""Account exec and account rep, the home page name and tiles, the Policies page filters and the customer # badge.
Made-up data only."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from desk import payroll_io
from desk.models import Broker, PolicyTerm, Rate, exec_and_rep
from desk.roles import ACCOUNTING, OWNERS, STAFF
from desk.tests.helpers import user, world


class AccountRepTests(TestCase):
    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])
        self.staff = user('staff@x.com', STAFF)
        self.bob = user('bob@x.com', broker=self.w['bob'])
        self.deepa = user('deepa@x.com', OWNERS)
        self.deepa.groups.add(Group.objects.get_or_create(name=ACCOUNTING)[0])
        self.deepa.first_name, self.deepa.last_name = 'Deepa', 'Gupta'
        self.deepa.save()
        # Person A (Raj) with parent broker Person B (Olivia)
        self.raj_b = Broker.objects.create(name='Raj Kumar', parent=self.w['olivia'])
        Rate.objects.create(broker=self.raj_b, rate=Decimal('0.50'), effective_from=dt.date(2020, 1, 1))
        self.raj = user('raj@x.com', broker=self.raj_b)

    def add_policy(self, who, **extra):
        self.client.force_login(who)
        data = dict(client_name='Rita Client', customer_number='900111', line='Auto', kind='NBS',
                    term_start='2026-12-03', premium='1200', new_insurer='Gore')
        data.update(extra)
        return self.client.post(reverse('intake_new'), data)

    def test_rule(self):
        self.assertEqual(exec_and_rep(self.raj_b), (self.w['olivia'], self.raj))      # parent: B exec, A rep
        self.assertEqual(exec_and_rep(self.w['bob']), (self.w['bob'], self.deepa))    # no parent: A exec, Deepa rep

    def test_child_broker_adds_a_policy(self):
        self.add_policy(self.raj)
        t = PolicyTerm.objects.get(policy__client__name='Rita Client')
        self.assertEqual((t.broker, t.policy.broker, t.account_rep, t.paid_to), (self.w['olivia'], self.w['olivia'], self.raj, self.raj_b))
        # Raj sees it, opens it and finds it in his list even though Olivia is the account exec
        self.assertContains(self.client.get(reverse('policy_list')), 'Rita Client')
        self.assertEqual(self.client.get(reverse('policy_detail', args=[t.policy_id])).status_code, 200)
        # Olivia (the parent) sees it too; Bob doesn't
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('policy_detail', args=[t.policy_id])).status_code, 200)
        self.client.force_login(self.bob)
        self.assertNotEqual(self.client.get(reverse('policy_detail', args=[t.policy_id])).status_code, 200)
        # the queue shows both
        self.client.force_login(self.staff)
        q = self.client.get(reverse('upload_queue')).content.decode()
        self.assertIn('Raj Kumar', q)
        self.assertIn('Olivia Owner', q)
        self.assertIn('#900111', q)
        # accounting's file says who is paid
        row = next(x for x in payroll_io.export_policies()['terms'] if x['id'] == t.id)
        self.assertEqual((row['account_exec'], row['account_rep'], row['paid_to'], row['customer_number']),
                         ('Olivia Owner', 'Raj Kumar', 'Raj Kumar', '900111'))

    def test_broker_without_parent_gets_deepa_as_rep(self):
        self.add_policy(self.bob)
        t = PolicyTerm.objects.get(policy__client__name='Rita Client')
        self.assertEqual((t.broker, t.account_rep, t.paid_to), (self.w['bob'], self.deepa, self.w['bob']))
        row = next(x for x in payroll_io.export_policies()['terms'] if x['id'] == t.id)
        self.assertEqual((row['account_exec'], row['account_rep'], row['paid_to']), ('Bob Broker', 'Deepa Gupta', 'Bob Broker'))

    def test_owner_adding_for_a_child_broker(self):
        self.add_policy(self.owner, broker=self.raj_b.pk)
        t = PolicyTerm.objects.get(policy__client__name='Rita Client')
        self.assertEqual((t.broker, t.account_rep), (self.w['olivia'], self.raj))

    def test_parent_is_set_on_the_broker_page(self):
        self.client.force_login(self.owner)
        b = self.w['hana']
        r = self.client.post(reverse('broker_edit', args=[b.pk]), {
            'b-name': b.name, 'b-role': b.role, 'b-parent': self.w['olivia'].pk, 'b-email': '', 'b-ho_producer_name': '',
            'b-aliases': '', 'b-active': 'on', 'b-left_on': ''})
        self.assertIn(r.status_code, (200, 302))
        b.refresh_from_db()
        self.assertEqual(b.parent, self.w['olivia'])


class HomeAndListTests(TestCase):
    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])
        self.bob = user('bob@x.com', broker=self.w['bob'])

    def test_hello_has_their_name(self):
        self.client.force_login(self.bob)
        self.assertContains(self.client.get(reverse('home')), 'Hello, Bob')
        self.bob.first_name = 'Robert'
        self.bob.save()
        self.assertContains(self.client.get(reverse('home')), 'Hello, Robert')

    def test_admin_tiles_have_the_new_names(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('home')).content.decode()
        for label in ('Policies submitted for upload', 'Policies with submitted PCH', 'Policies pending follow up',
                      'Renewals coming up', 'Policies pending commission'):
            self.assertIn(label, page)

    def test_policies_page_has_no_colour_key_and_one_upload_filter(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('policy_list')).content.decode()
        self.assertNotIn('Colour key', page)
        self.assertNotIn('<option value="submitted"', page)
        self.assertNotIn('<option value="processing"', page)
        self.assertIn('<option value="queue"', page)
        self.assertIn('Customer #', page)


class PeopleTests(TestCase):
    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])
        self.staff = user('staff@x.com', STAFF)
        self.bob = user('bob@x.com', broker=self.w['bob'])

    def test_every_role_is_shown_and_can_be_set_together(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('people'), dict(email='deepa@x.com', full_name='Deepa Gupta', roles=['owner', 'accounting']))
        deepa = User.objects.get(username='deepa@x.com')
        self.assertEqual(sorted(g.name for g in deepa.groups.all()), ['Accounting', 'Owners'])
        html = self.client.get(reverse('people')).content.decode()
        self.assertIn('Deepa Gupta', html)
        for role in ('Owner', 'Accounting', 'Office staff', 'Broker'):
            self.assertIn('>%s</span>' % role, html)
        # edit: name, email and roles together
        self.client.post(reverse('person_role', args=[self.staff.pk]),
                         dict(full_name='Sam Staff', email='sam@x.com', roles=['staff', 'accounting']))
        self.staff.refresh_from_db()
        self.assertEqual((self.staff.get_full_name(), self.staff.username, self.staff.email), ('Sam Staff', 'sam@x.com', 'sam@x.com'))
        self.assertEqual(sorted(g.name for g in self.staff.groups.all()), ['Accounting', 'Office staff'])

    def test_archive_restore_and_delete(self):
        self.client.force_login(self.owner)
        self.client.post(reverse('person_disable', args=[self.bob.pk]))
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.is_active)
        self.assertIn('Archived (1)', self.client.get(reverse('people')).content.decode())
        self.client.post(reverse('person_disable', args=[self.bob.pk]))
        self.bob.refresh_from_db()
        self.assertTrue(self.bob.is_active)
        self.client.post(reverse('person_delete', args=[self.bob.pk]))
        self.assertFalse(User.objects.filter(username='bob@x.com').exists())
        self.w['bob'].refresh_from_db()
        self.assertIsNone(self.w['bob'].user)                       # the broker record stays

    def test_cannot_archive_or_delete_yourself_or_the_last_owner(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('person_delete', args=[self.owner.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('person_disable', args=[self.owner.pk])).status_code, 403)
        admin = User.objects.create_superuser('admin@x.com', 'admin@x.com', 'pw-123456789')
        self.assertEqual(self.client.post(reverse('person_delete', args=[admin.pk])).status_code, 403)   # owners can't touch admins
        admin.delete()
        other = user('o2@x.com', OWNERS)
        self.client.force_login(other)
        self.client.post(reverse('person_disable', args=[self.owner.pk]))   # fine: another owner remains
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_active)
        self.client.force_login(user('o3@x.com'))
        self.assertEqual(self.client.post(reverse('person_delete', args=[other.pk])).status_code, 403)    # not an owner

    def test_admin_manages_owners(self):
        admin = User.objects.create_superuser('admin@x.com', 'admin@x.com', 'pw-123456789')
        self.client.force_login(admin)
        self.client.post(reverse('person_role', args=[self.owner.pk]), dict(email='owner@x.com', roles=['owner', 'accounting']))
        self.assertEqual(sorted(g.name for g in self.owner.groups.all()), ['Accounting', 'Owners'])
        self.client.post(reverse('person_delete', args=[self.owner.pk]))    # admin still counts as an owner
        self.assertFalse(User.objects.filter(username='owner@x.com').exists())


class BookVisibilityTests(TestCase):
    """Home and Policies: the account exec sees a policy only when the account rep isn't another broker."""

    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])
        self.bob = user('bob@x.com', broker=self.w['bob'])                     # Bob: parent broker of Kim
        self.deepa = user('deepa@x.com', OWNERS)
        self.deepa.first_name, self.deepa.last_name = 'Deepa', 'Gupta'
        self.deepa.save()
        self.kim_b = Broker.objects.create(name='Kim Kaur', parent=self.w['bob'])
        Rate.objects.create(broker=self.kim_b, rate=Decimal('0.50'), effective_from=dt.date(2020, 1, 1))
        self.kim = user('kim@x.com', broker=self.kim_b)
        self.raj_b = Broker.objects.create(name='Raj Kumar', parent=self.w['olivia'])  # Olivia (owner) is Raj's parent
        self.raj = user('raj@x.com', broker=self.raj_b)

    def add(self, who, name):
        self.client.force_login(who)
        self.client.post(reverse('intake_new'), dict(client_name=name, line='Auto', kind='NBS', term_start='2026-12-03',
                                                     premium='1000', new_insurer='Gore'))
        return PolicyTerm.objects.get(policy__client__name=name)

    def test_exec_does_not_see_policies_a_child_broker_wrote(self):
        kims = self.add(self.kim, 'Kim Client')
        bobs = self.add(self.bob, 'Bob Client')
        self.assertEqual((kims.broker, kims.account_rep), (self.w['bob'], self.kim))
        self.assertEqual((bobs.broker, bobs.account_rep), (self.w['bob'], self.deepa))
        # Kim (the rep) sees hers
        self.client.force_login(self.kim)
        self.assertIn('Kim Client', self.client.get(reverse('policy_list')).content.decode())
        self.assertIn('Kim Client', self.client.get(reverse('home')).content.decode())
        # Bob (the exec) sees his own (Deepa is the rep) but not Kim's
        self.client.force_login(self.bob)
        listing = self.client.get(reverse('policy_list')).content.decode()
        home = self.client.get(reverse('home')).content.decode()
        self.assertIn('Bob Client', listing)
        self.assertIn('Bob Client', home)
        self.assertNotIn('Kim Client', listing)
        self.assertNotIn('Kim Client', home)
        self.assertIn('Jane Doe', listing)                                   # older policies with no rep still show

    def test_exec_home_hides_child_pch_and_follow_ups(self):
        kims = self.add(self.kim, 'Kim Client')
        PolicyTerm.objects.filter(pk=kims.pk).update(status=PolicyTerm.FOLLOW_UP)
        self.client.force_login(self.bob)
        self.assertNotIn('Kim Client', self.client.get(reverse('home')).content.decode())
        self.client.force_login(self.kim)
        self.assertIn('Follow-up complete', self.client.get(reverse('home')).content.decode())

    def test_owner_still_sees_everything_on_the_policies_page(self):
        raj = self.add(self.raj, 'Raj Client')
        self.assertEqual(raj.broker, self.w['olivia'])
        self.client.force_login(self.owner)
        self.assertIn('Raj Client', self.client.get(reverse('policy_list')).content.decode())   # all policies
        home = self.client.get(reverse('home')).content.decode()
        own_book = home.split('Your own book')[1] if 'Your own book' in home else home
        self.assertNotIn('Raj Client', own_book)                                              # not in her own book
