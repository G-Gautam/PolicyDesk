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

    def test_intake_to_uploaded(self):
        """Waiting -> (staff picks up) Processing -> (policy # entered) Uploaded. There is no Issued state."""
        self.client.force_login(self.bob)
        self.client.post(reverse('intake_new'), dict(
            client_name='New Person', line='Home', kind='NBS', term_start='2026-12-03', premium='800', new_insurer='Gore'))
        t = PolicyTerm.objects.get(policy__client__name='New Person')
        self.assertEqual((t.broker, t.status, t.intake_month), (self.w['bob'], 'submitted', dt.date(2026, 12, 1)))
        for act in ('pickup', 'uploaded'):          # a broker can't do the office's work
            self.assertEqual(self.client.post(reverse('term_action', args=[t.pk, act])).status_code, 403)
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'pickup']))
        t.refresh_from_db()
        self.assertEqual((t.status, t.picked_by), ('processing', self.staff))
        self.assertContains(self.client.get(reverse('upload_queue')), 'New Person')
        # marking uploaded needs a policy number
        self.client.post(reverse('term_action', args=[t.pk, 'uploaded']), dict(policy_number=''))
        t.refresh_from_db()
        self.assertEqual(t.status, 'processing')
        self.client.post(reverse('term_action', args=[t.pk, 'uploaded']), dict(policy_number='G-123'))
        t.refresh_from_db()
        self.assertEqual((t.status, t.policy.policy_number, t.uploaded_by), ('uploaded', 'G-123', self.staff))
        self.assertNotIn('issued', [v for v, _ in PolicyTerm.STATUSES])

    def test_put_back_returns_to_waiting(self):
        t = self.w['terms']['bob_pending']
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'pickup']))
        self.client.post(reverse('term_action', args=[t.pk, 'release']))
        t.refresh_from_db()
        self.assertEqual((t.status, t.picked_by), ('submitted', None))

    def test_pch_change_request_flow(self):
        from desk.models import PolicyChange
        t = self.w['terms']['bob_nov']                      # Bob's uploaded policy
        self.client.force_login(self.bob)
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='Add a driver, effective Dec 20.'))
        c = PolicyChange.objects.get()
        self.assertEqual((c.status, c.broker, c.policy), ('submitted', self.w['bob'], t.policy))
        self.assertContains(self.client.get(reverse('term_detail', args=[t.pk])), 'Add a driver')
        # another broker can't ask for a change on Bob's policy, nor touch Bob's request
        self.client.force_login(self.hana)
        self.assertEqual(self.client.post(reverse('change_new', args=[t.pk]), dict(request='x')).status_code, 404)
        self.assertEqual(self.client.post(reverse('change_action', args=[c.pk, 'pickup'])).status_code, 404)
        # Bob can't pick it up or finish it
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse('change_action', args=[c.pk, 'pickup'])).status_code, 403)
        # staff see it in the queue marked PCH, pick it up, finish it
        self.client.force_login(self.staff)
        q = self.client.get(reverse('upload_queue'))
        self.assertContains(q, 'PCH')
        self.assertContains(q, 'Add a driver')
        self.client.post(reverse('change_action', args=[c.pk, 'pickup']))
        c.refresh_from_db()
        self.assertEqual((c.status, c.picked_by), ('processing', self.staff))
        self.client.post(reverse('change_action', args=[c.pk, 'done']), dict(outcome='Confirmed with Aviva'))
        c.refresh_from_db()
        self.assertEqual((c.status, c.done_by, c.outcome), ('done', self.staff, 'Confirmed with Aviva'))
        self.client.force_login(self.bob)
        self.assertContains(self.client.get(reverse('term_detail', args=[t.pk])), 'Confirmed with Aviva')

    def test_pch_withdraw_only_while_waiting(self):
        from desk.models import PolicyChange
        t = self.w['terms']['bob_nov']
        self.client.force_login(self.bob)
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='one'))
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='two'))
        one, two = PolicyChange.objects.order_by('id')
        self.client.post(reverse('change_action', args=[one.pk, 'withdraw']))
        self.assertFalse(PolicyChange.objects.filter(pk=one.pk).exists())
        self.client.force_login(self.staff)
        self.client.post(reverse('change_action', args=[two.pk, 'pickup']))
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse('change_action', args=[two.pk, 'withdraw'])).status_code, 403)

    def test_no_change_request_before_upload_starts(self):
        t = self.w['terms']['bob_pending']                  # still waiting to upload
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse('change_new', args=[t.pk]), dict(request='x')).status_code, 403)

    def test_payroll_outcomes_have_names_not_letters(self):
        self.client.force_login(self.owner)
        for url in (reverse('statement_detail', args=[self.s.pk]), reverse('statement_lines', args=[self.s.pk])):
            html = self.client.get(url).content.decode()
            self.assertIn('Paid', html)
            self.assertNotIn('Pays a term', html)
            self.assertNotRegex(html, r'>A0?<|>[BCDM]<')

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
