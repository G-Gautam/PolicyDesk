"""Fill an empty database with made-up sample data so every page has something to show.

    DEBUG=1 python manage.py seed_demo              # people, brokers, a year of policies, and last month's payroll
                                                    # uploaded the way the payroll tool does it
    DEBUG=1 python manage.py seed_demo --reset      # wipe the app's data first (never touches login accounts
                                                    # other than the demo ones)

Everything here is invented: no real clients, policy numbers or amounts. For local trials only; it refuses to run
unless DEBUG is on."""
import datetime as dt
import io
import random
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError

from desk import payroll_io
from desk.models import (AuditEvent, AuthorizedUser, default_rep, Broker, BrokerStatement, Client, Insurer, Policy, PolicyChange, PolicyTerm, Rate,
                         Statement, audit, month_start)
from desk.roles import ACCOUNTING, OWNERS, STAFF

PASSWORD = 'demo-password-1'

# name, role, rate, head office producer name (people head office knows get its own rate on their lines)
PEOPLE = [
    ('House', Broker.HOUSE, None, ''),
    ('Olivia Owner', Broker.OWNER, None, ''),
    ('Omar Owner', Broker.OWNER, None, ''),
    ('Bob Broker', Broker.BROKER, '0.50', ''),
    ('Hana Ho', Broker.BROKER, '0.40', 'Hana Ho'),
    ('Priya Patel', Broker.BROKER, '0.45', ''),
    ('Sanjay Shah', Broker.BROKER, '0.25', ''),
    ('Gary Gone', Broker.BROKER, '0.50', ''),         # left the branch: his lines go to the house
    ('Rita Rao', Broker.BROKER, '0.50', ''),          # parent broker Olivia Owner
]
LOGINS = [   # email, group, broker
    ('owner@demo.test', OWNERS, 'Olivia Owner'),
    ('owner2@demo.test', OWNERS, 'Omar Owner'),
    ('staff@demo.test', STAFF, None),
    ('accounting@demo.test', ACCOUNTING, None),
    ('bob@demo.test', None, 'Bob Broker'),
    ('hana@demo.test', None, 'Hana Ho'),
    ('priya@demo.test', None, 'Priya Patel'),
    ('rita@demo.test', None, 'Rita Rao'),
    ('deepa@demo.test', OWNERS, None),
]
INSURERS = ['Aviva', 'Intact', 'Economical', 'Wawanesa', 'Travelers']
SURNAMES = ['Anderson', 'Baker', 'Chen', 'Dubois', 'Evans', 'Fraser', 'Gill', 'Haddad', 'Ivanov', 'Jones', 'Khan',
            'Lopez', 'Murphy', 'Nguyen', "O'Brien", 'Patel', 'Quinn', 'Roy', 'Singh', 'Tremblay', 'Usman', 'Verma',
            'Walker', 'Young', 'Zhang']
FIRST = ['Alex', 'Beth', 'Chris', 'Dana', 'Eli', 'Farah', 'Greg', 'Hiro', 'Isla', 'Jaz', 'Kim', 'Leo', 'Maya', 'Noor',
         'Omid', 'Pat', 'Rae', 'Sam', 'Tia', 'Uma']
BUSINESS = ['Maple Leaf Plumbing Ltd.', 'Orangeville Bakery Inc.', 'Credit Valley Fitness', 'Hockley Landscaping Ltd.',
            'Dufferin Auto Repair', 'Headwaters Dental', 'Mono Cliffs Cafe', 'Green Acres Farms Ltd.']
LOB = {Policy.AUTO: 'OAUTO', Policy.HOME: 'HOME', Policy.COMMERCIAL: 'CGL', Policy.OTHER: 'OTHER'}
PCT = {Policy.AUTO: 12.5, Policy.HOME: 20.0, Policy.COMMERCIAL: 15.0, Policy.OTHER: 10.0}


