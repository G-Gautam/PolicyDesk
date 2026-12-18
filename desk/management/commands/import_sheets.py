"""Load the history from the AR Daily Account and Brokers 2026 exports, once, when switching over to the app.

    python manage.py import_sheets AR_Daily_Account.txt Brokers_2026.txt --rate "Sanjeev Malik=0.25" --rate "Dilpreet=0.25"

Every month tab becomes policy terms (paid or not, as ticked in the sheet); brokers and their rate card come from
the Brokers export. Run it on an empty database. It refuses to run twice unless --replace is given."""
import datetime as dt
import re
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from desk import importers as I
from desk.models import Broker, Client, Insurer, Policy, PolicyTerm, Rate, AuditEvent, default_rep


def pdate(s):
    for f in ('%m/%d/%Y', '%m/%d/%y', '%Y-%m-%d', '%B %d, %Y', '%b %d, %Y'):
        try:
            return dt.datetime.strptime((s or '').strip(), f).date()
        except ValueError:
            pass
    return None


class Command(BaseCommand):
    help = 'Import policy history and brokers from the Google Sheets exports (one-time switch-over).'

    def add_arguments(self, p):
        p.add_argument('ar_export')
        p.add_argument('brokers_export')
        p.add_argument('--rate', action='append', default=[], help='"Broker name=0.25": overrides the Brokers export')
        p.add_argument('--rates-from', default='2023-01-01', help='Date the imported rate card starts')
        p.add_argument('--replace', action='store_true', help='Delete imported terms first (app-entered data is kept)')
        p.add_argument('--close-before', help='YYYY-MM: unpaid terms from before this month are imported as Lost, so the '
                                              'open list starts clean. Head office paying one later still matches it.')

    def handle(self, ar_export, brokers_export, rate, rates_from, replace, close_before=None, **o):
        self.close_before = dt.date.fromisoformat(close_before + '-01') if close_before else None
        read = lambda f: open(f, encoding='utf-8', errors='replace', newline='').read()
        rows = I.load_ar(read(ar_export))
        card = I.brokers_rates(read(brokers_export))
        for r in rate:
            name, _, v = r.partition('=')
            card[I.canon(name)] = float(v)
        if not rows:
            raise CommandError('No month tabs found in %s' % ar_export)
        if PolicyTerm.objects.filter(source=PolicyTerm.IMPORT).exists():
            if not replace:
                raise CommandError('History was already imported. Use --replace to load it again.')
        with transaction.atomic():
            if replace:
                PolicyTerm.objects.filter(source=PolicyTerm.IMPORT).delete()
                Policy.objects.filter(terms__isnull=True).delete()
                Client.objects.filter(policies__isnull=True).delete()
            self.load(rows, card, dt.date.fromisoformat(rates_from))

    def load(self, rows, card, rates_from):
        # brokers: every name in the sheets, the confirmed aliases, owners and the house account
        aliases = defaultdict(set)
        for k, v in I.CANON.items():
            aliases[v].add(k)
        for r in rows:
            c = I.canon(r['rep'])
            if c and r['rep'].strip().lower() != c.lower():
                aliases[c].add(r['rep'].strip())
        for tab, name in I.BROKERS_TAB.items():
            aliases[name].add(tab)
        names = set(aliases) | {I.canon(r['rep']) for r in rows if r['rep'].strip()} | set(card)
        brokers = {}
        for n in sorted(names):
            role = Broker.OWNER if n in I.OWNERS else Broker.HOUSE if n == I.HOUSE else Broker.BROKER
            b, _ = Broker.objects.get_or_create(name=n, defaults=dict(role=role))
            have = set(b.alias_list())
            extra = sorted(a for a in aliases.get(n, ()) if a not in have and a.lower() != n.lower())
            if extra:
                b.aliases = '\n'.join(sorted(have) + extra)
                b.save(update_fields=['aliases'])
            brokers[n] = b
        house = Broker.objects.filter(role=Broker.HOUSE).first() or Broker.objects.create(name=I.HOUSE, role=Broker.HOUSE)
        brokers[house.name] = house
        for n, v in card.items():
            b = brokers.get(n) or Broker.objects.create(name=n)
            brokers[n] = b
            if not b.rates.exists():
                Rate.objects.create(broker=b, rate=Decimal(str(v)), effective_from=rates_from, note='Imported from Brokers 2026')
        # brokers with no rows since this date are marked inactive (their lines go to the house anyway)
        last = {}
        for r in rows:
            c = I.canon(r['rep'])
            if c:
                last[c] = max(last.get(c, (0, 0)), r['tabkey'])
        newest = max(r['tabkey'] for r in rows)
        cut = (newest[0] * 12 + newest[1] - 1 - 3)
        for n, b in brokers.items():
            if b.role == Broker.BROKER and n in last and (last[n][0] * 12 + last[n][1] - 1) < cut:
                b.active = False
                b.save(update_fields=['active'])

        insurers = {}
        clients = {}
        policies = {}
        terms = []
        latest_owner = {}
        drep = default_rep()
        for r in rows:
            name = ' '.join(x for x in (r['name1'], r['name2']) if x).strip() or '(no name)'
            cust = r['cust'].strip()
            ck = (cust or None, name.lower()) if cust else (None, name.lower())
            client = clients.get(ck)
            if client is None:
                client = clients[ck] = Client.objects.create(name=name[:200], customer_number=cust[:30])
            ins_name = I.insurer_name(r['insurer'])
            ins = None
            if ins_name:
                ins = insurers.get(ins_name.lower())
                if ins is None:
                    ins = insurers[ins_name.lower()] = Insurer.objects.get_or_create(name=ins_name[:80])[0]
            line = I.ptype(r) or Policy.OTHER
            pk = I.norm(r['pol'])
            key = (pk, line) if len(pk) >= 4 else ('#' + name.lower(), line, ins_name.lower(), r['pol'].strip())
            rep = I.canon(r['rep'])
            b = brokers.get(rep) if rep else None
            account_rep = drep
            if b is not None and b.parent_id:                 # a child broker: the parent is the account exec
                b, account_rep = b.parent, b.user
            pol = policies.get(key)
            if pol is None:
                pol = policies[key] = Policy(client=client, insurer=ins, line=line, policy_number=r['pol'].strip()[:40],
                                             broker=b or house)
            if b:
                latest_owner[key] = b
            y, m = r['tabkey']
            start = pdate(r['start'])
            note = r['notes']
            if r['paid_on']:
                note = (note + '\n' if note else '') + 'Paid on: ' + r['paid_on']
            terms.append((key, dict(
                broker=b, account_rep=account_rep, kind=r['status'][:20], term_start=start or dt.date(y, m, 1),
                status=PolicyTerm.PAID if r['paid'] else (PolicyTerm.UPLOADED if r['pol'].strip() else PolicyTerm.SUBMITTED),
                premium=Decimal(str(round(r['premium'], 2))) if r['premium'] is not None else None,
                commission_rate=Decimal(str(round(r['rate'], 4))) if r['rate'] is not None and abs(r['rate']) < 10 else None,
                intake_month=dt.date(y, m, 1), notes=note, source=PolicyTerm.IMPORT,
                source_ref='%s row %d' % (r['tab'], r['rownum']))))
        for key, p in policies.items():
            if key in latest_owner:
                p.broker = latest_owner[key]
        Policy.objects.bulk_create(policies.values(), batch_size=1000)
        objs = []
        for key, d in terms:
            t = PolicyTerm(policy=policies[key], **d)
            try:
                t.term_end = t.term_start.replace(year=t.term_start.year + 1)
            except ValueError:
                t.term_end = t.term_start + dt.timedelta(days=365)
            objs.append(t)
        closed = 0
        if self.close_before:
            for t in objs:
                if t.status != PolicyTerm.PAID and t.intake_month < self.close_before:
                    t.status, closed = PolicyTerm.LOST, closed + 1
                    t.notes = (t.notes + '\n' if t.notes else '') + 'Unpaid in the AR sheet when imported; closed as lost.'
        PolicyTerm.objects.bulk_create(objs, batch_size=1000)   # ids follow the sheet order the matching relies on
        if closed:
            self.stdout.write('%d unpaid terms from before %s imported as Lost' % (closed, self.close_before.strftime('%B %Y')))
        AuditEvent.objects.create(action='imported sheets', object_type='Import', object_id='-',
                                  detail='%d terms, %d policies, %d clients, %d brokers' % (
                                      len(objs), len(policies), len(clients), len(brokers)))
        self.stdout.write(self.style.SUCCESS('Imported %d terms, %d policies, %d clients, %d brokers (%d inactive), %d rates' % (
            len(objs), len(policies), len(clients), len(brokers),
            Broker.objects.filter(active=False).count(), Rate.objects.count())))
