import datetime as dt

from django.test import TestCase
from django.urls import reverse

from desk import services
from desk.models import PolicyTerm, Statement
from desk.roles import OWNERS, STAFF
from desk.tests.helpers import statement_rows, user, world


class RoleTests(TestCase):
    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])
        self.staff = user('staff@x.com', STAFF)
        self.bob = user('bob@x.com', broker=self.w['bob'])
        self.hana = user('hana@x.com', broker=self.w['hana'])
        self.s = Statement.objects.create(month=dt.date(2026, 11, 1), pdf='x.pdf', parsed=statement_rows())
        services.run_matching(self.s)

    def get(self, who, name, *args, **kw):
        self.client.force_login(who)
        return self.client.get(reverse(name, args=args), kw)

    def test_signed_out_goes_to_login(self):
        r = self.client.get(reverse('home'))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse('login'), r['Location'])

    def test_every_page_loads_for_the_owner(self):
        t = self.w['terms']['bob_nov']
        for name, args in [('home', ()), ('policy_list', ()), ('intake_new', ()), ('term_detail', (t.pk,)),
                           ('term_edit', (t.pk,)), ('upload_queue', ()), ('renewals', ()), ('statement_list', ()),
                           ('statement_upload', ()), ('statement_detail', (self.s.pk,)), ('statement_lines', (self.s.pk,)),
                           ('statement_exceptions', (self.s.pk,)), ('broker_list', ()), ('broker_edit', (self.w['bob'].pk,)),
                           ('broker_new', ()), ('people', ()), ('audit_log', ()), ('my_statements', ())]:
            r = self.get(self.owner, name, *args)
            self.assertEqual(r.status_code, 200, name)

    def test_staff_cannot_approve_or_set_rates(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse('statement_detail', args=[self.s.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse('statement_approve', args=[self.s.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('broker_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('statement_upload')).status_code, 403)

    def test_broker_sees_only_their_own(self):
        self.client.force_login(self.bob)
        r = self.client.get(reverse('policy_list'))
        names = {t.policy.client.name for t in r.context['page'].object_list}
        self.assertIn('Jane Doe', names)
        self.assertNotIn('Lee Park', names)
        self.assertEqual(self.client.get(reverse('term_detail', args=[self.w['terms']['hana_nov'].pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('statement_detail', args=[self.s.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('upload_queue')).status_code, 403)

    def test_broker_statement_only_after_approval_and_only_their_own(self):
        services.approve(self.s, self.owner)
        bob_bs = self.s.broker_statements.get(broker=self.w['bob'])
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse('broker_statement_pdf', args=[bob_bs.pk])).status_code, 200)
        self.client.force_login(self.hana)
        self.assertEqual(self.client.get(reverse('broker_statement_pdf', args=[bob_bs.pk])).status_code, 404)
        self.client.force_login(self.staff)
        r = self.client.get(reverse('statements_zip', args=[self.s.pk]))
        self.assertEqual(r['Content-Type'], 'application/zip')
        self.assertEqual(self.client.post(reverse('statement_email', args=[self.s.pk])).status_code, 403)

    def test_email_statements(self):
        from django.core import mail
        services.approve(self.s, self.owner)
        self.w['bob'].email = 'bob@x.com'
        self.w['bob'].save()
        self.client.force_login(self.owner)
        self.client.post(reverse('statement_email', args=[self.s.pk]))
        to = sorted(m.to[0] for m in mail.outbox)
        self.assertIn('bob@x.com', to)              # broker email on the record
        self.assertIn('hana@x.com', to)             # falls back to their login's email
        self.assertTrue(all(m.attachments[0][2] == 'application/pdf' for m in mail.outbox))

    def test_intake_to_issued(self):
        self.client.force_login(self.bob)
        r = self.client.post(reverse('intake_new'), dict(
            client_name='New Person', line='Home', kind='NBS', term_start='2026-12-03', premium='800', new_insurer='Gore'))
        t = PolicyTerm.objects.get(policy__client__name='New Person')
        self.assertEqual((t.broker, t.status, t.intake_month), (self.w['bob'], 'submitted', dt.date(2026, 12, 1)))
        # a broker can't mark it uploaded
        self.assertEqual(self.client.post(reverse('term_action', args=[t.pk, 'uploaded'])).status_code, 403)
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'uploaded']))
        self.client.post(reverse('term_action', args=[t.pk, 'issued']), dict(policy_number='G-123'))
        t.refresh_from_db()
        self.assertEqual((t.status, t.policy.policy_number), ('issued', 'G-123'))

    def test_broker_cannot_submit_for_someone_else(self):
        self.client.force_login(self.bob)
        self.client.post(reverse('intake_new'), dict(
            broker=self.w['hana'].pk, client_name='Sneaky', line='Auto', kind='NBS', term_start='2026-12-03'))
        self.assertEqual(PolicyTerm.objects.get(policy__client__name='Sneaky').broker, self.w['bob'])

    def test_renewals_page_creates_expected_terms(self):
        self.client.force_login(self.staff)
        r = self.client.post(reverse('renewals') + '?month=2026-11')
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PolicyTerm.objects.filter(status='expected', renewal_of=self.w['terms']['bob_last_year']).exists())
