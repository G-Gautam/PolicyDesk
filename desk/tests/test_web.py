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
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='Add a driver, effective Dec 20.', urgency='green'))
        c = PolicyChange.objects.get()
        self.assertEqual((c.status, c.broker, c.policy), ('submitted', self.w['bob'], t.policy))
        self.assertContains(self.client.get(reverse('term_detail', args=[t.pk])), 'Add a driver')
        # another broker can't ask for a change on Bob's policy, nor touch Bob's request
        self.client.force_login(self.hana)
        self.assertEqual(self.client.post(reverse('change_new', args=[t.pk]), dict(request='x', urgency='red')).status_code, 404)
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
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='one', urgency='green'))
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='two', urgency='green'))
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
        self.assertEqual(self.client.post(reverse('change_new', args=[t.pk]), dict(request='x', urgency='red')).status_code, 403)

    def test_pages_work_with_history_from_before_pickup_existed(self):
        """Policies uploaded before the queue tracked who picked them up, and changes whose people were deleted,
        must still show (this broke the queue page on real data)."""
        from django.utils import timezone
        from desk.models import PolicyChange
        t = self.w['terms']['bob_nov']
        t.uploaded_at, t.picked_by, t.uploaded_by = timezone.now(), None, None   # recent, nobody recorded
        t.save()
        PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='old one', status='done',
                                    requested_by=None, done_at=timezone.now())
        PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='in progress',
                                    status='processing', requested_by=None)
        self.client.force_login(self.staff)
        for url in (reverse('upload_queue'), reverse('upload_queue') + '?mine=1', reverse('term_detail', args=[t.pk]),
                    reverse('home'), reverse('policy_list')):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse('term_detail', args=[t.pk])).status_code, 200)

    # ---------------------------------------------------------------- PCH urgency

    def _pch(self, who, text, urgency):
        from desk.models import PolicyChange
        self.client.force_login(who)
        self.client.post(reverse('change_new', args=[self.w['terms']['bob_nov'].pk]), dict(request=text, urgency=urgency))
        return PolicyChange.objects.get(request=text)

    def test_pch_urgency_is_saved_and_shown(self):
        c = self._pch(self.bob, 'Add a driver', 'red')
        self.assertEqual((c.urgency, c.urgency_word), ('red', 'Urgent'))
        page = self.client.get(reverse('term_detail', args=[c.term_id])).content.decode()
        self.assertIn('urg-red', page)
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('upload_queue')), 'urg urg-red')

    def test_pch_needs_a_valid_urgency(self):
        from desk.models import PolicyChange
        self.client.force_login(self.bob)
        t = self.w['terms']['bob_nov']
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='no urgency'))
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='bad urgency', urgency='purple'))
        self.assertFalse(PolicyChange.objects.exists())

    def test_queue_lists_red_then_yellow_then_the_rest(self):
        import datetime as dt
        from django.utils import timezone
        from desk.models import PolicyChange
        g = self._pch(self.bob, 'green one', 'green')
        y = self._pch(self.bob, 'yellow one', 'yellow')
        r = self._pch(self.bob, 'red one', 'red')
        old = timezone.now() - dt.timedelta(days=3)          # the oldest is green: urgency still wins
        PolicyChange.objects.filter(pk=g.pk).update(requested_at=old)
        self.client.force_login(self.staff)
        waiting = self.client.get(reverse('upload_queue')).context['waiting']
        kinds = [(row['kind'], getattr(row['o'], 'urgency', None)) for row in waiting]
        changes = [u for k, u in kinds if k == 'change']
        self.assertEqual(changes, ['red', 'yellow', 'green'])
        self.assertEqual(kinds[0], ('change', 'red'))
        self.assertEqual(kinds[1], ('change', 'yellow'))

    def test_change_urgency_later(self):
        from desk.models import AuditEvent
        c = self._pch(self.bob, 'Address change', 'green')
        self.client.post(reverse('change_action', args=[c.pk, 'urgency']), dict(urgency='red'))
        c.refresh_from_db()
        self.assertEqual(c.urgency, 'red')
        e = AuditEvent.objects.filter(object_type='PolicyChange', action='Changed PCH urgency').get()
        self.assertEqual(e.changes, [['Urgency', 'Green · routine', 'Red · urgent']])
        self.client.force_login(self.hana)                   # not her policy
        self.assertEqual(self.client.post(reverse('change_action', args=[c.pk, 'urgency']), dict(urgency='green')).status_code, 404)
        self.client.force_login(self.staff)                  # staff can, until it's done
        self.client.post(reverse('change_action', args=[c.pk, 'done']))
        self.assertEqual(self.client.post(reverse('change_action', args=[c.pk, 'urgency']), dict(urgency='green')).status_code, 403)

    # ---------------------------------------------------------------- history detail

    def test_history_records_what_changed(self):
        from desk.models import AuditEvent
        t = self.w['terms']['bob_pending']
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'pickup']))
        self.client.post(reverse('term_action', args=[t.pk, 'uploaded']), dict(policy_number='Z-777'))
        ev = {e.action: e for e in AuditEvent.objects.filter(object_type='PolicyTerm', object_id=str(t.pk))}
        self.assertEqual(ev['Picked up for upload'].changes, [['Status', 'Waiting to upload', 'Processing upload']])
        up = ev['Marked uploaded']
        self.assertIn(['Status', 'Processing upload', 'Uploaded'], up.changes)
        self.assertIn(['Policy #', '', 'Z-777'], up.changes)
        self.assertIn('Z-777', up.subject)
        self.assertEqual(up.policy, t.policy)
        self.assertEqual(up.user, self.staff)

    def test_history_records_edits_before_and_after(self):
        from desk.models import AuditEvent
        t = self.w['terms']['bob_pending']
        self.client.force_login(self.staff)
        self.client.post(reverse('term_edit', args=[t.pk]), {
            'kind': t.kind, 'term_start': t.term_start.isoformat(), 'premium': '1234.50',
            'intake_month': t.intake_month.strftime('%Y-%m'), 'notes': 'client asked for monthly billing',
            'p-policy_number': t.policy.policy_number, 'p-line': t.policy.line,
            'p-insurer': t.policy.insurer_id or '', 'p-broker': t.policy.broker_id})
        e = AuditEvent.objects.get(action='Edited policy')
        fields = {f: (a, b) for f, a, b in e.changes}
        self.assertEqual(fields['Premium'][1], '$1,234.50')
        self.assertEqual(fields['Notes'][1], 'client asked for monthly billing')
        self.assertNotIn('Line', fields)                      # unchanged fields are left out

    def test_pch_history_shows_on_the_policy_page(self):
        c = self._pch(self.bob, 'Add a trailer to the policy', 'yellow')
        self.client.force_login(self.staff)
        self.client.post(reverse('change_action', args=[c.pk, 'pickup']))
        self.client.post(reverse('change_action', args=[c.pk, 'done']), dict(outcome='Done with insurer'))
        page = self.client.get(reverse('term_detail', args=[c.term_id])).content.decode()
        for text in ('Requested a change (PCH)', 'Add a trailer to the policy', 'Yellow · soon', 'Picked up PCH',
                     'Finished PCH', 'Done with insurer'):
            self.assertIn(text, page)

    def test_withdrawn_request_keeps_its_history(self):
        from desk.models import AuditEvent
        t = self.w['terms']['bob_pending']
        name = t.policy.client.name
        self.client.force_login(self.bob)
        self.client.post(reverse('term_action', args=[t.pk, 'withdraw']))
        e = AuditEvent.objects.get(action='Withdrew upload request')
        self.assertIn(name, e.subject)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('audit_log')), 'Withdrew upload request')

    def test_activity_page_search_and_old_entries(self):
        from desk.models import AuditEvent, audit
        audit(self.staff, 'pickup', self.w['terms']['bob_nov'])          # an entry in the old short form
        self.client.force_login(self.owner)
        page = self.client.get(reverse('audit_log')).content.decode()
        self.assertIn('Picked up for upload', page)
        name = self.w['terms']['bob_nov'].policy.client.name
        self.assertContains(self.client.get(reverse('audit_log'), dict(q=name)), name)
        self.assertNotContains(self.client.get(reverse('audit_log'), dict(q='zzz-nothing')), 'Picked up for upload')

    def test_history_numbers_read_normally(self):
        """Round rates must read '40%', not '4E+1%'; approval writes a per-policy 'Paid' entry."""
        import json
        from desk import services
        from desk.models import AuditEvent
        self.client.force_login(self.owner)
        self.client.post(reverse('broker_edit', args=[self.w['bob'].pk]),
                         {'r-rate_pct': '40', 'r-effective_from': '2026-12-01', 'r-source': 'branch', 'r-note': ''})
        rate = AuditEvent.objects.get(action='Set commission rate')
        self.assertEqual(rate.changes[0][0], 'Rate')
        self.assertEqual(rate.changes[0][2], '40%')
        services.approve(self.s, self.owner)
        paid = AuditEvent.objects.filter(action='Paid on head office statement')
        self.assertTrue(paid.exists())
        blob = json.dumps([e.changes for e in AuditEvent.objects.all()])
        self.assertNotIn('E+', blob)
        self.assertTrue(all(e.policy_id for e in paid))

    def test_statement_summary_uses_names(self):
        from desk import services
        text = services.summary_text(self.s)
        self.assertRegex(text, r'^\d+ (Paid|Reversed|Added|PCH|Held|Assigned)')
        self.assertNotRegex(text, r'\b(A0?|B|C|D|M) \d')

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
