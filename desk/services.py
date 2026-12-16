"""Payroll work done on the database: import a head office statement, match it, approve it, and build broker statements.

Flow for one month
  1. import_statement(): parse the PrdRpt PDF and store every row on the Statement.
  2. run_matching(): match the House Account lines to policy terms and work out pay. Can be re-run any time before
     approval (after adding a missing policy, assigning a held line or changing a rate). Hand assignments survive.
  3. approve(): owners only. Marks the matched terms paid with head office's figures, adds renewals head office paid
     that weren't in the system, then builds every broker's PDF statement.
"""
import calendar
import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .engine import matching, parser
from .importers import canon
from .history import money as _m, pct as _pc
from .models import (Adjustment, AuditEvent, Broker, BrokerStatement, Client, Policy, PolicyTerm, Statement,
                     StatementLine, audit, audit_event, month_start)

LINE_RATE = {'Auto': Decimal('0.125'), 'Home': Decimal('0.20'), 'Commercial': Decimal('0.15')}
INACTIVE_AFTER_MONTHS = 3
PENDING_MONTHS = getattr(settings, 'PENDING_MONTHS', 12)
D2 = Decimal('0.01')


def dec(x):
    return Decimal(str(round(x or 0, 2))).quantize(D2)


def add_months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return dt.date(y, m + 1, 1)


# ---------------------------------------------------------------- names

class Resolver:
    """Turn any spelling of a name (head office's, the sheets', an alias) into the Broker's name."""

    def __init__(self):
        self.by_key, self.brokers = {}, {}
        for b in Broker.objects.all():
            self.brokers[b.name] = b
            for n in [b.name, b.ho_producer_name] + b.alias_list():
                if n:
                    self.by_key.setdefault(self.key(n), b.name)

    @staticmethod
    def key(s):
        return re.sub(r'\s+', ' ', (s or '').strip().lower())

    def __call__(self, name):
        k = self.key(name)
        if not k:
            return ''
        return self.by_key.get(k) or canon(name)

    def broker(self, name):
        return self.brokers.get(self(name))


# ---------------------------------------------------------------- statement import and matching

def parse_statement_pdf(path):
    rows = parser.parse_pdf(path)
    if not any((r['exec'] or '').startswith('House') for r in rows):
        raise ValueError('No House Account lines found. Is this the head office commission statement (PrdRpt)?')
    return rows


def terms_for_matching(upto_month=None):
    qs = PolicyTerm.objects.select_related('policy__client', 'broker', 'policy').order_by('id')
    out = []
    for t in qs.iterator(chunk_size=2000):
        line = t.policy.line
        out.append(dict(
            id=t.id, tabkey=(t.intake_month.year, t.intake_month.month), rownum=t.id, paid=t.status == PolicyTerm.PAID,
            repc=t.broker.name if t.broker_id else '', status=t.kind, name1=t.policy.client.name, name2='',
            start=t.term_start.strftime('%m/%d/%Y') if t.term_start else '',
            premium=float(t.premium) if t.premium is not None else None,
            policy_type='' if line == Policy.OTHER else line, pol=t.policy.policy_number, notes=t.notes))
    return out


def rate_card(on):
    card = {}
    for b in Broker.objects.filter(role=Broker.BROKER):
        r = b.current_rate(on)
        if r is not None:
            card[b.name] = float(r)
    return card


def build_rates(stmt, resolve):
    owners = list(Broker.objects.filter(role=Broker.OWNER).values_list('name', flat=True))
    house = house_broker().name
    end = add_months(stmt.month, 1) - dt.timedelta(days=1)
    return matching.Rates(stmt.parsed, resolve, rate_card(end), owners, house=house), owners, house


def inactive_check(stmt):
    cutoff = add_months(stmt.month, -INACTIVE_AFTER_MONTHS)
    recent = set(PolicyTerm.objects.filter(intake_month__gte=cutoff).values_list('broker__name', flat=True))
    flagged_off = set(Broker.objects.filter(active=False).values_list('name', flat=True))
    return lambda b: b in flagged_off or b not in recent


def house_broker():
    b = Broker.objects.filter(role=Broker.HOUSE).first()
    if not b:
        b = Broker.objects.create(name='House', role=Broker.HOUSE)
    return b


