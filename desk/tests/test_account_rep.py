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