def add_months(d, n):
    m = d.month - 1 + n
    return dt.date(d.year + m // 12, m % 12 + 1, 1)


class Command(BaseCommand):
    help = 'Fill the database with made-up sample data (local trials only).'

    def add_arguments(self, p):
        p.add_argument('--month', help='Payroll month YYYY-MM (default: last month)')
        p.add_argument('--reset', action='store_true', help="Delete the app's existing data first")

    def handle(self, month=None, reset=False, **o):
        if not settings.DEBUG:
            raise CommandError('seed_demo only runs with DEBUG=1 (it is for local trials, never a real database).')
        if reset:
            for m in (AuditEvent, PolicyChange, BrokerStatement, Statement, PolicyTerm, Policy, Client,
                      Rate, Insurer, Broker):
                m.objects.all().delete()
            User.objects.filter(email__endswith='@demo.test').delete()
        elif PolicyTerm.objects.exists() or Statement.objects.exists():
            raise CommandError('The database already has policies. Use --reset to wipe it first '
                              '(login accounts you made yourself are kept).')
        for g in (OWNERS, STAFF, ACCOUNTING):
            Group.objects.get_or_create(name=g)

        today = dt.date.today()
        m = dt.date.fromisoformat(month + '-01') if month else add_months(month_start(today), -1)
        self.rng = random.Random(2026)
        self.inv = 910000
        self.used = set()

        brokers = self.people()
        self.logins(brokers)
        self.ins = [Insurer.objects.create(name=n) for n in INSURERS]
        self.history(brokers, m)
        self.statement_rows(brokers, m)
        self.queue(brokers, today)
        stmt, summary = self.payroll(m, today)
        self.stdout.write(self.style.SUCCESS('Sample data ready.'))
        self.stdout.write('Payroll %s uploaded: %d policies paid, %d renewals added, %d broker statements.' % (
            stmt.label, summary['paid'], summary['added'], summary['statements']))
        self.stdout.write('\nSign in at http://127.0.0.1:8000 (username = email, password %s):' % PASSWORD)
        for email, group, who in LOGINS:
            self.stdout.write('  %-22s %s' % (email, {OWNERS: 'owner', STAFF: 'office staff', ACCOUNTING: 'accounting'}.get(group, 'broker: ' + str(who))))
        self.stdout.write('Your own superuser login also works and counts as an owner.')

    # ------------------------------------------------------------------ people
    def people(self):
        out = {}
        for name, role, rate, ho in PEOPLE:
            b = Broker.objects.create(name=name, role=role, ho_producer_name=ho,
                                      email=name.lower().replace(' ', '.') + '@demo.test',
                                      active=name != 'Gary Gone', left_on=dt.date(2026, 2, 28) if name == 'Gary Gone' else None)
            if rate:
                Rate.objects.create(broker=b, rate=Decimal(rate), effective_from=dt.date(2020, 1, 1),
                                    source=Rate.HEAD_OFFICE if ho else Rate.BRANCH)
            out[name] = b
        return out

    def logins(self, brokers):
        for email, group, who in LOGINS:
            u = User.objects.create_user(email, email, PASSWORD)
            if group:
                u.groups.add(Group.objects.get(name=group))
            if who:
                brokers[who].user = u
                brokers[who].save()
        deepa = User.objects.get(email='deepa@demo.test')
        deepa.first_name, deepa.last_name = 'Deepa', 'Gupta'
        deepa.save()
        deepa.groups.add(Group.objects.get(name=ACCOUNTING))
        brokers['Rita Rao'].parent = brokers['Olivia Owner']
        brokers['Rita Rao'].save()
        AuthorizedUser.objects.create(profile=brokers['Bob Broker'].user, user=User.objects.get(email='staff@demo.test'))
        self.drep = default_rep()

    # ---------------------------------------------------------------- policies
    def client(self):
        for _ in range(100):
            n = self.rng.choice(BUSINESS) if self.rng.random() < .1 else '%s %s' % (self.rng.choice(FIRST), self.rng.choice(SURNAMES))
            if n not in self.used:
                self.used.add(n)
                return n
        return 'Client %d' % len(self.used)

    def term(self, broker, client, number, line, start, status, premium, kind=PolicyTerm.NBS, intake=None, **kw):
        c, _ = Client.objects.get_or_create(name=client, defaults={'customer_number': str(330000 + Client.objects.count() * 37)})
        p = Policy.objects.filter(policy_number=number, line=line).first() if number else None
        if p is None:
            p = Policy.objects.create(client=c, insurer=self.rng.choice(self.ins), line=line, policy_number=number, broker=broker)
        if 'account_rep' not in kw:
            if broker.parent_id:                         # a child broker writes under the parent broker
                broker, kw['account_rep'] = broker.parent, broker.user
            else:
                kw['account_rep'] = self.drep
        return PolicyTerm.objects.create(
            policy=p, broker=broker, kind=kind, status=status, term_start=start, term_end=add_months(start.replace(day=1), 12).replace(day=min(start.day, 28)),
            premium=Decimal(str(premium)), intake_month=intake or month_start(start), source=kw.pop('source', PolicyTerm.IMPORT), **kw)

    def pnum(self, line):
        return {'Auto': 'A', 'Home': 'H', 'Commercial': 'C', 'Other': 'X'}[line] + str(self.rng.randint(100000, 999999))

    def history(self, brokers, m):
        """Seven months of paid business before the statement month, plus last year's policies that are now due."""
        sellers = [b for b in brokers.values() if b.role != Broker.HOUSE]
        for back in range(1, 8):
            first = add_months(m, -back)
            for b in sellers:
                for _ in range(self.rng.randint(2, 4)):
                    line = self.rng.choice(list(PCT))
                    start = first.replace(day=self.rng.randint(1, 27))
                    pay = PolicyTerm.PAID
                    self.term(b, self.client(), self.pnum(line), line, start, pay, self.rng.randrange(600, 4500, 25))

    def statement_rows(self, brokers, m):
        """What head office "paid" in month m: policies that were uploaded, and renewals nobody entered. The real
        matching happens in the separate payroll tool; the demo only needs its result."""
        bob, hana, priya, sanjay = (brokers[n] for n in ('Bob Broker', 'Hana Ho', 'Priya Patel', 'Sanjay Shah'))
        olivia = brokers['Olivia Owner']
        self.paid_now, self.renewed = [], []
        plan = [(bob, 5), (hana, 4), (priya, 4), (sanjay, 3), (olivia, 3)]
        for b, n in plan:
            for i in range(n):
                line = self.rng.choice(list(PCT))
                start = m.replace(day=self.rng.randint(1, 27)) if i else add_months(m, -1).replace(day=self.rng.randint(1, 27))
                prem = self.rng.randrange(700, 5200, 25)
                t = self.term(b, self.client(), self.pnum(line), line, start, PolicyTerm.UPLOADED, prem, intake=month_start(start))
                self.paid_now.append((t, Decimal(prem), Decimal(str(PCT[line]))))
        for b in (bob, priya, hana):                 # renewals of last year's business head office paid
            line = self.rng.choice(list(PCT))
            start = m.replace(day=self.rng.randint(2, 25))
            prior = self.term(b, self.client(), self.pnum(line), line, add_months(start, -12).replace(day=start.day), PolicyTerm.PAID, 1000)
            self.renewed.append((prior, start, Decimal('1100'), Decimal(str(PCT[line]))))

    def queue(self, brokers, today):
        """Work in progress now: waiting, being processed by staff, pending follow-up, pending payment, a lost renewal,
        and PCH requests at each stage."""
        from django.utils import timezone
        cur = month_start(today)
        now = timezone.now()
        staff = User.objects.get(email='staff@demo.test')
        owner = User.objects.get(email='owner@demo.test')
        bob, hana, priya, sanjay = (brokers[n] for n in ('Bob Broker', 'Hana Ho', 'Priya Patel', 'Sanjay Shah'))
        # (broker, status, line, premium, hours since it was added, hours since uploaded, hours since follow-up)
        F, P = PolicyTerm.FOLLOW_UP, PolicyTerm.PENDING_PAYMENT
        rita_b = brokers['Rita Rao']
        rt = self.term(rita_b, self.client(), '', 'Auto', today + dt.timedelta(days=6), PolicyTerm.SUBMITTED, 2250, intake=cur,
                       submitted_at=now - dt.timedelta(hours=5), source=PolicyTerm.APP)
        rt.submitted_by = rita_b.user
        rt.save()
        self.event(rita_b.user, 'Added for upload', rt, rt.submitted_at, detail='%s · starts %s · premium $%s · account exec %s · account rep Rita Rao' % (
            rt.get_kind_display(), rt.term_start.strftime('%b %-d, %Y'), '{:,.2f}'.format(rt.premium), rt.broker),
            changes=[('Status', '', 'Waiting to upload')])
        for b, st, line, prem, hrs, upl, fol in [
                (bob, PolicyTerm.SUBMITTED, 'Auto', 1800, 3, 0, 0), (bob, PolicyTerm.SUBMITTED, 'Home', 2400, 30, 0, 0),
                (priya, PolicyTerm.SUBMITTED, 'Commercial', 5200, 52, 0, 0), (hana, PolicyTerm.PROCESSING, 'Auto', 1650, 20, 0, 0),
                (sanjay, PolicyTerm.PROCESSING, 'Home', 2100, 70, 0, 0), (priya, F, 'Auto', 1400, 100, 48, 0),
                (bob, F, 'Home', 2950, 120, 76, 0), (bob, F, 'Auto', 1325, 40, 18, 0), (hana, P, 'Commercial', 3900, 150, 110, 80)]:
            start = today + dt.timedelta(days=self.rng.randint(1, 14))
            t = self.term(b, self.client(), self.pnum(line) if upl else '', line, start, st, prem, intake=cur,
                          submitted_at=now - dt.timedelta(hours=hrs), source=PolicyTerm.APP)
            t.submitted_by = b.user
            if st == PolicyTerm.PROCESSING:
                t.picked_by, t.picked_at = staff, now - dt.timedelta(hours=hrs // 3)
            if upl:
                t.picked_by, t.picked_at = staff, now - dt.timedelta(hours=upl + 12)
                t.uploaded_by, t.uploaded_at = staff, now - dt.timedelta(hours=upl)
            if fol:
                t.followed_up_by, t.followed_up_at = b.user, now - dt.timedelta(hours=fol)
            t.save()
            self.event(b.user, 'Added for upload', t, t.submitted_at, detail='%s · starts %s · premium $%s · broker %s' % (
                t.get_kind_display(), t.term_start.strftime('%b %-d, %Y'), '{:,.2f}'.format(t.premium), b),
                changes=[('Status', '', 'Waiting to upload')])
            if t.picked_at:
                self.event(staff, 'Picked up for upload', t, t.picked_at, changes=[('Status', 'Waiting to upload', 'Processing upload')])
            if t.uploaded_at:
                self.event(staff, 'Marked uploaded', t, t.uploaded_at, detail='now pending follow-up by the broker', changes=[
                    ('Status', 'Processing upload', 'Pending follow-up'), ('Policy #', '', t.policy.policy_number)])
            if t.followed_up_at:
                self.event(b.user, 'Follow-up complete', t, t.followed_up_at, detail='Documents checked in SIG and sent to the client',
                           changes=[('Status', 'Pending follow-up', 'Pending payment')])
        self.term(sanjay, self.client(), self.pnum('Auto'), 'Auto', add_months(cur, -13).replace(day=10), PolicyTerm.LOST, 1200)
        # PCH requests on policies that are already uploaded or settled, one at each stage
        done = PolicyTerm.objects.filter(status__in=[PolicyTerm.SETTLED, PolicyTerm.PENDING_PAYMENT]).order_by('-term_start')
        bobs, priyas, hanas = list(done.filter(broker=bob)[:2]), list(done.filter(broker=priya)[:2]), list(done.filter(broker=hana)[:1])
        mine = [priyas[0], hanas[0], bobs[0], bobs[1], priyas[1]]
        asks = ['Add my daughter Maya as a named driver, effective next week.', 'New mailing address: 14 Elm St, Orangeville.',
                'Add a second vehicle (2022 Honda CR-V) from Jan 2.', 'Increase contents coverage to $60,000.',
                'Remove the trailer from the policy.']
        for t, ask, st, hrs, urg in zip(mine, asks, ('submitted', 'processing', 'followup', 'submitted', 'payment'), (5, 26, 50, 55, 160),
                                        ('red', 'yellow', 'green', 'yellow', 'green')):
            c = PolicyChange.objects.create(policy=t.policy, term=t, broker=t.broker, request=ask, status=st, urgency=urg,
                                            requested_by=t.broker.user or owner, requested_at=now - dt.timedelta(hours=hrs))
            self.event(c.requested_by, 'Requested a change (PCH)', c, c.requested_at, detail=ask,
                       changes=[('Urgency', '', c.get_urgency_display()), ('Status', '', 'Waiting')])
            if st != 'submitted':
                c.picked_by, c.picked_at = staff, now - dt.timedelta(hours=hrs - 4)
            if st in ('followup', 'payment'):
                c.done_by, c.done_at, c.outcome = staff, now - dt.timedelta(hours=hrs - 20), 'Endorsement issued by the insurer; new documents in SIG.'
            if st == 'payment':
                c.followed_up_by, c.followed_up_at = t.broker.user, now - dt.timedelta(hours=hrs - 60)
            c.save()
            if c.picked_at:
                self.event(staff, 'Picked up PCH', c, c.picked_at, changes=[('Status', 'Waiting', 'Processing')])
            if c.done_at:
                self.event(staff, 'Finished PCH', c, c.done_at, detail='Note: %s · now pending follow-up by the broker' % c.outcome,
                           changes=[('Status', 'Processing', 'Pending follow-up')])
            if c.followed_up_at:
                self.event(c.followed_up_by, 'PCH follow-up complete', c, c.followed_up_at, detail='Documents checked in SIG and sent to the client',
                           changes=[('Status', 'Pending follow-up', 'Pending payment')])

    def event(self, user, action, obj, when, **kw):
        """A history entry dated in the past, so the demo timeline reads naturally."""
        e = audit(user, action, obj, **kw)
        AuditEvent.objects.filter(pk=e.pk).update(at=when)

    # --------------------------------------------------------------- payroll
    def payroll(self, m, today):
        """Upload month m's payroll exactly as accounting would, with a simple sample PDF per broker."""
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas
        split = lambda b: Decimal('0.75') if b.role == Broker.OWNER else (b.current_rate(m) or Decimal('0.5'))
        q = lambda x: x.quantize(Decimal('0.01'))
        paid, added, pay = [], [], {}
        comm = keep = Decimal('0')
        for t, prem, pct in self.paid_now:
            total = prem * pct / 100
            p = q(total * split(t.broker))
            paid.append(dict(term_id=t.id, premium=str(prem), commission_rate=str(pct / 100), broker_pay=str(p)))
            pay.setdefault(t.broker, []).append((t.policy.client.name, t.policy.policy_number, prem, p))
            comm += q(total * Decimal('0.75')); keep += q(total * Decimal('0.75')) - p
        for prior, start, prem, pct in self.renewed:
            total = prem * pct / 100
            p = q(total * split(prior.broker))
            added.append(dict(prior_term_id=prior.id, same_policy=True, client=prior.policy.client.name, line=prior.policy.line,
                              policy_number=prior.policy.policy_number, broker=prior.broker.name, kind='RWL',
                              term_start=start.isoformat(), premium=str(prem), commission_rate=str(pct / 100)))
            pay.setdefault(prior.broker, []).append((prior.policy.client.name, prior.policy.policy_number, prem, p))
            comm += q(total * Decimal('0.75')); keep += q(total * Decimal('0.75')) - p
        held = Decimal('140.63')
        comm += held
        broker_pay = sum((p for rows in pay.values() for *_, p in rows), Decimal('0'))
        overrides, eo, voip, ar = Decimal('1850.00'), Decimal('620.00'), Decimal('85.71'), Decimal('125.00')
        transfer = comm + overrides - ar - eo - voip
        statements, pdfs = [], {}
        label = m.strftime('%B %Y')
        for b, rows in sorted(pay.items(), key=lambda kv: kv[0].name):
            buf = io.BytesIO()
            c = canvas.Canvas(buf, pagesize=letter)
            c.setFont('Helvetica-Bold', 14); c.drawString(50, 740, '%s - commission statement, %s' % (b.name, label))
            c.setFont('Helvetica', 9); c.drawString(50, 724, 'SAMPLE made-up data. Real statements come from the payroll tool.')
            y = 700
            for client, pol, prem, p in rows:
                c.drawString(50, y, '%-28s %-10s premium %9.2f   pay %8.2f' % (client[:28], pol, prem, p)); y -= 14
            c.setFont('Helvetica-Bold', 10); c.drawString(50, y - 10, 'Total payable: $%s' % '{:,.2f}'.format(sum(r[3] for r in rows)))
            c.save()
            name = '%s - %s.pdf' % (b.name, label)
            pdfs[name] = buf.getvalue()
            statements.append(dict(broker=b.name, file=name, total=str(sum(r[3] for r in rows))))
        res = dict(format=payroll_io.RESULTS_FORMAT, version=payroll_io.VERSION, month=m.strftime('%Y-%m'),
                   paid_on=min(today, add_months(m, 1).replace(day=14)).isoformat(),
                   totals=dict(commission=str(comm), broker_pay=str(broker_pay), house_keep=str(keep), held=str(held),
                               ar_chargebacks=str(ar), overrides=str(overrides), eo=str(eo), voip=str(voip), other='0',
                               transfer=str(q(transfer)), expected_transfer=str(q(transfer)), transfer_ok=True, split_ok=True,
                               lines={'Paid': len(paid), 'Added': len(added), 'Held': 1}),
                   paid=paid, added=added, statements=statements)
        user = User.objects.get(email='accounting@demo.test')
        return payroll_io.import_payroll(res, pdfs, user, source_name='payroll upload %s.zip (sample)' % label)