@transaction.atomic
def run_matching(stmt, user=None):
    if stmt.is_approved:
        raise ValueError('This statement is approved; its matching is final.')
    resolve = Resolver()
    rates, owners, house = build_rates(stmt, resolve)
    cur = (stmt.month.year, stmt.month.month)
    lines = matching.reconcile(stmt.parsed, terms_for_matching(), cur, resolve, rates, inactive_check(stmt),
                               house=house, owners=owners)
    keep = {l.sid: (l.override_broker_id, l.override_note) for l in stmt.lines.exclude(override_broker=None)}
    stmt.lines.all().delete()
    brokers = {b.name: b for b in Broker.objects.all()}
    objs = []
    for s in lines:
        ob = keep.get(s['sid'])
        if ob:
            b = Broker.objects.get(pk=ob[0])
            s['rep'], s['bucket'] = b.name, ('M' if s['bucket'] == 'D' else s['bucket'])
            s['flags'].append('Broker assigned by hand' + (': ' + ob[1] if ob[1] else ''))
            matching.apply_pay(s, rates)
        objs.append(StatementLine(
            statement=stmt, sid=s['sid'], insured=s['insured'][:200], policy_number=s['policy'][:40], bill=s['bill'],
            invoice=s['invoice'], eff=dt.datetime.strptime(s['eff'], '%m/%d/%Y').date(), lob=s['lob'], txn=s['txn'],
            broker_pct=Decimal(str(s['broker_pct'])), premium=dec(s['premium']), commission=dec(s['commission']),
            ho_producer=s.get('memo_exec') or '', bucket=s['bucket'], match_how=s['match_how'][:80],
            term_id=s['term_id'], broker=brokers.get(s['rep']), sheet_broker=brokers.get(s['orig_rep']),
            split=Decimal(str(round(s['split'], 4))) if s['split'] is not None else None,
            split_source=s['split_source'][:80], producer_pay=dec(s['producer_pay']), house_keep=dec(s['house_keep']),
            flags='\n'.join(s['flags']), override_broker_id=ob[0] if ob else None, override_note=ob[1] if ob else ''))
    StatementLine.objects.bulk_create(objs, batch_size=500)
    stmt.commissions = dec(sum(s['commission'] for s in lines))
    stmt.save(update_fields=['commissions'])
    audit(user, 'Matched statement lines', stmt, detail=summary_text(stmt))
    return stmt


def summary_text(stmt):
    """e.g. '431 Paid · 4 Reversed · 40 Added · 733 PCH · 8 Held' (names, as on the payroll page)."""
    c = bucket_counts(stmt)
    names = dict(StatementLine.BUCKETS)
    return ' · '.join('%d %s' % (c[k], names[k]) for k in ('A', 'A0', 'B', 'C', 'D', 'M') if c.get(k))


def bucket_counts(stmt):
    out = defaultdict(int)
    for b in stmt.lines.values_list('bucket', flat=True):
        out[b] += 1
    return dict(out)


def assign_line(line, broker, note, user):
    """Give a held (or wrongly matched) line to a broker by hand, then re-run the month's matching."""
    line.override_broker, line.override_note = broker, note
    line.save(update_fields=['override_broker', 'override_note'])
    audit(user, 'Gave a held line to a broker', line.statement, detail='%s %s · $%s commission%s' % (
        line.insured, line.policy_number, '{:,.2f}'.format(line.commission), ' · note: %s' % note if note else ''),
        changes=[('Broker', '', str(broker))])
    run_matching(line.statement, user)


def clear_assignment(line, user):
    line.override_broker, line.override_note = None, ''
    line.save(update_fields=['override_broker', 'override_note'])
    audit(user, 'Took back a hand-assigned line', line.statement, detail='%s %s' % (line.insured, line.policy_number))
    run_matching(line.statement, user)


