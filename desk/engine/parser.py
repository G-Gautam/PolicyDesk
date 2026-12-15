"""Parse head office's commission statement (the PrdRpt PDF) into rows.

Ported unchanged in behaviour from the payroll skill's parse_prd.py. Works on `pdftotext -layout` output.
Each row: exec (section: 'House Account, ...' or a producer name), insured, policy, bill, invoice, eff (mm/dd/yyyy),
lob, txn, broker_pct, emp_rate, premium, commission."""
import re
import subprocess

_PAT = re.compile(
    r'^(?P<pre>.*?)\s+(?P<bill>DBI|ABI)\s+(?P<inv>\d{6,8})\s+(?P<eff>\d{2}/\d{2}/\d{4})\s+(?P<lob>\S+)\s+(?P<txn>[A-Z]{3})'
    r'\s+(?P<bpct>-?[\d.]+)\s+(?P<emp>[\d.]+)\s+\$\s*(?P<prem>\(?[\d,]+\.\d\d\)?|-)\s+\$\s*(?P<comm>\(?[\d,]+\.\d\d\)?)\s*$')


def _num(s):
    if s.strip() == '-':
        return 0.0
    neg = s.startswith('(')
    v = float(s.strip('()').replace(',', ''))
    return -v if neg else v


def _split_wrapped(pending, pre):
    """A record whose insured name wrapped onto earlier lines: work out the name and the policy number."""
    lines = [p.strip() for p in pending]
    mtoks = pre.split()
    for i in range(1, len(lines)):              # a later pending line that is a lone token is the policy number
        if len(lines[i].split()) == 1:
            pol = lines[i]
            name = ' '.join([l for j, l in enumerate(lines) if j != i] + mtoks)
            return name, pol
    last = lines[-1].split()                    # policy glued onto the end of the name ('Services5012295FN')
    m = re.match(r'^(.*?[a-z])(\d[0-9A-Z]{4,})$', last[-1]) if last else None
    if m:
        name = ' '.join(lines[:-1] + [' '.join(last[:-1] + [m.group(1)])] + mtoks)
        return name, m.group(2)
    return ' '.join(lines + mtoks[1:]), mtoks[0]  # first token of the data line is the policy


def parse_text(text):
    exec_, rows, pending = None, [], []
    for line in text.splitlines():
        m = re.search(r'Executive :\s*(.+?)\s*$', line)
        if m:
            exec_, pending = m.group(1), []
            continue
        s = line.strip()
        if (s.startswith('Insured Name') or 'Print Date' in line or 'Export Date' in line or 'Statement :' in line
                or '% Broker' in line or s.startswith('Department')):
            pending = []
            continue
        mm = _PAT.match(line)
        if mm:
            pre = mm.group('pre')
            if pending:
                name, pol = _split_wrapped(pending, pre)
            else:
                parts = re.split(r'\s{2,}', pre.strip())
                name, pol = (' '.join(parts[:-1]), parts[-1]) if len(parts) >= 2 else (' '.join(pre.split()[:-1]), pre.split()[-1])
            rows.append(dict(exec=exec_, insured=name, policy=pol, bill=mm['bill'], invoice=mm['inv'], eff=mm['eff'],
                             lob=mm['lob'], txn=mm['txn'], broker_pct=float(mm['bpct']), emp_rate=float(mm['emp']),
                             premium=_num(mm['prem']), commission=_num(mm['comm'])))
            pending = []
        else:
            if s and exec_ and not s.startswith('Totals') and '$' not in s:
                pending.append(line)
            else:
                pending = []
    return rows


def pdf_to_text(path):
    return subprocess.run(['pdftotext', '-layout', path, '-'], capture_output=True, text=True, check=True).stdout


def parse_pdf(path):
    return parse_text(pdf_to_text(path))


def house_rows(rows):
    return [r for r in rows if (r['exec'] or '').startswith('House')]
