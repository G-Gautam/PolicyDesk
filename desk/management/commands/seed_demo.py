"""Fill an empty database with made-up sample data so every page has something to show.

    DEBUG=1 python manage.py seed_demo              # people, brokers, a year of policies, one imported statement
    DEBUG=1 python manage.py seed_demo --approve    # ...and approve it, so broker statements exist too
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

from desk import services
from desk.models import (Adjustment, AuditEvent, Broker, BrokerStatement, Client, Insurer, Policy, PolicyChange, PolicyTerm,
                         Rate, Statement, StatementLine, audit, month_start)
from desk.roles import OWNERS, STAFF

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
]
LOGINS = [   # email, group, broker
    ('owner@demo.test', OWNERS, 'Olivia Owner'),
    ('owner2@demo.test', OWNERS, 'Omar Owner'),
    ('staff@demo.test', STAFF, None),
    ('bob@demo.test', None, 'Bob Broker'),
    ('hana@demo.test', None, 'Hana Ho'),
    ('priya@demo.test', None, 'Priya Patel'),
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
        p.add_argument('--month', help='Statement month YYYY-MM (default: last month)')
        p.add_argument('--approve', action='store_true', help='Approve the statement and build broker statements')
        p.add_argument('--reset', action='store_true', help="Delete the app's existing data first")

    def handle(self, month=None, approve=False, reset=False, **o):
        if not settings.DEBUG:
            raise CommandError('seed_demo only runs with DEBUG=1 (it is for local trials, never a real database).')
        if reset:
            for m in (AuditEvent, PolicyChange, BrokerStatement, Adjustment, StatementLine, Statement, PolicyTerm, Policy, Client,
                      Rate, Insurer, Broker):
                m.objects.all().delete()
            User.objects.filter(email__endswith='@demo.test').delete()
        elif PolicyTerm.objects.exists() or Statement.objects.exists():
            raise CommandError('The database already has policies. Use --reset to wipe it first '
                              '(login accounts you made yourself are kept).')
        for g in (OWNERS, STAFF):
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
        rows = self.statement_rows(brokers, m)
        self.queue(brokers, today)
        stmt = self.statement(rows, m, today)
        services.run_matching(stmt)
        self.chargeback(stmt)
        self.balance(stmt)
        self.stdout.write(self.style.SUCCESS('Sample data ready.'))
        self.stdout.write('Statement %s: %s' % (stmt.label, services.summary_text(stmt)))
        if approve:
            owner = User.objects.get(email='owner@demo.test')
            services.approve(stmt, owner, stmt.paid_on)
            self.stdout.write('Approved; %d broker statements built.' % BrokerStatement.objects.filter(statement=stmt).count())
        self.stdout.write('\nSign in at http://127.0.0.1:8000 (username = email, password %s):' % PASSWORD)
        for email, group, who in LOGINS:
            self.stdout.write('  %-18s %s' % (email, {OWNERS: 'owner', STAFF: 'office staff'}.get(group, 'broker: ' + str(who))))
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

    # ---------------------------------------------------------------- policies
    def client(self):
        for _ in range(100):
            n = self.rng.choice(BUSINESS) if self.rng.random() < .1 else '%s %s' % (self.rng.choice(FIRST), self.rng.choice(SURNAMES))
            if n not in self.used:
                self.used.add(n)
                return n
        return 'Client %d' % len(self.used)

    def term(self, broker, client, number, line, start, status, premium, kind=PolicyTerm.NBS, intake=None, **kw):
        c, _ = Client.objects.get_or_create(name=client)
        p = Policy.objects.filter(policy_number=number, line=line).first() if number else None
        if p is None:
            p = Policy.objects.create(client=c, insurer=self.rng.choice(self.ins), line=line, policy_number=number, broker=broker)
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
        """Head office's lines for month m, built to show every outcome."""
        rows, pend = [], []
        bob, hana, priya, sanjay = (brokers[n] for n in ('Bob Broker', 'Hana Ho', 'Priya Patel', 'Sanjay Shah'))
        olivia, gary = brokers['Olivia Owner'], brokers['Gary Gone']

        def add(insured, number, start, line, premium, txn='NBS', pct=None, exec_='House Account, Orangeville', emp=0.0):
            pct = PCT[line] if pct is None else pct
            self.inv += 1
            comm = round(premium * pct / 100 * (0.75 if not emp else emp / 100), 2)
            rows.append(dict(exec=exec_, insured=insured, policy=number, bill='DBI', invoice=str(self.inv),
                             eff=start.strftime('%m/%d/%Y'), lob=LOB[line], txn=txn, broker_pct=pct, emp_rate=emp,
                             premium=float(premium), commission=comm))

        def fmt(c):   # head office prints "Last, First"
            parts = c.split(' ')
            return '%s, %s' % (parts[-1], ' '.join(parts[:-1])) if len(parts) > 1 and not c.endswith(('Ltd.', 'Inc.')) else c

        # A: policies uploaded this month and earlier, paid on this statement
        plan = [(bob, 5), (hana, 4), (priya, 4), (sanjay, 3), (olivia, 3)]
        for b, n in plan:
            for i in range(n):
                line = self.rng.choice(list(PCT))
                start = m.replace(day=self.rng.randint(1, 27)) if i else add_months(m, -1).replace(day=self.rng.randint(1, 27))
                prem = self.rng.randrange(700, 5200, 25)
                c, num = self.client(), self.pnum(line)
                t = self.term(b, c, num, line, start, PolicyTerm.UPLOADED, prem, intake=month_start(start))
                add(fmt(c), num, start, line, prem)
                if b is hana:   # head office also lists her own amount in a memo section
                    add(fmt(c), num, start, line, prem, exec_='Hana Ho', emp=52.0)
        # B: renewals of last year's business that the system never knew about
        for b in (bob, priya, hana):
            line = self.rng.choice(list(PCT))
            c, num = self.client(), self.pnum(line)
            start = m.replace(day=self.rng.randint(2, 25))
            self.term(b, c, num, line, add_months(start, -12).replace(day=start.day), PolicyTerm.PAID, 1000)
            add(fmt(c), num, start, line, 1100, txn='RWL')
        # C: a change on an already paid policy and a cancellation
        past = list(PolicyTerm.objects.filter(status=PolicyTerm.PAID, broker__in=[bob, priya]).order_by('-term_start')[:2])
        for t in past:
            add(fmt(t.policy.client.name), t.policy.policy_number, m.replace(day=14), t.policy.line, -250 if t is past[0] else -900,
                txn='PCH' if t is past[0] else 'CAN')
        # a change on Gary's old policy: Gary has left, so it goes to the house
        gt = PolicyTerm.objects.filter(broker=gary, status=PolicyTerm.PAID).order_by('term_start').first()
        add(fmt(gt.policy.client.name), gt.policy.policy_number, m.replace(day=9), gt.policy.line, 120, txn='PCH')
        # D: a policy nobody in the system owns: held until someone assigns it
        add('Mystery Client', 'Z999001', m.replace(day=20), Policy.AUTO, 1500)
        return rows

    def queue(self, brokers, today):
        """Work in progress now: waiting, being processed by staff, uploaded, a lost renewal, and PCH requests."""
        from django.utils import timezone
        cur = month_start(today)
        now = timezone.now()
        staff = User.objects.get(email='staff@demo.test')
        owner = User.objects.get(email='owner@demo.test')
        bob, hana, priya, sanjay = (brokers[n] for n in ('Bob Broker', 'Hana Ho', 'Priya Patel', 'Sanjay Shah'))
        # (broker, status, line, premium, hours since it was added)
        for b, st, line, prem, hrs in [(bob, PolicyTerm.SUBMITTED, 'Auto', 1800, 3), (bob, PolicyTerm.SUBMITTED, 'Home', 2400, 30),
                                       (priya, PolicyTerm.SUBMITTED, 'Commercial', 5200, 52), (hana, PolicyTerm.PROCESSING, 'Auto', 1650, 20),
                                       (sanjay, PolicyTerm.PROCESSING, 'Home', 2100, 70), (priya, PolicyTerm.UPLOADED, 'Auto', 1400, 100)]:
            start = today + dt.timedelta(days=self.rng.randint(1, 14))
            t = self.term(b, self.client(), self.pnum(line) if st == PolicyTerm.UPLOADED else '', line, start, st, prem, intake=cur,
                          submitted_at=now - dt.timedelta(hours=hrs), source=PolicyTerm.APP)
            t.submitted_by = b.user
            if st == PolicyTerm.PROCESSING:
                t.picked_by, t.picked_at = staff, now - dt.timedelta(hours=hrs // 3)
            if st == PolicyTerm.UPLOADED:
                t.picked_by, t.picked_at, t.uploaded_by, t.uploaded_at = staff, now - dt.timedelta(hours=60), staff, now - dt.timedelta(hours=48)
            t.save()
            self.event(b.user, 'Added for upload', t, t.submitted_at, detail='%s · starts %s · premium $%s · broker %s' % (
                t.get_kind_display(), t.term_start.strftime('%b %-d, %Y'), '{:,.2f}'.format(t.premium), b),
                changes=[('Status', '', 'Waiting to upload')])
            if t.picked_at:
                self.event(staff, 'Picked up for upload', t, t.picked_at, changes=[('Status', 'Waiting to upload', 'Processing upload')])
            if t.uploaded_at:
                self.event(staff, 'Marked uploaded', t, t.uploaded_at, changes=[
                    ('Status', 'Processing upload', 'Uploaded'), ('Policy #', '', t.policy.policy_number)])
        self.term(sanjay, self.client(), self.pnum('Auto'), 'Auto', add_months(cur, -13).replace(day=10), PolicyTerm.LOST, 1200)
        # PCH requests on policies that are already uploaded or paid
        mine = list(PolicyTerm.objects.filter(status__in=[PolicyTerm.PAID, PolicyTerm.UPLOADED], broker__in=[bob, priya, hana])
                    .order_by('-term_start')[:4])
        asks = ['Add my daughter Maya as a named driver, effective next week.', 'New mailing address: 14 Elm St, Orangeville.',
                'Client wants to cancel effective Jan 5. Please send the cancellation form.', 'Increase contents coverage to $60,000.']
        for t, ask, st, hrs, urg in zip(mine, asks, ('submitted', 'processing', 'done', 'submitted'), (5, 26, 90, 55),
                                        ('red', 'yellow', 'green', 'yellow')):
            c = PolicyChange.objects.create(policy=t.policy, term=t, broker=t.broker, request=ask, status=st, urgency=urg,
                                            requested_by=t.broker.user or owner, requested_at=now - dt.timedelta(hours=hrs))
            self.event(c.requested_by, 'Requested a change (PCH)', c, c.requested_at, detail=ask,
                       changes=[('Urgency', '', c.get_urgency_display()), ('Status', '', 'Waiting')])
            if st in ('processing', 'done'):
                c.picked_by, c.picked_at = staff, now - dt.timedelta(hours=hrs - 4)
            if st == 'done':
                c.done_by, c.done_at, c.outcome = staff, now - dt.timedelta(hours=hrs - 20), 'Updated with the insurer, confirmation emailed.'
            c.save()
            if c.picked_at:
                self.event(staff, 'Picked up PCH', c, c.picked_at, changes=[('Status', 'Waiting', 'Processing')])
            if c.done_at:
                self.event(staff, 'Finished PCH', c, c.done_at, detail='Note: ' + c.outcome, changes=[('Status', 'Processing', 'Done')])

    def event(self, user, action, obj, when, **kw):
        """A history entry dated in the past, so the demo timeline reads naturally."""
        e = audit(user, action, obj, **kw)
        AuditEvent.objects.filter(pk=e.pk).update(at=when)

    # --------------------------------------------------------------- statement
    def statement(self, rows, m, today):
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=letter)
        c.setFont('Helvetica-Bold', 12)
        c.drawString(40, 750, 'SAMPLE head office statement (made-up data), %s' % m.strftime('%B %Y'))
        c.setFont('Helvetica', 8)
        y = 730
        for r in rows:
            c.drawString(40, y, '%-30s %-10s %s %-5s %9.2f %9.2f' % (r['insured'][:30], r['policy'], r['eff'], r['txn'], r['premium'], r['commission']))
            y -= 11
            if y < 40:
                c.showPage(); c.setFont('Helvetica', 8); y = 750
        c.save()
        s = Statement(month=m, paid_on=min(today, add_months(m, 1).replace(day=14)), overrides=Decimal('1850.00'),
                      eo_premium=Decimal('620.00'), voip=Decimal('85.71'), parsed=rows)
        s.pdf.save('sample-statement-%s.pdf' % m.strftime('%Y-%m'), ContentFile(buf.getvalue()), save=True)
        return s

    def chargeback(self, stmt):
        t = PolicyTerm.objects.filter(broker__name='Bob Broker', status=PolicyTerm.PAID).first()
        text = '%s | %s | -85.00 | Bob Broker\nUnknown Debtor | Q000111 | -40.00 | Priya Patel' % (
            t.policy.client.name, t.policy.policy_number)
        added, problems = services.add_ar_chargebacks(stmt, text, None)
        for p in problems:
            self.stderr.write('chargeback: %s' % p)

    def balance(self, stmt):
        """Enter the transfer total head office would have sent, so the check on the month page says Matches."""
        stmt.transfer_total = services.reconciliation(stmt)['expected_transfer']
        stmt.save(update_fields=['transfer_total'])