def add_ar_chargebacks(stmt, text, user):
    """One per line: client | policy # | balance | head office account executive. Charged to the policy's broker,
    else the account executive. Returns (added, problems)."""
    resolve, added, problems = Resolver(), [], []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        parts = [p.strip() for p in raw.split('|')]
        if len(parts) < 3:
            problems.append('"%s": need client | policy # | balance | account executive' % raw.strip())
            continue
        client, pol, bal = parts[0], parts[1], parts[2]
        exec_ = parts[3] if len(parts) > 3 else ''
        try:
            amount = Decimal(bal.replace('$', '').replace(',', ''))
        except Exception:
            problems.append('"%s": balance is not a number' % raw.strip())
            continue
        key = matching.norm(pol)
        t = None
        if len(key) >= 4:
            t = (PolicyTerm.objects.filter(policy__policy_number__iexact=pol).exclude(broker=None)
                 .order_by('-intake_month', '-id').first())
        b = t.broker if t else resolve.broker(exec_)
        if not b:
            problems.append('"%s": policy not found and "%s" is not a broker' % (raw.strip(), exec_))
            continue
        how = 'policy owner' if t else 'head office account executive'
        a = Adjustment.objects.create(statement=stmt, broker=b, kind=Adjustment.AR_CHARGEBACK, amount=-abs(amount),
                                      description='AR charge-back: %s %s (%s)' % (client.title(), pol, how), created_by=user)
        added.append(a)
    if added:
        audit(user, 'Added AR charge-backs', stmt, detail='; '.join('%s $%s (%s)' % (a.broker, '{:,.2f}'.format(a.amount), a.description) for a in added))
    return added, problems


# ---------------------------------------------------------------- totals

def broker_totals(stmt):
    """[{broker, lines, pay, adjustments, net}] for every broker with pay or adjustments, largest first."""
    pay = defaultdict(lambda: Decimal('0'))
    n = defaultdict(int)
    for b, p in stmt.lines.exclude(bucket='D').exclude(broker=None).values_list('broker', 'producer_pay'):
        pay[b] += p
        n[b] += 1
    adj = defaultdict(lambda: Decimal('0'))
    for b, a in stmt.adjustments.values_list('broker', 'amount'):
        adj[b] += a
    brokers = Broker.objects.in_bulk(set(pay) | set(adj))
    out = []
    for bid, b in brokers.items():
        if b.role == Broker.HOUSE:
            continue
        out.append(dict(broker=b, lines=n[bid], pay=pay[bid], adjustments=adj[bid], net=pay[bid] + adj[bid]))
    out.sort(key=lambda x: -x['net'])
    return out


def reconciliation(stmt):
    agg = stmt.lines.aggregate(c=Sum('commission'))
    comm = agg['c'] or Decimal('0')
    held = stmt.lines.filter(bucket='D').aggregate(c=Sum('commission'))['c'] or Decimal('0')
    pay = stmt.lines.exclude(bucket='D').aggregate(p=Sum('producer_pay'))['p'] or Decimal('0')
    house = stmt.lines.exclude(bucket='D').aggregate(h=Sum('house_keep'))['h'] or Decimal('0')
    ar = -(stmt.adjustments.filter(kind=Adjustment.AR_CHARGEBACK).aggregate(a=Sum('amount'))['a'] or Decimal('0'))
    expected = comm + stmt.overrides - ar - stmt.eo_premium - stmt.voip - stmt.other_deductions
    q = lambda x: Decimal(x).quantize(D2)
    comm, pay, house, held, ar, expected = q(comm), q(pay), q(house), q(held), q(ar), q(expected)
    return dict(commission=comm, broker_pay=pay, house_keep=house, held=held, ar=ar, overrides=stmt.overrides,
                eo=stmt.eo_premium, voip=stmt.voip, other=stmt.other_deductions, expected_transfer=expected,
                transfer=stmt.transfer_total, transfer_ok=abs(expected - stmt.transfer_total) < Decimal('0.05'),
                split_ok=abs(pay + house + held - comm) < Decimal('0.05'), split_total=pay + house + held,
                transfer_diff=expected - stmt.transfer_total,
                adjustments=stmt.adjustments.aggregate(a=Sum('amount'))['a'] or Decimal('0'))


# ---------------------------------------------------------------- approval

