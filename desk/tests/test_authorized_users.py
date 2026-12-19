"""Authorized users: someone added to a person's profile works as them (broker view, no statements or pay).
Made-up data only."""
import datetime as dt

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from desk.models import AuditEvent, AuthorizedUser, BrokerStatement, PolicyChange, PolicyTerm, Statement
from desk.roles import OWNERS, STAFF
from desk.tests.helpers import user, world


class AuthorizedUserTests(TestCase):
    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])     # Olivia: owner and broker
        self.staff = user('staff@x.com', STAFF)
        self.bob = user('bob@x.com', broker=self.w['bob'])
        self.hana = user('hana@x.com', broker=self.w['hana'])
        self.sam = user('sam@x.com')                                   # Sam: a login with no role of his own

    def authorize(self, profile, who):
        self.client.force_login(self.owner)
        self.client.post(reverse('person_auth_add', args=[profile.pk]), dict(user=who.pk))
        return AuthorizedUser.objects.get(profile=profile, user=who)

    def work_as(self, who, profile):
        self.client.force_login(who)
        return self.client.post(reverse('switch_profile'), dict(profile=profile.pk))

    def test_owner_adds_and_removes_authorized_users(self):
        self.authorize(self.bob, self.sam)
        self.authorize(self.bob, self.hana)                           # several per profile
        page = self.client.get(reverse('person_role', args=[self.bob.pk])).content.decode()
        self.assertIn('Authorized users', page)
        self.assertIn('sam@x.com', page)
        people = self.client.get(reverse('people')).content.decode()
        self.assertIn('Hana Ho, Sam', people)
        a = AuthorizedUser.objects.get(profile=self.bob, user=self.sam)
        self.client.post(reverse('person_auth_remove', args=[self.bob.pk, a.pk]))
        self.assertFalse(AuthorizedUser.objects.filter(pk=a.pk).exists())
        # only owners manage them
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse('person_auth_add', args=[self.bob.pk]), dict(user=self.staff.pk)).status_code, 403)
        # a person without a broker profile can't have authorized users
        self.client.force_login(self.owner)
        self.client.post(reverse('person_auth_add', args=[self.staff.pk]), dict(user=self.sam.pk))
        self.assertFalse(AuthorizedUser.objects.filter(profile=self.staff).exists())

    def test_working_as_someone_gives_their_broker_view(self):
        self.authorize(self.bob, self.sam)
        self.assertEqual(self.work_as(self.sam, self.bob).status_code, 302)
        home = self.client.get(reverse('home')).content.decode()
        self.assertIn('Working as <b>Bob Broker</b>', home)
        self.assertIn('Jane Doe', home)                                  # Bob's policies
        listing = self.client.get(reverse('policy_list')).content.decode()
        self.assertIn('Jane Doe', listing)
        self.assertNotIn('Lee Park', listing)                            # Hana's
        t = self.w['terms']['bob_nov']
        self.assertEqual(self.client.get(reverse('policy_detail', args=[t.policy_id])).status_code, 200)
        hana_t = self.w['terms']['hana_nov']
        self.assertEqual(self.client.get(reverse('policy_detail', args=[hana_t.policy_id])).status_code, 403)
        # switch back: Sam is himself again (no role, so nothing)
        self.client.post(reverse('switch_profile'), dict(profile=''))
        self.assertNotIn('Working as', self.client.get(reverse('home')).content.decode())
        self.assertEqual(self.client.get(reverse('policy_detail', args=[t.policy_id])).status_code, 403)

    def test_adds_policies_pch_and_follow_ups_as_them(self):
        self.authorize(self.bob, self.sam)
        self.work_as(self.sam, self.bob)
        self.client.post(reverse('intake_new'), dict(client_name='New Via Sam', customer_number='700100', line='Auto', kind='NBS',
                                                     term_start='2026-12-03', premium='900', new_insurer='Gore', broker=self.w['hana'].pk))
        t = PolicyTerm.objects.get(policy__client__name='New Via Sam')
        self.assertEqual((t.broker, t.submitted_by), (self.w['bob'], self.sam))      # Bob's, even if another broker is posted
        e = AuditEvent.objects.filter(action='Added for upload').latest('id')
        self.assertEqual(e.user, self.sam)
        self.assertIn('working as Bob Broker', e.detail)
        # a PCH on Bob's uploaded policy
        up = self.w['terms']['bob_nov']
        self.client.post(reverse('change_new', args=[up.pk]), dict(request='Add a driver', urgency='green'))
        c = PolicyChange.objects.get(request='Add a driver')
        self.assertEqual(c.requested_by, self.sam)
        # complete a follow-up on Bob's policy
        PolicyTerm.objects.filter(pk=up.pk).update(status=PolicyTerm.FOLLOW_UP)
        self.client.post(reverse('term_action', args=[up.pk, 'followup']))
        up.refresh_from_db()
        self.assertEqual((up.status, up.followed_up_by), (PolicyTerm.PENDING_PAYMENT, self.sam))

    def test_no_statements_or_pay_while_working_as_them(self):
        s = Statement.objects.create(month=dt.date(2026, 11, 1), status=Statement.APPROVED)
        bs = BrokerStatement.objects.create(statement=s, broker=self.w['bob'], total=100, pdf='broker_statements/bob.pdf')
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse('my_statements')).status_code, 200)
        self.authorize(self.bob, self.sam)
        self.work_as(self.sam, self.bob)
        self.assertEqual(self.client.get(reverse('my_statements')).status_code, 404)
        self.assertNotEqual(self.client.get(reverse('broker_statement_pdf', args=[bs.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('payroll')).status_code, 403)
        self.assertNotIn('My statements', self.client.get(reverse('home')).content.decode())
        t = self.w['terms']['bob_nov']
        self.assertNotIn('Commission rate', self.client.get(reverse('policy_detail', args=[t.policy_id])).content.decode())

    def test_least_privilege_owner_profile_gives_only_broker_view(self):
        self.authorize(self.owner, self.staff)                          # staff works as Olivia (owner + broker)
        self.work_as(self.staff, self.owner)
        for name in ('people', 'broker_list', 'audit_log', 'upload_queue', 'pch_queue', 'payroll_totals', 'payroll'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)
        listing = self.client.get(reverse('policy_list')).content.decode()
        self.assertIn('Acme Ltd', listing)                              # Olivia's own book
        self.assertNotIn('Jane Doe', listing)                           # not everyone's
        nav = self.client.get(reverse('home')).content.decode().split('<nav')[1].split('</nav>')[0]
        self.assertNotIn(reverse('people'), nav)
        self.assertNotIn(reverse('upload_queue'), nav)
        # switching back gives staff their own queues again
        self.client.post(reverse('switch_profile'), dict(profile=''))
        self.assertEqual(self.client.get(reverse('upload_queue')).status_code, 200)

    def test_an_owner_working_as_a_broker_loses_owner_pages(self):
        self.authorize(self.bob, self.owner)
        self.work_as(self.owner, self.bob)
        self.assertEqual(self.client.get(reverse('people')).status_code, 403)
        self.assertEqual(self.client.post(reverse('person_auth_add', args=[self.bob.pk]), dict(user=self.sam.pk)).status_code, 403)

    def test_one_way_and_only_when_authorized(self):
        self.authorize(self.bob, self.sam)
        self.assertEqual(self.work_as(self.sam, self.hana).status_code, 403)    # Sam isn't on Hana's profile
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse('switch_profile'), dict(profile=self.sam.pk)).status_code, 403)   # Bob can't be Sam
        # removing the authorization ends it straight away
        self.work_as(self.sam, self.bob)
        AuthorizedUser.objects.filter(profile=self.bob, user=self.sam).delete()
        self.assertNotIn('Working as', self.client.get(reverse('home')).content.decode())
        self.assertEqual(self.client.get(reverse('policy_list')).status_code, 403)
        # archiving the profile ends it too
        self.authorize(self.bob, self.sam)
        self.work_as(self.sam, self.bob)
        User.objects.filter(pk=self.bob.pk).update(is_active=False)
        self.assertNotIn('Working as', self.client.get(reverse('home')).content.decode())

    def test_switcher_lists_only_my_profiles(self):
        self.authorize(self.bob, self.sam)
        self.client.force_login(self.sam)
        header = self.client.get(reverse('home')).content.decode().split('</header>')[0]
        self.assertIn('Bob Broker', header)
        self.assertNotIn('Hana Ho', header)
        self.client.force_login(self.hana)
        self.assertNotIn('name="profile"', self.client.get(reverse('home')).content.decode())
