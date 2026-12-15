"""Match head office statement lines to policy terms, classify them and work out pay.

This is the payroll skill's reconcile.py turned into a function, so the app and the skill behave the same.
It works on plain dicts so it can be tested without a database.

Buckets
  A   pays an unpaid term (same term: the term's intake month is within one month of the line's effective date)
  A0  as A, but the lines for that policy net to zero on this statement
  B   a renewal/new term head office paid that has no term yet (owner taken from the policy's latest term)
  C   a change, cancellation, rewrite or reinstatement, or an adjustment to a term already paid: charged to the owner
  D   no owner found: held, not paid
"""
import collections
import re
from datetime import datetime

PAYABLE = {'NBS', 'RWL', 'REW'}
STOP = {'inc', 'ltd', 'limited', 'corp', 'corporation', 'oa', 'the', 'and', 'co'}


def norm(s):
    return re.sub(r'[^A-Z0-9]', '', (s or '').upper())


def mkey(y, m):
    return y * 12 + m


def pdate(s):
    for f in ('%m/%d/%Y', '%m/%d/%y'):
        try:
            return datetime.strptime((s or '').strip(), f)
        except ValueError:
            pass
    return None


def lobgrp(lob):
    if lob == 'OAUTO':
        return {'Auto'}
    if lob in ('OAUTB', 'QAUTB', 'FFAB', 'FFDB'):
        return {'Auto', 'Commercial'}
    if lob in ('HOME', 'TENAN', 'CONDO', 'RENT'):
        return {'Home'}
    if lob == 'PROP':
        return {'Home', 'Commercial'}
    return {'Commercial'}


def line_type(lob):
    """Head office line of business -> Auto / Home / Commercial."""
    if lob == 'OAUTO':
        return 'Auto'
    if lob in ('HOME', 'TENAN', 'CONDO', 'RENT'):
        return 'Home'
    return 'Commercial'


def ptype(r):
    p = (r.get('policy_type') or '').lower()
    return 'Auto' if 'auto' in p else 'Home' if any(x in p for x in ('home', 'tenant', 'condo', 'rent')) else ('Commercial' if p else '')


def tokens(s):
    return set(t for t in re.findall(r'[a-z0-9]+', (s or '').lower()) if len(t) > 1 and t not in STOP)


def strict_name(a, b):
    if not a or not b:
        return False
    if a == b:
        return True
    i = a & b
    small = min(len(a), len(b))
    return len(i) >= 2 and len(i) == small


def polrel(sk, rk):
    if not sk or not rk:
        return None
    if sk == rk:
        return 'exact'
    if min(len(sk), len(rk)) >= 6 and (sk in rk or rk in sk):
        return 'contains'
    return 'different'


class Rates:
    """Broker split of TOTAL commission, in this order:
    owners 75%; house 0%; producers head office knows -> head office's rate on the line (its own amount is used
    for pay when it codes the line to them), otherwise their usual head office rate; everyone else -> the rate card;
    default 50%."""

    def __init__(self, prd_rows, resolve, rate_card, owners, house='House'):
        self.owners, self.house, self.card = set(owners), house, dict(rate_card)
        usual = collections.defaultdict(collections.Counter)
        self.ho_line = {}
        for r in prd_rows:
            if (r['exec'] or '').startswith('House'):
                continue
            b = resolve(r['exec']) or r['exec']
            usual[b][r['emp_rate'] / 100] += 1
            self.ho_line[(r['invoice'], r['txn'], r['premium'], r['eff'])] = (b, r['emp_rate'] / 100, r['commission'])
        self.ho_usual = {b: c.most_common(1)[0][0] for b, c in usual.items()}

    def split(self, broker, line=None):
        if broker == self.house:
            return 0.0, 'House'
        if broker in self.owners:
            return 0.75, 'Owner'
        if broker in self.ho_usual:
            if line is not None:
                hit = self.ho_line.get((line['invoice'], line['txn'], line['premium'], line['eff']))
                if hit and hit[0] == broker:
                    return hit[1], 'Head office rate on this line'
            return self.ho_usual[broker], "Head office's usual rate"
        if broker in self.card:
            return self.card[broker], 'Rate card'
        return 0.50, 'Default 50%'

    def memo_pay(self, broker, line):
        if broker in self.owners or broker == self.house or broker not in self.ho_usual:
            return None
        hit = self.ho_line.get((line['invoice'], line['txn'], line['premium'], line['eff']))
        return hit[2] if hit and hit[0] == broker else None