@transaction.atomic
def approve(stmt, user, paid_on=None):
    """Make the month final: terms paid on this statement become Paid with head office's figures, renewals head office
    paid that weren't in the system are added, then every broker statement is built."""
    if stmt.is_approved:
        raise ValueError('Already approved.')
    if not stmt.lines.exists():
        raise ValueError('Run matching first.')
    lines = list(stmt.lines.select_related('term__policy', 'broker'))
    by_term = defaultdict(list)
    for l in lines:
        if l.bucket == 'A' and l.term_id:
            by_term[l.term_id].append(l)
    events = []                    # one history entry per policy touched, written together at the end
    for tid, ls in by_term.items():
        t = ls[0].term
        prem = sum((l.premium for l in ls if l.premium > 0), Decimal('0'))
        pcts = {l.broker_pct for l in ls}
        before = (t.get_status_display(), t.premium, t.commission_rate)
        t.status, t.paid_statement = PolicyTerm.PAID, stmt
        if prem:
            t.premium = prem
        if len(pcts) == 1:
            t.commission_rate = (list(pcts)[0] / 100).quantize(Decimal('0.0001'))
        t.save()
        events.append(audit_event(user, 'Paid on head office statement', t,
                                  detail='%s payroll · broker pay %s' % (stmt.label, _m(sum((l.producer_pay for l in ls), Decimal('0')))),
                                  changes=[('Status', before[0], t.get_status_display()),
                                           ('Premium', _m(before[1]), _m(t.premium)),
                                           ('Commission rate', _pc(before[2]), _pc(t.commission_rate))]))
        ho = ls[0].policy_number
        p = t.policy
        if ho and matching.norm(ho) != matching.norm(p.policy_number):
            old = p.policy_number
            p.policy_number = ho
            p.save(update_fields=['policy_number'])
            audit(user, 'Policy # updated from head office', p, detail='As printed on the %s statement' % stmt.label,
                  changes=[('Policy #', old, ho)])
    # renewals / new terms head office paid that weren't in the system: one new term per policy group
    groups = defaultdict(list)
    for l in lines:
        if l.bucket == 'B':
            groups[(matching.norm(l.policy_number), l.term_id)].append(l)
    for (pk, tid), ls in groups.items():
        prior = ls[0].term
        broker = ls[0].broker
        pos = [l for l in ls if l.premium > 0] or ls
        prem = sum((l.premium for l in pos), Decimal('0'))
        pcts = {l.broker_pct for l in ls}
        start = min(l.eff for l in ls)
        policy = prior.policy if prior else None
        if policy is None or matching.polrel(pk, matching.norm(policy.policy_number)) == 'different':
            client = prior.policy.client if prior else Client.objects.create(name=ls[0].insured)
            policy = Policy.objects.create(client=client, insurer=prior.policy.insurer if prior else None,
                                           line=matching.line_type(ls[0].lob), policy_number=ls[0].policy_number,
                                           broker=broker or house_broker())
        nt = PolicyTerm.objects.create(
            policy=policy, broker=broker, kind=ls[0].txn if ls[0].txn in ('NBS', 'RWL', 'REW') else 'RWL',
            status=PolicyTerm.PAID, term_start=start, term_end=None, premium=prem or None,
            commission_rate=(list(pcts)[0] / 100).quantize(Decimal('0.0001')) if len(pcts) == 1 else None,
            intake_month=stmt.month, renewal_of=prior, paid_statement=stmt, source=PolicyTerm.STATEMENT,
            notes='Renewal added from the %s head office statement' % stmt.month.strftime('%b %Y'),
            submitted_by=None)
        StatementLine.objects.filter(pk__in=[l.pk for l in ls]).update(created_term=nt)
        events.append(audit_event(user, 'Added from head office statement', nt,
                                  detail='Head office paid this %s on the %s statement; it was not in the app · broker %s' % (
                                      nt.get_kind_display().lower(), stmt.label, broker or '-'),
                                  changes=[('Status', '', nt.get_status_display()), ('Premium', '', _m(nt.premium))]))
        if broker and policy.broker_id != broker.id:
            policy.broker = broker
            policy.save(update_fields=['broker'])
    stmt.status, stmt.approved_by, stmt.approved_at = Statement.APPROVED, user, timezone.now()
    if paid_on:
        stmt.paid_on = paid_on
    stmt.save()
    audit(user, 'Approved payroll', stmt, detail=summary_text(stmt))
    AuditEvent.objects.bulk_create(events)
    build_broker_statements(stmt)
    return stmt


# ---------------------------------------------------------------- broker statements

def _pct(x, short=False):
    if x is None:
        return ''
    s = '%.2f' % (float(x) * 100)
    return (s.rstrip('0').rstrip('.') if short else s) + '%'


