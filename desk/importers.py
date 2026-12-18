"""Read the two Google Sheets exports the brokerage used before this app, so their history can be loaded once.

AR Daily Account export : one '## Sheet name: <tab>' block of CSV per tab; the month tabs ('November 2026', 'Oct  2023')
                          hold one row per policy term. Layouts vary by tab, so columns are found by header name.
Brokers 2026 export     : same format, one tab per broker; the header of column K says 'Producer Pay @X%'.

Ported from the payroll skills (split_sheets.py, load_sheet.py, reps.py, rates.py) so the results match them."""
import collections
import csv
import io
import re

MONTHS = {'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12}

# Names as typed in the sheets -> the broker's full name (confirmed by Gautam, Dec 2026)
CANON = {
    'akshita': 'Akshita Mittal', 'akshita mittal': 'Akshita Mittal',
    'amit': 'Amit', 'amita': 'Amita Amita', 'amita amita': 'Amita Amita',
    'anand': 'Anand Parmar', 'anandbhai': 'Anand Parmar', 'anand parmar': 'Anand Parmar',
    'apurav': 'Apurav Gupta', 'apurav gupta': 'Apurav Gupta',
    'balkar': 'Balkar Singh Sidhu', 'balkar singh sidhu': 'Balkar Singh Sidhu',
    'basil': 'Basil Razzouk', 'basil razzouk': 'Basil Razzouk',
    'bhanu': 'Bhavitesh Garg', 'bhavitesh': 'Bhavitesh Garg', 'bhavitesh garg': 'Bhavitesh Garg',
    'cheatan': 'Chetan Sharma', 'chetan': 'Chetan Sharma', 'chetan sharma': 'Chetan Sharma',
    'kevin': 'Kevin Parmar', 'kevin parmar': 'Kevin Parmar',
    'lokesh': 'Lokesh Singla', 'lokesh singla': 'Lokesh Singla',
    'mahender singh malik': 'Mahender Singh Malik', 'mahinder singh malik': 'Mahender Singh Malik',
    'margiben': 'Margiben Patel', 'margiben patel': 'Margiben Patel',
    'mayank': 'Mayank Goel', 'mayank goel': 'Mayank Goel',
    'priyanka': 'Priyanka Mittal', 'priyanka mittal': 'Priyanka Mittal',
    'rachna': 'Rachna Bhardwaj', 'rachna bhardwaj': 'Rachna Bhardwaj',
    'suhkraj': 'Sukhraj Singh', 'sukhraj': 'Sukhraj Singh', 'sukhraj singh': 'Sukhraj Singh',
    'serveright': 'Amit',
    'sanjeev': 'Sanjeev Malik', 'sanjeev malik': 'Sanjeev Malik', 'sanjiv': 'Sanjeev Malik',
}
OWNERS = ('Kevin Parmar', 'Apurav Gupta')
HOUSE = 'House'

# Brokers 2026 tab name -> broker
BROKERS_TAB = {
    'Amit Amit': 'Amit', 'Amita': 'Amita Amita', 'Anandbhai': 'Anand Parmar', 'Balkar': 'Balkar Singh Sidhu',
    'Bhanu': 'Bhavitesh Garg', 'Chetan': 'Chetan Sharma', 'Nahidbhai': 'Nahid', 'Sanjeev malik': 'Sanjeev Malik',
    'Akshita': 'Akshita Mittal', 'Basil': 'Basil Razzouk', 'Priyanka': 'Priyanka Mittal'}

INSURERS = {  # spelling in the sheet (lower case) -> insurer name
    'wawanessa': 'Wawanesa', 'wawanisa': 'Wawanesa', 'wawnesa': 'Wawanesa', 'wawanesaa': 'Wawanesa',
    'gore mutual': 'Gore', 'gore': 'Gore', 'milanco': 'Milnco', 'travellers': 'Travelers', 'can sure': 'CanSure',
    'max': 'MAX', 'caa': 'CAA', 'sgi': 'SGI', 'srim': 'SRIM', 'usli': 'USLI', 'eco': 'Economical'}


def canon(rep):
    k = re.sub(r'\s+', ' ', (rep or '').strip().lower())
    if not k:
        return ''
    return CANON.get(k, ' '.join(w.capitalize() for w in k.split()))


def insurer_name(s):
    s = re.sub(r'\s+', ' ', (s or '').strip())
    if not s:
        return ''
    return INSURERS.get(s.lower(), s[0].upper() + s[1:])


def split_export(text):
    """{tab name: list of CSV rows} from a '## Sheet name:' export."""
    parts = re.split(r'^## Sheet name: (.*)$', text, flags=re.M)
    out = {}
    for i in range(1, len(parts), 2):
        body = re.sub(r'\r(?!\n)', '', parts[i + 1].lstrip('\n'))  # a stray carriage return inside a cell splits the row
        out[parts[i].strip()] = list(csv.reader(io.StringIO(body, newline='')))
    return out


def tab_month(name):
    """'November 2026' / 'Oct  2023' / 'Sept 2023' -> (2026, 11); other tabs -> None."""
    m = re.match(r'([A-Za-z]+)_(\d{4})$', re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_'))
    if not m:
        return None
    mon = MONTHS.get(m.group(1)[:3].lower())
    return (int(m.group(2)), mon) if mon else None


def money(s):
    s = (s or '').strip().replace('$', '').replace(',', '')
    if not s or s == '-':
        return None
    neg = s.startswith('(') or s.startswith('-')
    try:
        v = float(s.strip('()-').strip())
    except ValueError:
        return None
    return -v if neg else v


def pct(s):
    try:
        return float((s or '').strip().replace('%', '')) / 100
    except ValueError:
        return None


def norm(s):
    return re.sub(r'[^A-Z0-9]', '', (s or '').upper())


def colmap(hdr):
    h = [re.sub(r'\s+', ' ', c.strip().lower()) for c in hdr]

    def find(*preds, start=0):
        for i in range(start, len(h)):
            if any(p(h[i]) for p in preds):
                return i
        return None
    m = {}
    m['paid'] = find(lambda x: x == 'paid')
    m['rep'] = find(lambda x: 'represent' in x or 'repersen' in x or x == 'broker name')
    m['status'] = find(lambda x: x == 'policy status')
    m['start'] = find(lambda x: x in ('start date', 'eff date'))
    lastmeta = max(i for i in [m['rep'], m['status'], m['paid']] if i is not None)
    m['names'] = [i for i in range(lastmeta + 1, m['start']) if h[i] not in ('phone number', 'email')] if m['start'] else []
    pol_i = find(lambda x: x == 'policy')
    m['premium'] = find(lambda x: x == 'premium' or x == '#ref!', start=m['start'] or 0)
    if m['premium'] is not None and pol_i is not None and m['premium'] > pol_i:
        m['premium'] = None
    m['ptype'] = pol_i
    m['rate'] = find(lambda x: x == 'commission')
    m['insurer'] = find(lambda x: x in ('insurer', 'company', 'srim'))
    m['pol'] = find(lambda x: x == 'pol#')
    m['cust'] = find(lambda x: x == 'customer #')
    m['paid_on'] = find(lambda x: x.startswith('paid on') or x.startswith('notes/payment'))
    m['notes'] = [i for i in range(len(h)) if h[i] == 'notes' and i != m['paid_on']]
    return m


FALLBACK_HDR = ('Uploaded,Paid,Representative,Name,Start Date,Premium,Policy,Commission,Total Pay,House Pay,Producer Pay,'
                'Insurer,Pol#,customer #,Notes').split(',')


def load_ar(text):
    """Every policy row of every month tab, tabs in file-name order as the skills read them (ties in matching depend on it)."""
    tabs = []
    for name, rs in split_export(text).items():
        k = tab_month(name)
        if k and rs:
            tabs.append((k, re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_'), rs))
    tabs.sort(key=lambda t: t[1])                  # the skills read the tabs in file-name order; ids follow it
    rows = []
    for k, tab, rs in tabs:
        first = [c.strip().lower() for c in rs[0]]
        if 'paid' in ' '.join(first[:3]) and first[0] not in ('true', 'false'):
            hdr, body, off = rs[0], rs[1:], 2
        else:
            hdr, body, off = FALLBACK_HDR, rs, 1
        m = colmap(hdr)

        def g(r, i):
            return (r[i] if i is not None and i < len(r) else '').strip()
        for n, r in enumerate(body):
            names = ' '.join(g(r, i) for i in m['names'] if g(r, i)).strip()
            rep, pol = g(r, m['rep']), g(r, m['pol'])
            if not (rep or names or pol):
                continue
            rows.append(dict(
                tab=tab, tabkey=k, rownum=n + off, paid=g(r, m['paid']).upper() == 'TRUE', rep=rep,
                status=g(r, m['status']).upper(), name1=g(r, m['names'][0]) if m['names'] else '',
                name2=' '.join(g(r, i) for i in m['names'][1:]).strip(), start=g(r, m['start']),
                premium=money(g(r, m['premium'])), policy_type=g(r, m['ptype']), rate=pct(g(r, m['rate'])),
                insurer=g(r, m['insurer']), pol=pol, cust=g(r, m['cust']), paid_on=g(r, m['paid_on']),
                notes=' '.join(g(r, i) for i in m['notes'] if g(r, i))))
    return rows


def brokers_rates(text):
    """{broker: share of total commission} from the Brokers 2026 export: the tab header's 'Producer Pay @X%',
    or, where it gives none, the rate the tab's most recent rows use."""
    out = {}
    for tab, rows in split_export(text).items():
        if tab.lower() == 'temp' or not rows:
            continue
        hdr = rows[0]
        m = re.search(r'@\s*(\d+(?:\.\d+)?)\s*%', hdr[10] if len(hdr) > 10 else '')
        name = BROKERS_TAB.get(tab, canon(tab))
        if m:
            out[name] = float(m.group(1)) / 100
            continue
        recent = []
        for r in rows[1:]:
            r = r + [''] * 12
            t, p = money(r[9]), money(r[10])
            if t and p is not None and abs(t) > 1:
                recent.append(round(p / t, 2))
        if recent:
            out[name] = collections.Counter(recent[-20:]).most_common(1)[0][0]
    return out


def ptype(r):
    """Auto / Home / Commercial from the AR sheet's policy-type column (same rule as the payroll tool)."""
    p = (r.get('policy_type') or '').lower()
    return 'Auto' if 'auto' in p else 'Home' if any(x in p for x in ('home', 'tenant', 'condo', 'rent')) else ('Commercial' if p else '')