def reconcile(prd_rows, terms, cur, resolve, rates, is_inactive, house='House', owners=()):
    """prd_rows: every parsed statement row (House Account and Memo sections).
    terms: dicts with id, tabkey (year, month of intake), rownum (stable order), paid (bool), repc (broker name or ''),
           status (NBS/RWL...), name1, name2, start ('m/d/Y'), premium, policy_type, pol.
    cur: (year, month) of the statement.  resolve(name) -> canonical broker name or ''.
    is_inactive(broker) -> True if the broker's lines go to the house.
    Returns one dict per House Account line with the bucket, matched term, broker and pay."""
    owners = set(owners)
    stmt = [dict(r) for r in prd_rows if (r['exec'] or '').startswith('House')]
    memo = collections.defaultdict(list)
    for r in prd_rows:
        if not (r['exec'] or '').startswith('House'):
            memo[(r['invoice'], r['txn'], r['premium'], r['eff'])].append(resolve(r['exec']) or r['exec'])
    sheet = [dict(t, polkey=norm(t.get('pol'))) for t in terms if tuple(t['tabkey']) <= tuple(cur)]

    bypol = collections.defaultdict(list)
    for r in sheet:
        if len(r['polkey']) >= 4:
            bypol[r['polkey']].append(r)

    def pol_rows(pk):
        out = [(r, 'exact') for r in bypol.get(pk, [])]
        if not out and len(pk) >= 6:
            out = [(r, 'contains') for k, rs in bypol.items() if len(k) >= 6 and (k in pk or pk in k) for r in rs]
        return out

    def name_rows(s, pool, need_date=True):
        st, ed, out = tokens(s['insured']), pdate(s['eff']), []
        for r in pool:
            if not strict_name(st, tokens((r.get('name1') or '') + ' ' + (r.get('name2') or ''))):
                continue
            d = pdate(r.get('start'))
            if need_date:
                if not (ed and d):
                    continue
                try:
                    dd = abs((d.replace(year=ed.year) - ed).days)
                except ValueError:
                    continue
                if dd > 7:
                    continue
            out.append(r)
        return out

    def term_diff(r, s):
        e = pdate(s['eff'])
        return mkey(*r['tabkey']) - mkey(e.year, e.month)

    for i, s in enumerate(stmt):
        s['sid'] = i
        s['polkey'] = norm(s['policy'])
        ex = memo.get((s['invoice'], s['txn'], s['premium'], s['eff']), [])
        s['memo_exec'] = ex[0] if ex else ''
        s['flags'] = []

    groups = collections.defaultdict(list)
    for s in stmt:
        if s['txn'] in PAYABLE:
            groups[(s['polkey'], frozenset(lobgrp(s['lob'])))].append(s)

    def gscore(r, g):
        s0, sc = g[0], 0
        if tuple(r['tabkey']) == tuple(cur):
            sc += 5
        sc -= abs(term_diff(r, s0)) * 3
        if ptype(r) in lobgrp(s0['lob']):
            sc += 50
        if r['status'] == s0['txn']:
            sc += 10
        prem = sum(x['premium'] for x in g if x['premium'] > 0)
        if r.get('premium') and prem:
            sc -= min(20, abs(r['premium'] - prem) / max(abs(prem), 1) * 20)
        return sc

    used, gres = set(), {}
    order = sorted(groups.items(), key=lambda kv: -max(x['premium'] for x in kv[1]))
    for key, g in order:                         # pass 1: unpaid terms, same term, by policy #
        c = [(r, h) for r, h in pol_rows(key[0]) if not r['paid'] and r['id'] not in used and abs(term_diff(r, g[0])) <= 1]
        if c:
            r, h = max(c, key=lambda rh: gscore(rh[0], g))
            used.add(r['id'])
            gres[key] = ('unpaid', r, 'policy # ' + h)
    unpaid = [r for r in sheet if not r['paid']]
    for key, g in order:                         # pass 2: unpaid terms, same term, by client name + start date
        if key in gres:
            continue
        c = [r for r in name_rows(g[0], unpaid) if r['id'] not in used and abs(term_diff(r, g[0])) <= 1]
        if c:
            r = max(c, key=lambda r: gscore(r, g))
            used.add(r['id'])
            how = 'name+date' + (' (term has different pol#)' if polrel(key[0], r['polkey']) == 'different' else '')
            gres[key] = ('unpaid', r, how)
    for key, g in order:                         # pass 3: already-paid term (adjustment) or an older term (new term)
        if key in gres:
            continue
        c = [(r, h) for r, h in pol_rows(key[0])] or [(r, 'name+date') for r in name_rows(g[0], sheet)]
        same = [(r, h) for r, h in c if abs(term_diff(r, g[0])) <= 1]
        if same:
            r, h = max(same, key=lambda rh: (rh[0]['tabkey'], rh[0]['rownum']))
            gres[key] = ('paid-same-term', r, h)
        elif c:
            r, h = max(c, key=lambda rh: (rh[0]['tabkey'], rh[0]['rownum']))
            gres[key] = ('prior-term', r, h)
        else:
            gres[key] = ('none', None, '')

    def owner(s):
        c = [(r, h) for r, h in pol_rows(s['polkey']) if r['repc']]
        if c:
            r, h = max(c, key=lambda rh: (rh[0]['tabkey'], rh[0]['rownum']))
            return r, 'policy # ' + h
        c = [r for r in name_rows(s, sheet) if r['repc']]
        if c:
            return max(c, key=lambda r: (r['tabkey'], r['rownum'])), 'name+date'
        c = [r for r in name_rows(s, sheet, need_date=False) if r['repc']]
        if c and len(set(r['repc'] for r in c)) == 1:
            return max(c, key=lambda r: (r['tabkey'], r['rownum'])), 'name only'
        return None, ''

    lines = []
    for key, g in groups.items():
        kind, r, how = gres[key]
        net = round(sum(x['commission'] for x in g), 2)
        for s in g:
            s['match_how'], s['term'] = how, r
            if kind == 'unpaid':
                s['bucket'] = 'A' if abs(net) > 0.005 else 'A0'
            elif kind == 'paid-same-term':
                s['bucket'] = 'C'
            elif kind == 'prior-term':
                s['bucket'] = 'B' if net > 0.005 else 'C'
            else:
                s['bucket'] = 'D'
            if (kind == 'paid-same-term' and s['premium'] > 0 and s['txn'] == 'NBS' and r and r.get('premium')
                    and abs(r['premium'] - s['premium']) < 1 and s['commission'] > 0):
                s['flags'].append('Already marked paid for the same amount - possible duplicate from head office')
            if 'different pol#' in how:
                s['flags'].append('Matched on client name and date; the policy number differs')
            if kind == 'prior-term' and net > 0.005:
                s['flags'].append('Renewal or new term not in the system - added when payroll is approved')
            lines.append(s)
    for s in stmt:
        if s['txn'] not in PAYABLE:
            r, how = owner(s)
            s['term'], s['match_how'] = r, how
            s['bucket'] = 'C' if r else 'D'
            if how == 'name only':
                s['flags'].append('Owner found by client name only - check')
            lines.append(s)

    for s in lines:
        r = s['term']
        s['rep'] = s['orig_rep'] = r['repc'] if r else ''
        if s['rep'] and s['rep'] not in owners and s['rep'] != house and is_inactive(s['rep']):
            s['rep'] = house
            s['flags'].append('Broker %s is no longer active - goes to the house' % s['orig_rep'])
        if s['bucket'] in ('A', 'A0', 'B', 'C') and not s['rep']:
            s['bucket'] = 'D'
        apply_pay(s, rates)
        if r and re.search(r'\d+\s*%', (r.get('name1') or '') + ' ' + (r.get('name2') or '') + ' ' + (r.get('notes') or '')):
            s['flags'].append('The term notes mention a special split - check')
        s['term_id'] = r['id'] if r else None
    lines.sort(key=lambda s: s['sid'])
    return lines


def apply_pay(s, rates):
    """Fill split, split_source, total_comm, producer_pay and house_keep for one line whose rep and bucket are set."""
    sp, src = rates.split(s['rep'], s) if s['rep'] else (None, '')
    s['split'], s['split_source'] = sp, src
    s['total_comm'] = round(s['commission'] / 0.75, 2)
    mp = rates.memo_pay(s['rep'], s) if s['rep'] and s['bucket'] != 'D' else None
    if mp is not None:
        s['producer_pay'] = round(mp, 2)
        s['split_source'] += " (head office's amount)"
    else:
        s['producer_pay'] = round(s['commission'] * sp / 0.75, 2) if sp and s['bucket'] != 'D' else 0.0
    s['house_keep'] = round(s['commission'] - s['producer_pay'], 2) if s['bucket'] != 'D' else 0.0
    return s