def _row(month, status, client, start, line, insurer, pol, premium, rate, total, pay, pay_status, note='', key=0):
    return dict(_k=key, month=month, status=status, client=client,
                start='%d/%d/%d' % (start.month, start.day, start.year) if start else '',
                policy=line, insurer=insurer, pol=pol, premium=float(premium) if premium is not None else None,
                rate=rate, total=float(total) if total is not None else None, pay=float(pay) if pay is not None else None,
                pay_status=pay_status, note=note)


def broker_rate_label(stmt, broker, lines):
    if broker.role == Broker.OWNER:
        return '75%'
    sp = [l.split for l in lines if l.split is not None]
    if sp:
        from collections import Counter
        return _pct(Counter(sp).most_common(1)[0][0], short=True)
    r = broker.current_rate(add_months(stmt.month, 1) - dt.timedelta(days=1))
    return _pct(r, short=True) if r is not None else ''


def pending_estimate(t, split):
    if t.premium is None or split is None:
        return None, None, None
    lr = t.commission_rate or LINE_RATE.get(t.policy.line)
    if lr is None:
        return lr, None, None
    total = (t.premium * lr).quantize(D2)
    return lr, total, (total * Decimal(str(split))).quantize(D2)


def broker_statement_data(stmt, broker):
    """The lines.json the locked statement layout reads: current, earlier_paid, earlier_pending, box."""
    M = stmt.month
    mname = M.strftime('%B')
    lines = list(stmt.lines.filter(broker=broker).exclude(bucket='D').select_related('term__policy__client',
                                                                                     'term__policy__insurer'))
    adj = list(stmt.adjustments.filter(broker=broker))
    pay_total = sum((l.producer_pay for l in lines), Decimal('0')) + sum((a.amount for a in adj), Decimal('0'))
    POS, NEG = ('Received', 'Refund needed') if pay_total < 0 else ('Paid', 'Refunded')
    rate_label = broker_rate_label(stmt, broker, lines)
    split = None
    if rate_label:
        split = float(rate_label.rstrip('%')) / 100

    def status_of(p):
        return POS if p >= 0 else NEG

    current, earlier_paid, box = [], [], []
    paid_by_term = defaultdict(list)
    for l in lines:
        if l.bucket == 'A' and l.term_id:
            paid_by_term[l.term_id].append(l)
    earlier_by_month = defaultdict(lambda: Decimal('0'))
    this_month_total = Decimal('0')
    # terms paid on this statement
    for tid, ls in paid_by_term.items():
        t = ls[0].term
        p = t.policy
        prem = sum((l.premium for l in ls if l.premium > 0), Decimal('0')) or sum((l.premium for l in ls), Decimal('0'))
        tot = sum((l.total_commission for l in ls), Decimal('0'))
        pay = sum((l.producer_pay for l in ls), Decimal('0'))
        pcts = {l.broker_pct for l in ls}
        rate = _pct(list(pcts)[0] / 100) if len(pcts) == 1 else (_pct(tot / prem) if prem else '')
        mlabel = t.intake_month.strftime('%B')
        row = _row(mlabel, t.kind, p.client.name, t.term_start, p.line, p.insurer.name if p.insurer else '',
                   ls[0].policy_number, prem, rate, tot, pay, status_of(pay), key=t.id)
        if t.intake_month >= M:
            current.append(row)
            this_month_total += pay
        else:
            earlier_paid.append((t.intake_month, row))
            earlier_by_month[t.intake_month] += pay
    # renewals added and changes/cancellations: one row per statement line
    for l in lines:
        if l.bucket in ('B', 'C', 'M'):
            t = l.created_term or l.term
            p = t.policy if t else None
            ins = p.insurer.name if p and p.insurer else ''
            current.append(_row(mname, l.txn, l.insured, l.eff, matching.line_type(l.lob), ins, l.policy_number,
                                l.premium, _pct(l.broker_pct / 100), l.total_commission, l.producer_pay,
                                status_of(l.producer_pay), key=10 ** 9 + l.sid))
            this_month_total += l.producer_pay
    # still pending: this month's open terms go in 'current' as Pending, earlier ones in earlier_pending
    oldest = add_months(M, -PENDING_MONTHS)
    pend = (PolicyTerm.objects.filter(broker=broker, status__in=PolicyTerm.OPEN, intake_month__lte=M,
                                      intake_month__gte=oldest)
            .exclude(id__in=list(paid_by_term)).select_related('policy__client', 'policy__insurer')
            .order_by('intake_month', 'id'))
    earlier_pending = []
    for t in pend:
        p = t.policy
        lr, tot, pay = pending_estimate(t, split)
        row = _row(t.intake_month.strftime('%B'), t.kind, p.client.name, t.term_start, p.line,
                   p.insurer.name if p.insurer else '', p.policy_number, t.premium, _pct(lr), tot, pay, 'Pending', key=t.id)
        (current if t.intake_month == M else earlier_pending).append(row)
    order = {'NBS': 0, 'RWL': 1, 'REW': 2, 'REI': 2, 'RII': 2, 'PCH': 3, 'PAD': 4, 'XLC': 5}
    # paid first, then pending; each by policy status; within a status in the order the policies came in, so a
    # client's auto and home stay together (the same two-level sort as the Brokers sheet)
    current.sort(key=lambda r: (r['pay_status'] == 'Pending', order.get(r['status'], 6), r['_k']))
    earlier_paid.sort(key=lambda mr: (mr[0], order.get(mr[1]['status'], 6), mr[1]['_k']))
    for m in sorted(earlier_by_month):
        box.append(dict(label=m.strftime('%b'), amount=float(earlier_by_month[m])))
    box.append(dict(label=M.strftime('%b'), amount=float(this_month_total)))
    for a in adj:
        box.append(dict(label=a.description, amount=float(a.amount)))
    box.append(dict(label='Total', amount=float(round(pay_total, 2))))
    return dict(tab=broker.name, month=mname, current=current, earlier_paid=[r for _, r in earlier_paid],
                earlier_pending=earlier_pending, box=box), rate_label, pay_total


