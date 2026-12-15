import datetime as dt
from decimal import Decimal

from django.test import TestCase

from desk import services
from desk.engine import parser
from desk.models import PolicyTerm, Statement, StatementLine
from desk.tests.helpers import statement_rows, world


class MatchingTests(TestCase):
    def setUp(self):
        self.w = world()
        self.s = Statement.objects.create(month=dt.date(2026, 11, 1), pdf='x.pdf', parsed=statement_rows())
        services.run_matching(self.s)

    def L(self, invoice, txn=None):
        qs = self.s.lines.filter(invoice=invoice)
        return qs.get(txn=txn) if txn else qs.get()

    def test_buckets(self):
        self.assertEqual(services.bucket_counts(self.s), {'A': 4, 'B': 1, 'C': 2, 'D': 1})
        self.assertEqual(self.L('900001').term, self.w['terms']['bob_nov'])
        self.assertEqual(self.L('900002').term, self.w['terms']['bob_oct'])
        self.assertEqual(self.L('900007').bucket, 'D')

    def test_pay_rules(self):
        # rate card 50% of total (commission / 0.75)
        self.assertEqual(self.L('900001').producer_pay, Decimal('62.50'))
        # owner 75% of total = the whole branch commission
        self.assertEqual(self.L('900003').producer_pay, Decimal('225.00'))
        # head office knows Hana: its own memo amount, not her 40% card rate
        self.assertEqual(self.L('900004').producer_pay, Decimal('65.00'))
        # changes are charged to the policy's owner
        self.assertEqual(self.L('900006').broker, self.w['bob'])
        self.assertEqual(self.L('900006').producer_pay, Decimal('-12.50'))
        # an inactive broker's line goes to the house: branch keeps it all
        l = self.L('900008')
        self.assertEqual(l.broker, self.w['house'])
        self.assertEqual(l.producer_pay, Decimal('0'))
        self.assertEqual(l.house_keep, Decimal('9.38'))

    def test_everything_adds_up(self):
        r = services.reconciliation(self.s)
        self.assertTrue(r['split_ok'])
        self.assertEqual(r['held'], Decimal('50.00'))

    def test_assignment_survives_rematch(self):
        services.assign_line(self.L('900007'), self.w['bob'], 'known client', None)
        l = self.L('900007')
        self.assertEqual((l.bucket, l.broker), ('M', self.w['bob']))
        services.run_matching(self.s)
        self.assertEqual(self.L('900007').broker, self.w['bob'])

    def test_adding_the_missing_policy_fixes_the_held_line(self):
        t = self.w['terms']
        PolicyTerm.objects.create(policy=t['bob_nov'].policy.__class__.objects.create(
            client=t['bob_nov'].policy.client, line='Auto', policy_number='Z9999', broker=self.w['bob']),
            broker=self.w['bob'], term_start=dt.date(2026, 11, 20), term_end=None, intake_month=dt.date(2026, 11, 1),
            status=PolicyTerm.UPLOADED)
        services.run_matching(self.s)
        self.assertEqual(self.L('900007').bucket, 'A')

    def test_approve(self):
        from django.contrib.auth.models import User
        u = User.objects.create_user('o', 'o@x.com', 'pw-long-enough-1')
        services.approve(self.s, u)
        t = self.w['terms']
        for k in ('bob_nov', 'bob_oct', 'olivia_nov', 'hana_nov'):
            t[k].refresh_from_db()
            self.assertEqual(t[k].status, PolicyTerm.PAID, k)
        self.assertEqual(t['bob_oct'].premium, Decimal('500'))
        self.assertEqual(t['bob_oct'].commission_rate, Decimal('0.2'))
        renewal = PolicyTerm.objects.get(source=PolicyTerm.STATEMENT)
        self.assertEqual((renewal.renewal_of, renewal.broker, renewal.status), (t['bob_last_year'], self.w['bob'], 'paid'))
        bs = self.s.broker_statements.get(broker=self.w['bob'])
        # 62.50 + Oct 50.00 + renewal 68.75 - change 12.50
        self.assertEqual(bs.total, Decimal('168.75'))
        self.assertTrue(bs.pdf.read().startswith(b'%PDF'))
        data, rate, total = services.broker_statement_data(self.s, self.w['bob'])
        self.assertEqual([b['label'] for b in data['box']], ['Oct', 'Nov', 'Total'])
        self.assertEqual(len(data['earlier_paid']), 1)
        self.assertEqual([r['client'] for r in data['current'] if r['pay_status'] == 'Pending'], ['Pat Pending'])
        with self.assertRaises(ValueError):
            services.run_matching(self.s)

    def test_negative_month_uses_received_and_refund_needed(self):
        from desk.models import Adjustment
        Adjustment.objects.create(statement=self.s, broker=self.w['bob'], amount=Decimal('-1000'), description='AR')
        data, _, total = services.broker_statement_data(self.s, self.w['bob'])
        self.assertLess(total, 0)
        self.assertEqual({r['pay_status'] for r in data['current']} - {'Pending'}, {'Received', 'Refund needed'})


