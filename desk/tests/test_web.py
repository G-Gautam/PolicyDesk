import datetime as dt

from django.test import TestCase
from django.urls import reverse

from django.core.files.uploadedfile import SimpleUploadedFile

from desk import services
from desk.models import BrokerStatement, Policy, PolicyTerm, Statement
from desk.roles import ACCOUNTING, OWNERS, STAFF
from desk.tests.helpers import payroll_zip, user, world


class RoleTests(TestCase):
    def setUp(self):
        self.w = world()
        self.owner = user('owner@x.com', OWNERS, self.w['olivia'])
        self.staff = user('staff@x.com', STAFF)
        self.bob = user('bob@x.com', broker=self.w['bob'])
        self.hana = user('hana@x.com', broker=self.w['hana'])
        self.acct = user('mom@x.com', ACCOUNTING)

    def upload(self, data=None, who=None):
        self.client.force_login(who or self.acct)
        return self.client.post(reverse('payroll_upload'), dict(
            file=SimpleUploadedFile('payroll upload November 2026.zip', data or payroll_zip(self.w), 'application/zip')))

    def get(self, who, name, *args, **kw):
        self.client.force_login(who)
        return self.client.get(reverse(name, args=args), kw)

    def test_signed_out_goes_to_login(self):
        r = self.client.get(reverse('home'))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse('login'), r['Location'])

    def test_every_page_loads_for_the_owner(self):
        t = self.w['terms']['bob_nov']
        for name, args in [('home', ()), ('policy_list', ()), ('intake_new', ()), ('policy_detail', (t.policy_id,)), ('client_detail', (t.policy.client_id,)),
                           ('term_edit', (t.pk,)), ('upload_queue', ()), ('pch_queue', ()), ('renewals', ()), ('payroll_totals', ()),
                           ('broker_list', ()), ('broker_edit', (self.w['bob'].pk,)),
                           ('broker_new', ()), ('people', ()), ('audit_log', ()), ('my_statements', ())]:
            r = self.get(self.owner, name, *args)
            self.assertEqual(r.status_code, 200, name)

    def test_staff_has_no_payroll_and_cannot_set_rates(self):
        self.client.force_login(self.staff)
        for name in ('payroll', 'payroll_export', 'payroll_totals', 'broker_list'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)
        self.assertEqual(self.upload(who=self.staff).status_code, 403)

    def test_broker_sees_only_their_own(self):
        self.client.force_login(self.bob)
        r = self.client.get(reverse('policy_list'))
        names = {t.policy.client.name for t in r.context['page'].object_list}
        self.assertIn('Jane Doe', names)
        self.assertNotIn('Lee Park', names)
        hana_nov = self.w['terms']['hana_nov']
        self.assertEqual(self.client.get(reverse('policy_detail', args=[hana_nov.policy_id])).status_code, 403)
        self.assertEqual(self.client.get(reverse('term_detail', args=[hana_nov.pk]), follow=True).status_code, 403)
        self.assertEqual(self.client.get(reverse('payroll')).status_code, 403)
        self.assertEqual(self.client.get(reverse('upload_queue')).status_code, 403)
        self.assertEqual(self.client.get(reverse('pch_queue')).status_code, 403)

    # ---------------------------------------------------------------- payroll: export and upload

    def test_accounting_downloads_the_policies_file(self):
        import json
        from desk.models import AuditEvent
        self.client.force_login(self.acct)
        r = self.client.get(reverse('payroll_export'))
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment', r['Content-Disposition'])
        d = json.loads(r.content)
        self.assertEqual((d['format'], d['version']), ('policy-desk-export', 1))
        self.assertEqual(len(d['terms']), PolicyTerm.objects.count())
        bob = next(b for b in d['brokers'] if b['name'] == 'Bob Broker')
        self.assertEqual((bob['aliases'], bob['rates'][0]['rate']), (['Bobby'], '0.5000'))
        jane = next(t for t in d['terms'] if t['client'] == 'Jane Doe')
        self.assertEqual((jane['broker'], jane['status'], jane['intake_month']), ('Bob Broker', 'uploaded', '2026-11-01'))
        self.assertTrue(AuditEvent.objects.filter(action='Downloaded policies for payroll').exists())
        for who in (self.owner, self.staff, self.bob):
            self.client.force_login(who)
            self.assertEqual(self.client.get(reverse('payroll_export')).status_code, 403)

    def test_upload_marks_paid_adds_renewals_and_posts_statements(self):
        from decimal import Decimal
        r = self.upload()
        s = Statement.objects.get(month=dt.date(2026, 11, 1))
        self.assertRedirects(r, reverse('payroll_month', args=[s.pk]))
        t = self.w['terms']
        bob_nov = PolicyTerm.objects.get(pk=t['bob_nov'].pk)
        self.assertEqual((bob_nov.status, bob_nov.paid_statement, bob_nov.commission_rate), ('paid', s, Decimal('0.1250')))
        bob_oct = PolicyTerm.objects.get(pk=t['bob_oct'].pk)
        self.assertEqual((bob_oct.premium, bob_oct.policy.policy_number), (Decimal('500.00'), 'P2000-01'))
        new = PolicyTerm.objects.get(renewal_of=t['bob_last_year'])
        self.assertEqual((new.status, new.source, new.broker, new.policy, new.premium),
                         ('paid', 'statement', self.w['bob'], t['bob_last_year'].policy, Decimal('1100.00')))
        self.assertEqual(PolicyTerm.objects.get(pk=t['bob_pending'].pk).status, 'submitted')   # not on the statement
        self.assertEqual(s.broker_statements.count(), 3)
        self.assertEqual(s.total('broker_pay'), Decimal('471.25'))
        page = self.client.get(reverse('payroll_month', args=[s.pk])).content.decode()
        self.assertIn('Bob Broker', page)
        self.assertIn('5 Paid', page)

    def test_uploading_again_replaces_statements_without_doubling(self):
        self.upload()
        self.upload()
        s = Statement.objects.get()
        self.assertEqual(PolicyTerm.objects.filter(renewal_of=self.w['terms']['bob_last_year']).count(), 1)
        self.assertEqual(s.broker_statements.count(), 3)
        # a corrected file without Hana's statement drops it
        self.upload(payroll_zip(self.w, statements=[dict(broker='Bob Broker', file='Bob.pdf', total='1.00')]))
        self.assertEqual(list(s.broker_statements.values_list('broker__name', flat=True)), ['Bob Broker'])

    def test_upload_refuses_and_changes_nothing_when_the_policies_changed(self):
        t = self.w['terms']['bob_nov']
        data = payroll_zip(self.w)
        PolicyTerm.objects.filter(pk=t.pk).delete()
        self.upload(data)
        self.assertFalse(Statement.objects.exists())
        self.assertEqual(PolicyTerm.objects.get(pk=self.w['terms']['hana_nov'].pk).status, 'uploaded')
        msgs = [str(m) for m in self.client.get(reverse('payroll')).context['messages']]
        self.assertTrue(any('fresh policies file' in m for m in msgs), msgs)

    def test_upload_refuses_unknown_brokers_and_wrong_files(self):
        self.upload(payroll_zip(self.w, statements=[dict(broker='Nobody Known', file='x.pdf', total='1')]))
        self.assertFalse(Statement.objects.exists())
        self.upload(b'not a zip at all')
        self.assertFalse(Statement.objects.exists())
        import io, json, zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('results.json', json.dumps(dict(format='something-else', version=1)))
        self.upload(buf.getvalue())
        self.assertFalse(Statement.objects.exists())

    def test_who_sees_statements_after_upload(self):
        self.upload()
        s = Statement.objects.get()
        bob_bs = s.broker_statements.get(broker=self.w['bob'])
        olivia_bs = s.broker_statements.get(broker=self.w['olivia'])
        url = lambda bs: reverse('broker_statement_pdf', args=[bs.pk])
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(url(bob_bs)).status_code, 200)
        self.assertContains(self.client.get(reverse('my_statements')), 'November 2026')
        self.client.force_login(self.hana)
        self.assertEqual(self.client.get(url(bob_bs)).status_code, 404)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url(bob_bs)).status_code, 404)
        self.client.force_login(self.owner)                      # owners: totals, plus their own statement as a broker
        self.assertEqual(self.client.get(url(bob_bs)).status_code, 404)
        self.assertEqual(self.client.get(url(olivia_bs)).status_code, 200)
        self.assertEqual(self.client.get(reverse('payroll_month', args=[s.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('statements_zip', args=[s.pk])).status_code, 403)
        totals = self.client.get(reverse('payroll_totals')).content.decode()
        self.assertIn('$471.25', totals)
        self.assertNotIn('Bob Broker', totals)
        self.client.force_login(self.acct)
        self.assertEqual(self.client.get(url(bob_bs)).status_code, 200)
        self.assertEqual(self.client.get(reverse('statements_zip', args=[s.pk]))['Content-Type'], 'application/zip')

    def test_accounting_can_look_at_policies_but_not_change_them(self):
        t = self.w['terms']['bob_pending']
        self.client.force_login(self.acct)
        self.assertEqual(self.client.get(reverse('policy_list')).status_code, 200)
        page = self.client.get(reverse('term_detail', args=[t.pk]), follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Send change request')
        self.assertEqual(self.client.post(reverse('term_action', args=[t.pk, 'pickup'])).status_code, 403)
        self.assertEqual(self.client.get(reverse('intake_new')).status_code, 403)
        self.assertEqual(self.client.get(reverse('upload_queue')).status_code, 403)
        paid = self.w['terms']['bob_nov']
        self.assertEqual(self.client.post(reverse('change_new', args=[paid.pk]), dict(request='x', urgency='red')).status_code, 403)
        self.assertEqual(self.client.get(reverse('people')).status_code, 403)

    def test_email_statements(self):
        from django.core import mail
        self.upload()
        s = Statement.objects.get()
        self.w['bob'].email = 'bob@x.com'
        self.w['bob'].save()
        self.client.force_login(self.acct)
        self.client.post(reverse('payroll_email', args=[s.pk]))
        to = sorted(m.to[0] for m in mail.outbox)
        self.assertIn('bob@x.com', to)              # broker email on the record
        self.assertIn('hana@x.com', to)             # falls back to their login's email
        self.assertTrue(all(m.attachments[0][2] == 'application/pdf' for m in mail.outbox))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('payroll_email', args=[s.pk])).status_code, 403)

    def test_make_someone_accounting(self):
        from desk.roles import is_accounting, role_of
        self.client.force_login(self.owner)
        self.client.post(reverse('person_role', args=[self.staff.pk]), dict(email='staff@x.com', roles=['accounting']))
        self.staff.refresh_from_db()
        self.assertEqual(role_of(self.staff), 'accounting')
        self.assertTrue(is_accounting(self.staff))
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse('payroll')).status_code, 200)
        self.assertEqual(self.client.get(reverse('upload_queue')).status_code, 403)

    def test_intake_to_uploaded(self):
        """Waiting -> (staff picks up) Processing -> (policy # entered) Pending follow-up. There is no Issued state."""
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
        self.assertEqual((t.status, t.policy.policy_number, t.uploaded_by), ('followup', 'G-123', self.staff))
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
        self.assertContains(self.client.get(reverse('term_detail', args=[t.pk]), follow=True), 'Add a driver')
        # another broker can't ask for a change on Bob's policy, nor touch Bob's request
        self.client.force_login(self.hana)
        self.assertEqual(self.client.post(reverse('change_new', args=[t.pk]), dict(request='x', urgency='red')).status_code, 404)
        self.assertEqual(self.client.post(reverse('change_action', args=[c.pk, 'pickup'])).status_code, 404)
        # Bob can't pick it up or finish it
        self.client.force_login(self.bob)
        self.assertEqual(self.client.post(reverse('change_action', args=[c.pk, 'pickup'])).status_code, 403)
        # staff see it in the queue marked PCH, pick it up, finish it
        self.client.force_login(self.staff)
        q = self.client.get(reverse('pch_queue'))
        self.assertContains(q, 'PCH')
        self.assertContains(q, 'Add a driver')
        self.client.post(reverse('change_action', args=[c.pk, 'pickup']))
        c.refresh_from_db()
        self.assertEqual((c.status, c.picked_by), ('processing', self.staff))
        self.client.post(reverse('change_action', args=[c.pk, 'done']), dict(outcome='Confirmed with Aviva'))
        c.refresh_from_db()
        self.assertEqual((c.status, c.done_by, c.outcome), ('followup', self.staff, 'Confirmed with Aviva'))
        self.client.force_login(self.bob)
        self.assertContains(self.client.get(reverse('term_detail', args=[t.pk]), follow=True), 'Confirmed with Aviva')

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
        PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='old one', status='settled',
                                    requested_by=None, done_at=timezone.now())
        PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='in progress',
                                    status='processing', requested_by=None)
        self.client.force_login(self.staff)
        for url in (reverse('upload_queue'), reverse('upload_queue') + '?mine=1', reverse('pch_queue'), reverse('pch_queue') + '?mine=1',
                    reverse('policy_detail', args=[t.policy_id]),
                    reverse('home')):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse('term_detail', args=[t.pk]), follow=True).status_code, 200)

    # ---------------------------------------------------------------- PCH urgency

    def _pch(self, who, text, urgency):
        from desk.models import PolicyChange
        self.client.force_login(who)
        self.client.post(reverse('change_new', args=[self.w['terms']['bob_nov'].pk]), dict(request=text, urgency=urgency))
        return PolicyChange.objects.get(request=text)

    def test_pch_urgency_is_saved_and_shown(self):
        c = self._pch(self.bob, 'Add a driver', 'red')
        self.assertEqual((c.urgency, c.urgency_word), ('red', 'Urgent'))
        page = self.client.get(reverse('term_detail', args=[c.term_id]), follow=True).content.decode()
        self.assertIn('urg-red', page)
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('pch_queue')), 'urg urg-red')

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
        ctx = self.client.get(reverse('pch_queue')).context
        self.assertEqual([row['o'].urgency for row in ctx['changes']['waiting']], ['red', 'yellow', 'green'])
        up = self.client.get(reverse('upload_queue')).context                              # the two queues are separate pages
        self.assertTrue(all(row['kind'] == 'term' for row in up['uploads']['waiting']))
        self.assertNotIn('red one', self.client.get(reverse('upload_queue')).content.decode())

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
        self.assertIn(['Status', 'Processing upload', 'Pending follow-up'], up.changes)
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
        page = self.client.get(reverse('term_detail', args=[c.term_id]), follow=True).content.decode()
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
        self.upload()
        paid = AuditEvent.objects.filter(action='Paid on head office statement')
        self.assertTrue(paid.exists())
        blob = json.dumps([e.changes for e in AuditEvent.objects.all()])
        self.assertNotIn('E+', blob)
        self.assertTrue(all(e.policy_id for e in paid))

    # ---------------------------------------------------------------- changing roles

    def test_owner_changes_a_brokers_role_to_staff_and_back(self):
        from desk.models import AuditEvent
        from desk.roles import is_office, role_of
        self.client.force_login(self.owner)
        url = reverse('person_role', args=[self.bob.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, dict(email='bob@x.com', roles=['staff'], broker=self.w['bob'].pk))
        self.bob.refresh_from_db()
        self.assertEqual(role_of(self.bob), 'staff')
        self.assertTrue(is_office(self.bob))
        self.assertEqual(self.bob.broker, self.w['bob'])          # still linked, so "My statements" keeps working
        e = AuditEvent.objects.get(action='Changed person')
        self.assertIn(['Roles', 'Broker', 'Office staff, Broker'], e.changes)
        self.client.post(url, dict(email='bob@x.com', roles=[], broker=self.w['bob'].pk))
        self.bob.refresh_from_db()
        self.assertEqual(role_of(self.bob), 'broker')
        self.client.force_login(self.bob)                          # takes effect straight away
        self.assertEqual(self.client.get(reverse('upload_queue')).status_code, 403)

    def test_removing_every_role_leaves_no_access(self):
        from desk.roles import role_of
        self.client.force_login(self.owner)
        self.client.post(reverse('person_role', args=[self.staff.pk]), dict(email='staff@x.com', roles=[]))
        self.staff.refresh_from_db()
        self.assertEqual(role_of(self.staff), '')

    def test_only_owners_change_roles_and_not_their_own(self):
        for who in (self.staff, self.bob):
            self.client.force_login(who)
            self.assertEqual(self.client.post(reverse('person_role', args=[self.hana.pk]), dict(email='hana@x.com', roles=['owner'])).status_code, 403)
        from desk.roles import role_of
        self.client.force_login(self.owner)
        self.client.post(reverse('person_role', args=[self.owner.pk]), dict(email='owner@x.com', roles=['staff']))
        self.owner.refresh_from_db()
        self.assertEqual(role_of(self.owner), 'owner')

    def test_one_owner_can_change_another_owner(self):
        from django.contrib.auth.models import User
        from desk.roles import role_of
        second = User.objects.create_user('o2@x.test', 'o2@x.test', 'pw-123456789')
        second.groups.add(self.owner.groups.get(name='Owners'))
        self.client.force_login(second)
        self.client.post(reverse('person_role', args=[self.owner.pk]), dict(email='owner@x.com', roles=['staff']))   # fine: second owner remains
        self.owner.refresh_from_db()
        self.assertEqual(role_of(self.owner), 'staff')

    def test_people_page_shows_no_access_instead_of_broker(self):
        from django.contrib.auth.models import User
        User.objects.create_user('nobody@x.test', 'nobody@x.test', 'pw-123456789')
        self.client.force_login(self.owner)
        html = self.client.get(reverse('people')).content.decode()
        self.assertIn('No access', html)
        self.assertIn('Edit', html)

    def test_broker_cannot_submit_for_someone_else(self):
        self.client.force_login(self.bob)
        self.client.post(reverse('intake_new'), dict(
            broker=self.w['hana'].pk, client_name='Sneaky', line='Auto', kind='NBS', term_start='2026-12-03'))
        self.assertEqual(PolicyTerm.objects.get(policy__client__name='Sneaky').broker, self.w['bob'])

    def test_renewals_page_creates_expected_terms(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse('renewals') + '?month=2026-11')
        self.assertEqual(r.status_code, 302)
        self.assertTrue(PolicyTerm.objects.filter(status='expected', renewal_of=self.w['terms']['bob_last_year']).exists())

    # ---------------------------------------------------------------- policy links and pages

    def test_a_shared_policy_link_opens_the_policy_after_signing_in(self):
        t = self.w['terms']['bob_nov']
        url = reverse('policy_detail', args=[t.policy_id])
        self.assertEqual(url, '/policies/%d/' % t.policy_id)
        r = self.client.get(url)                                  # not signed in: off to sign in, then back here
        self.assertRedirects(r, reverse('login') + '?next=' + url, fetch_redirect_response=False)
        self.bob.set_password('pw-for-test-1')
        self.bob.save()
        r = self.client.post(reverse('login'), dict(username=self.bob.username, password='pw-for-test-1', next=url), follow=True)
        self.assertEqual(r.redirect_chain[-1][0], url)
        self.assertContains(r, 'Policy P1000')
        self.assertContains(r, 'Copy link')
        self.assertContains(r, 'http://testserver' + url)          # the link the button copies

    def test_old_links_to_a_year_open_the_policy(self):
        prior = self.w['terms']['bob_last_year']
        new = PolicyTerm.objects.create(policy=prior.policy, broker=self.w['bob'], kind='RWL', status='submitted',
                                        term_start=dt.date(2026, 11, 12), term_end=None, renewal_of=prior)
        self.client.force_login(self.bob)
        self.assertRedirects(self.client.get(reverse('term_detail', args=[new.pk])), reverse('policy_detail', args=[prior.policy_id]))
        self.assertRedirects(self.client.get(reverse('term_detail', args=[prior.pk])),
                             reverse('policy_detail', args=[prior.policy_id]) + '?year=%d' % prior.pk)

    def test_policy_page_leads_with_the_policy_and_lists_its_years(self):
        prior = self.w['terms']['bob_last_year']
        PolicyTerm.objects.create(policy=prior.policy, broker=self.w['bob'], kind='RWL', status='submitted',
                                  term_start=dt.date(2026, 11, 12), term_end=None, renewal_of=prior)
        self.client.force_login(self.bob)
        page = self.client.get(reverse('policy_detail', args=[prior.policy_id])).content.decode()
        self.assertIn('<h1>Policy P5000</h1>', page)
        self.assertIn('Renewal history', page)
        self.assertIn('2025–26', page)
        self.assertIn('2026–27', page)
        self.assertIn('Ravi Rao', page)                             # the client, as a link
        self.assertIn(reverse('client_detail', args=[prior.policy.client_id]), page)
        self.assertNotIn(' term', page.lower().replace('term_', ''))
        old = self.client.get(reverse('policy_detail', args=[prior.policy_id]) + '?year=%d' % prior.pk).content.decode()
        self.assertIn('an earlier year of this policy', old)

    def test_client_page_lists_their_policies_for_whoever_can_see_them(self):
        bob_nov = self.w['terms']['bob_nov']
        other = Policy.objects.create(client=bob_nov.policy.client, line='Home', policy_number='H900', broker=self.w['hana'])
        PolicyTerm.objects.create(policy=other, broker=self.w['hana'], status='uploaded', term_start=dt.date(2026, 11, 1), term_end=None)
        url = reverse('client_detail', args=[bob_nov.policy.client_id])
        self.client.force_login(self.staff)
        page = self.client.get(url).content.decode()
        self.assertIn('P1000', page)
        self.assertIn('H900', page)
        self.client.force_login(self.bob)                          # Bob sees only his own policy of this client
        page = self.client.get(url).content.decode()
        self.assertIn('P1000', page)
        self.assertNotIn('H900', page)
        self.client.force_login(self.hana)                         # Hana can't open Bob's policy from her client's page
        self.assertEqual(self.client.get(reverse('policy_detail', args=[bob_nov.policy_id])).status_code, 403)
        self.assertContains(self.client.get(reverse('policy_detail', args=[bob_nov.policy_id])), "You can't open this policy",
                            status_code=403)
        lee = self.w['terms']['hana_nov'].policy.client
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(reverse('client_detail', args=[lee.pk])).status_code, 403)

    def test_policy_list_shows_each_policy_once_unless_filtering(self):
        prior = self.w['terms']['bob_last_year']
        PolicyTerm.objects.create(policy=prior.policy, broker=self.w['bob'], kind='RWL', status='submitted',
                                  term_start=dt.date(2026, 11, 12), term_end=None, renewal_of=prior)
        self.client.force_login(self.owner)
        rows = list(self.client.get(reverse('policy_list')).context['page'].object_list)
        self.assertEqual(sum(1 for r in rows if r.policy_id == prior.policy_id), 1)
        self.assertEqual(sum(1 for r in rows if r.policy_id == prior.policy_id and r.status == 'submitted'), 1)
        rows = list(self.client.get(reverse('policy_list') + '?status=paid').context['page'].object_list)
        self.assertIn(prior, rows)

    # ---------------------------------------------------------------- follow-up, pending payment, settled

    def test_uploaded_policy_goes_through_follow_up_to_pending_payment_to_settled(self):
        t = self.w['terms']['bob_pending']
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'pickup']))
        self.client.post(reverse('term_action', args=[t.pk, 'uploaded']), dict(policy_number='N-55'))
        t.refresh_from_db()
        self.assertEqual((t.status, t.get_status_display()), ('followup', 'Pending follow-up'))
        self.client.force_login(self.bob)                          # it's on Bob's home page, in its own section
        home = self.client.get(reverse('home')).content.decode()
        self.assertIn('id="follow-up"', home)
        self.assertIn('N-55', home)
        self.assertIn('Follow-up complete', home)
        self.client.force_login(self.hana)                         # not Hana's to complete
        self.assertEqual(self.client.post(reverse('term_action', args=[t.pk, 'followup'])).status_code, 404)
        self.client.force_login(self.bob)
        self.client.post(reverse('term_action', args=[t.pk, 'followup']), dict(next=reverse('home')))
        t.refresh_from_db()
        self.assertEqual((t.status, t.get_status_display(), t.followed_up_by), ('uploaded', 'Pending payment', self.bob))
        self.assertNotIn('N-55', self.client.get(reverse('home')).content.decode().split('id="follow-up"')[1].split('</table>')[0])
        self.assertEqual(self.client.post(reverse('term_action', args=[t.pk, 'followup'])).status_code, 403)   # only once
        # head office pays it: settled
        paid = [dict(term_id=t.id, premium='2000.00', commission_rate='0.1250', broker_pay='125.00')]
        self.upload(payroll_zip(self.w, paid=paid, added=[], statements=[dict(broker='Bob Broker', file='b.pdf', total='125.00')]))
        t.refresh_from_db()
        self.assertEqual((t.status, t.get_status_display()), ('paid', 'Settled'))

    def test_office_can_complete_a_follow_up_too(self):
        t = self.w['terms']['bob_nov']
        PolicyTerm.objects.filter(pk=t.pk).update(status='followup')
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'followup']))
        t.refresh_from_db()
        self.assertEqual((t.status, t.followed_up_by), ('uploaded', self.staff))

    def test_pch_goes_through_follow_up_and_is_settled_by_payroll(self):
        from desk.models import PolicyChange
        t = self.w['terms']['bob_nov']
        self.client.force_login(self.bob)
        self.client.post(reverse('change_new', args=[t.pk]), dict(request='Add a driver', urgency='green'))
        c = PolicyChange.objects.get()
        self.client.force_login(self.staff)
        self.client.post(reverse('change_action', args=[c.pk, 'pickup']))
        self.client.post(reverse('change_action', args=[c.pk, 'done']), dict(outcome='Done with Aviva'))
        c.refresh_from_db()
        self.assertEqual((c.status, c.get_status_display()), ('followup', 'Pending follow-up'))
        self.client.force_login(self.bob)
        self.assertIn('Add a driver', self.client.get(reverse('home')).content.decode().split('id="follow-up"')[1])
        self.client.post(reverse('change_action', args=[c.pk, 'followup']))
        c.refresh_from_db()
        self.assertEqual((c.status, c.get_status_display(), c.followed_up_by), ('payment', 'Pending payment', self.bob))
        # the payroll month that pays a PCH on this policy settles it, once
        changes = [dict(term_id=t.id, policy_number='P1000', effective='2026-11-20', premium='150.00', commission='14.06')]
        self.upload(payroll_zip(self.w, changes=changes))
        c.refresh_from_db()
        s = Statement.objects.get()
        self.assertEqual((c.status, c.get_status_display(), c.settled_statement), ('settled', 'Settled', s))
        second = PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='Another', status='payment')
        self.upload(payroll_zip(self.w, changes=changes))          # the same month again doesn't settle another one
        second.refresh_from_db()
        self.assertEqual(second.status, 'payment')
        self.assertContains(self.client.get(reverse('policy_detail', args=[t.policy_id])), 'Settled on the November 2026 payroll')

    def test_pch_with_no_premium_change_settles_at_follow_up(self):
        from desk.models import PolicyChange
        t = self.w['terms']['bob_nov']
        c = PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='New address', status='followup')
        self.client.force_login(self.bob)
        self.client.post(reverse('change_action', args=[c.pk, 'followup']), dict(no_premium_change='1'))
        c.refresh_from_db()
        self.assertEqual((c.status, c.no_premium_change), ('settled', True))
        # the office can settle one head office never pays; a broker can't
        c2 = PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='Odd one', status='payment')
        self.assertEqual(self.client.post(reverse('change_action', args=[c2.pk, 'settle'])).status_code, 403)
        self.client.force_login(self.staff)
        self.client.post(reverse('change_action', args=[c2.pk, 'settle']))
        c2.refresh_from_db()
        self.assertEqual(c2.status, 'settled')

    # ---------------------------------------------------------------- what each role gets

    def test_office_staff_get_home_and_the_upload_queue_only(self):
        t = self.w['terms']['bob_pending']
        self.client.force_login(self.staff)
        self.client.post(reverse('term_action', args=[t.pk, 'pickup']))
        home = self.client.get(reverse('home'))
        nav = home.content.decode().split('<nav')[1].split('</nav>')[0]
        self.assertIn(reverse('upload_queue'), nav)
        self.assertIn(reverse('pch_queue'), nav)
        for name in ('policy_list', 'intake_new', 'renewals'):
            self.assertNotIn(reverse(name), nav, name)
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)
        self.assertEqual(home.context['my_uploading'], 1)          # stats about their own work
        self.assertNotIn('Recently added', home.content.decode())
        self.assertNotIn('Colour key', home.content.decode())
        self.assertEqual(self.client.get(reverse('policy_detail', args=[t.policy_id])).status_code, 200)   # from the queue
        self.client.post(reverse('term_action', args=[t.pk, 'uploaded']), dict(policy_number='Q-1'))
        self.assertEqual(self.client.get(reverse('home')).context['my_uploaded_month'], 1)

    def test_broker_home_stats_and_order(self):
        from desk.models import PolicyChange
        t = self.w['terms']['bob_nov']
        PolicyTerm.objects.filter(pk=t.pk).update(status='followup')
        PolicyChange.objects.create(policy=t.policy, term=t, broker=self.w['bob'], request='x', status='submitted')
        self.client.force_login(self.bob)
        r = self.client.get(reverse('home'))
        page = r.content.decode()
        self.assertEqual((r.context['my_followup_n'], r.context['my_changes'], r.context['my_waiting']), (1, 1, 1))
        self.assertIn('pending follow-ups', page)
        self.assertIn('premium written in', page)
        self.assertIn('policies pending upload', page)
        self.assertNotIn('Colour key', page)
        self.assertLess(page.index('pending follow-ups'), page.index('id="follow-up"'))         # stats, then follow-up,
        self.assertLess(page.index('id="follow-up"'), page.index('Your recent policies'))      # then recent policies
        self.assertNotIn('insurer\'s documents in SIG', page)                                   # no explanation under it

    def test_brokers_renew_their_own_clients(self):
        prior = self.w['terms']['bob_last_year']                    # Bob's, year ends Nov 2026
        self.client.force_login(self.hana)
        page = self.client.get(reverse('renewals') + '?month=2026-11').content.decode()
        self.assertNotIn('P5000', page)                                                     # not Hana's client
        self.assertEqual(self.client.post(reverse('term_action', args=[prior.pk, 'notrenewing'])).status_code, 404)
        self.client.force_login(self.bob)
        page = self.client.get(reverse('renewals') + '?month=2026-11').content.decode()
        self.assertIn('P5000', page)
        self.client.post(reverse('renewals') + '?month=2026-11')                             # add as expected
        exp = PolicyTerm.objects.get(renewal_of=prior)
        self.assertEqual((exp.status, exp.broker), ('expected', self.w['bob']))
        self.client.post(reverse('term_action', args=[exp.pk, 'submit']))                   # send it for upload
        exp.refresh_from_db()
        self.assertEqual((exp.status, exp.submitted_by), ('submitted', self.bob))
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('upload_queue')), 'P5000')

    def test_not_renewing_takes_it_off_the_due_list(self):
        prior = self.w['terms']['bob_last_year']
        self.client.force_login(self.bob)
        self.client.post(reverse('term_action', args=[prior.pk, 'notrenewing']))
        nxt = PolicyTerm.objects.get(renewal_of=prior)
        self.assertEqual(nxt.status, 'lost')
        self.assertEqual(list(self.client.get(reverse('renewals') + '?month=2026-11').context['due']), [])