ENGINE = os.path.join(os.path.dirname(__file__), 'engine', 'make_statement.py')


def render_pdf(data, broker_name, period, date_text, rate_label):
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, 'lines.json'), os.path.join(d, 'out.pdf')
        json.dump(data, open(src, 'w'))
        subprocess.run([sys.executable, ENGINE, src, out, '--broker', broker_name, '--period', period,
                        '--date', date_text, '--rate', rate_label or ''], check=True, capture_output=True)
        return open(out, 'rb').read()


def statement_brokers(stmt):
    ids = set(stmt.lines.exclude(bucket='D').exclude(broker=None).values_list('broker', flat=True))
    ids |= set(stmt.adjustments.values_list('broker', flat=True))
    ids |= set(PolicyTerm.objects.filter(intake_month=stmt.month).exclude(broker=None).values_list('broker', flat=True))
    return Broker.objects.filter(id__in=ids).exclude(role=Broker.HOUSE).order_by('name')


def safe_name(s):
    return re.sub(r'[^A-Za-z0-9 ._-]+', '', s).strip()


def build_broker_statements(stmt):
    period = stmt.label
    paid_on = stmt.paid_on or timezone.localdate()
    date_text = '%s %d, %d' % (paid_on.strftime('%B'), paid_on.day, paid_on.year)
    made = []
    for b in statement_brokers(stmt):
        data, rate_label, total = broker_statement_data(stmt, b)
        pdf = render_pdf(data, b.name, period, date_text, rate_label)
        bs, _ = BrokerStatement.objects.update_or_create(statement=stmt, broker=b, defaults=dict(total=total))
        if bs.pdf:
            bs.pdf.delete(save=False)
        bs.pdf.save('%s - %s.pdf' % (safe_name(b.name), period), ContentFile(pdf), save=True)
        made.append(bs)
    return made


def statements_zip(stmt):
    buf = io.BytesIO()
    folder = '%s broker statements' % stmt.label
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for bs in stmt.broker_statements.select_related('broker'):
            if bs.pdf:
                z.writestr('%s/%s - %s.pdf' % (folder, safe_name(bs.broker.name), stmt.label), bs.pdf.read())
    return folder + '.zip', buf.getvalue()


# ---------------------------------------------------------------- renewals

def renewals_due(month):
    """Paid or uploaded terms whose renewal date falls in `month` and that have no next term yet."""
    from django.db.models import Exists, OuterRef
    start, end = month_start(month), add_months(month, 1)
    later = PolicyTerm.objects.filter(policy=OuterRef('policy'), term_start__gt=OuterRef('term_start'))
    return (PolicyTerm.objects.filter(term_end__gte=start, term_end__lt=end,
                                      status__in=[PolicyTerm.PAID, PolicyTerm.UPLOADED])
            .filter(renewals__isnull=True).exclude(Exists(later))
            .exclude(kind__in=['XLC', 'PCH', 'CORRECTION', 'PAD'])
            .select_related('policy__client', 'policy__insurer', 'broker').order_by('term_end'))