class ChargebackTests(TestCase):
    def test_charged_to_policy_owner_else_account_executive(self):
        w = world()
        s = Statement.objects.create(month=dt.date(2026, 11, 1), pdf='x.pdf', parsed=statement_rows())
        added, problems = services.add_ar_chargebacks(
            s, 'JANE DOE | P1000 | 100.00 | Olivia Owner\nSOMEONE | NOPE123 | 50 | Bobby\nX | Y | 1 | Nobody', None)
        self.assertEqual([(a.broker, a.amount) for a in added], [(w['bob'], Decimal('-100.00')), (w['bob'], Decimal('-50'))])
        self.assertEqual(len(problems), 1)


class ParserTests(TestCase):
    def test_parse_layout_text(self):
        text = '\n'.join([
            'Executive : House Account, Orangeville',
            'Doe, Jane                P1000      DBI  900001  11/05/2026 OAUTO NBS 12.50 0.00 $ 1,000.00 $ 93.75',
            'Smith, Sam               P2000      ABI  900002  10/20/2026 HOME  XLC 20.00 0.00 $ (500.00) $ (75.00)',
            'Executive : Hana Ho',
            'Park, Lee                P4000      DBI  900004  11/09/2026 OAUTO NBS 12.50 52.00 $ 1,000.00 $ 65.00',
        ])
        rows = parser.parse_text(text)
        self.assertEqual(len(rows), 3)
        self.assertEqual((rows[0]['insured'], rows[0]['policy'], rows[0]['commission']), ('Doe, Jane', 'P1000', 93.75))
        self.assertEqual((rows[1]['txn'], rows[1]['premium']), ('XLC', -500.0))
        self.assertEqual((rows[2]['exec'], rows[2]['emp_rate']), ('Hana Ho', 52.0))


class ImporterTests(TestCase):
    def test_reads_month_tabs_and_rates(self):
        from desk.importers import brokers_rates, load_ar
        ar = ('## Sheet name: Template\nPaid,Representative ,Policy Status\n'
              '## Sheet name: November 2026\n'
              'Paid,Representative ,Policy Status,First Name,Last Name,Start Date,Premium,Policy,Commission,Total Pay,'
              'House Pay,Producer Pay,Insurer,Pol#,customer #,Paid on,Notes\n'
              'TRUE,Bhanu,NBS,Jane,Doe,11/5/2026,"$1,000.00",Auto,12.50%,$125.00,$62.50,$62.50,aviva,P1000,123,,\n'
              'FALSE,Kevin,RWL,Acme,,11/2/2026,$2000,Commercial,15%,,,,Intact,C3000,,,note\n')
        rows = load_ar(ar)
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]['tabkey'], rows[0]['paid'], rows[0]['premium'], rows[0]['pol']), ((2026, 11), True, 1000.0, 'P1000'))
        br = '## Sheet name: Bhanu\nC,D,E,F,G,H,I,J,K,L,Producer Pay @25%\n'
        self.assertEqual(brokers_rates(br), {'Bhavitesh Garg': 0.25})