@transaction.atomic
def create_expected_renewals(month, user=None):
    made = []
    for t in renewals_due(month):
        if t.policy.terms.filter(term_start__gte=t.term_end).exists():
            continue
        nt = PolicyTerm.objects.create(
            policy=t.policy, broker=t.policy.broker if t.policy.broker.role != Broker.HOUSE else t.broker,
            kind=PolicyTerm.RWL, status=PolicyTerm.EXPECTED, term_start=t.term_end, term_end=None,
            premium=t.premium, intake_month=month_start(t.term_end), renewal_of=t, source=PolicyTerm.APP,
            submitted_by=user if user and user.is_authenticated else None)
        made.append(nt)
    if made:
        AuditEvent.objects.create(user=user if user and user.is_authenticated else None, action='created renewals',
                                  object_type='Month', object_id=month.strftime('%Y-%m'),
                                  detail='%d expected renewals' % len(made))
    return made


def open_terms_for(user_broker=None):
    qs = PolicyTerm.objects.filter(status__in=PolicyTerm.OPEN)
    if user_broker is not None:
        qs = qs.filter(broker=user_broker)
    return qs


@transaction.atomic
def merge_brokers(src, dst, user=None):
    """Two records for one person (e.g. 'Mahendar' and 'Mahender Singh Malik'): move everything to `dst`,
    keep `src`'s name as an alias, then delete `src`."""
    if src.pk == dst.pk:
        raise ValueError('Pick a different broker.')
    if BrokerStatement.objects.filter(broker=src, statement__broker_statements__broker=dst).exists():
        raise ValueError('Both have a statement for the same month. Merge before approving, or ask for help.')
    n = PolicyTerm.objects.filter(broker=src).update(broker=dst)
    Policy.objects.filter(broker=src).update(broker=dst)
    StatementLine.objects.filter(broker=src).update(broker=dst)
    StatementLine.objects.filter(sheet_broker=src).update(sheet_broker=dst)
    StatementLine.objects.filter(override_broker=src).update(override_broker=dst)
    Adjustment.objects.filter(broker=src).update(broker=dst)
    BrokerStatement.objects.filter(broker=src).update(broker=dst)
    names = set(dst.alias_list()) | set(src.alias_list()) | {src.name}
    if src.ho_producer_name and not dst.ho_producer_name:
        dst.ho_producer_name = src.ho_producer_name
    if src.user_id and not dst.user_id:
        dst.user_id, src.user_id = src.user_id, None
        src.save(update_fields=['user'])
    dst.aliases = '\n'.join(sorted(a for a in names if a.lower() != dst.name.lower()))
    dst.save()
    if not dst.rates.exists():
        src.rates.update(broker=dst)
    audit(user, 'Merged brokers', dst, detail='%s merged into %s · %d policy terms moved' % (src.name, dst.name, n))
    src.delete()
    return n


def email_statements(stmt, user=None):
    """Email each broker who has an email address their PDF. Returns (sent, skipped names)."""
    from django.core.mail import EmailMessage
    sent, skipped = 0, []
    for bs in stmt.broker_statements.select_related('broker'):
        to = bs.broker.email or (bs.broker.user.email if bs.broker.user_id else '')
        if not to or not bs.pdf:
            skipped.append(bs.broker.name)
            continue
        m = EmailMessage('Commission statement: %s' % stmt.label,
                         'Hello %s,\n\nYour commission statement for %s is attached.\n\n%s\n' % (
                             bs.broker.name.split()[0], stmt.label, settings.BRANCH_NAME),
                         settings.DEFAULT_FROM_EMAIL, [to])
        m.attach('%s - %s.pdf' % (safe_name(bs.broker.name), stmt.label), bs.pdf.read(), 'application/pdf')
        m.send(fail_silently=False)
        sent += 1
    audit(user, 'Emailed broker statements', stmt, detail='%d sent · no email address for: %s' % (sent, ', '.join(skipped) or 'none'))
    return sent, skipped
