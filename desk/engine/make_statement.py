"""Render one broker's commission statement PDF from extract_tab.py output.

usage: make_statement.py lines.json out.pdf --broker "Gurpreet" --period "November 2026" --date "December 14, 2026" --rate 52%

THE LAYOUT IS FIXED (approved by Gautam, Dec 2026). Do not change titles, sections, columns, colours, fonts,
notes or ordering. Every statement has exactly: header, summary box, then sections 1, 2 and 3 (always all three,
"None." when empty), and the page footer. No explanatory notes."""
LAYOUT_VERSION = '1.0 (Dec 2026)'
import json, argparse
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether)

ap = argparse.ArgumentParser()
ap.add_argument('lines'); ap.add_argument('out')
ap.add_argument('--broker', required=True); ap.add_argument('--period', required=True); ap.add_argument('--date', required=True)
ap.add_argument('--rate', required=True)
A = ap.parse_args()
A.brokerage = 'All-Risks Insurance Brokers - Orangeville'
D = json.load(open(A.lines))

INK = colors.HexColor('#1F2933'); MUTED = colors.HexColor('#6B7280'); RULE = colors.HexColor('#D1D5DB')
ACCENT = colors.HexColor('#0F5C63'); BAND = colors.HexColor('#F3F6F7'); TINT = colors.HexColor('#E6F3F4')
F, FB = 'Helvetica', 'Helvetica-Bold'
st = dict(
    brand=ParagraphStyle('brand', fontName=FB, fontSize=10, textColor=ACCENT, leading=13),
    title=ParagraphStyle('title', fontName=FB, fontSize=18, textColor=INK, leading=22, spaceAfter=2),
    meta=ParagraphStyle('meta', fontName=F, fontSize=9, textColor=MUTED, leading=12),
    h2=ParagraphStyle('h2', fontName=FB, fontSize=11.5, textColor=INK, leading=15, spaceBefore=14, spaceAfter=5),
    note=ParagraphStyle('note', fontName=F, fontSize=8, textColor=MUTED, leading=10.5),
    cell=ParagraphStyle('cell', fontName=F, fontSize=8, textColor=INK, leading=9.6),
    cellb=ParagraphStyle('cellb', fontName=FB, fontSize=8, textColor=INK, leading=9.6),
)


def m(x):
    if x is None: return ''
    return ('-$%s' if x < 0 else '$%s') % format(abs(x), ',.2f')


def esc(s): return (s or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


HDR = ['Type', 'Client', 'Start', 'Line', 'Insurer', 'Policy #', 'Premium', 'Rate', 'Commission', 'Your pay', 'Status']
W = [0.55, 2.15, 0.72, 0.75, 0.85, 1.15, 0.85, 0.55, 0.85, 0.8, 0.78]


def table(lines, with_month=False, total_label='Subtotal'):
    hdr = (['Month'] if with_month else []) + HDR
    w = ([0.75] if with_month else []) + W
    if with_month: w[2] -= 0.75
    data = [hdr]
    for L in lines:
        data.append(([L['month']] if with_month else []) + [
            L['status'], Paragraph(esc(L['client']), st['cell']), L['start'], L['policy'], L['insurer'], L['pol'],
            m(L['premium']), L['rate'], m(L['total']), m(L['pay']), L['pay_status']])
    tot = round(sum(L['pay'] or 0 for L in lines), 2)
    data.append([''] * (len(hdr) - 3) + [Paragraph(total_label, st['cellb']), m(tot), ''])
    t = Table(data, colWidths=[x * inch for x in w], repeatRows=1)
    ncol = len(hdr); pay_col = ncol - 2
    style = [
        ('FONT', (0, 0), (-1, 0), FB, 7.5), ('TEXTCOLOR', (0, 0), (-1, 0), MUTED),
        ('FONT', (0, 1), (-1, -1), F, 8), ('TEXTCOLOR', (0, 1), (-1, -1), INK),
        ('LINEBELOW', (0, 0), (-1, 0), 0.8, INK), ('LINEABOVE', (0, -1), (-1, -1), 0.8, INK),
        ('ALIGN', (ncol - 5, 0), (ncol - 2, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 2.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5),
        ('LEFTPADDING', (0, 0), (-1, -1), 3), ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ('FONT', (pay_col, 1), (pay_col, -1), FB, 8), ('FONT', (0, -1), (-1, -1), FB, 8.5),
    ]
    for i in range(1, len(data) - 1):
        if i % 2 == 0: style.append(('BACKGROUND', (0, i), (-1, i), BAND))
        style.append(('LINEBELOW', (0, i), (-1, i), 0.25, RULE))
    t.setStyle(TableStyle(style))
    return t, tot


cur = D['current']
cur_paid = [L for L in cur if L['pay_status'] != 'Pending']
cur_pend = [L for L in cur if L['pay_status'] == 'Pending']
earlier_paid = D['earlier_paid']
pending = cur_pend + D['earlier_pending']
box = D['box']
total_box = next((b['amount'] for b in reversed(box) if b['label'].lower().startswith('total')), None)

story = []
story.append(Paragraph(esc(A.brokerage), st['brand']))
story.append(Paragraph('Commission statement: %s' % esc(A.period), st['title']))
meta = 'Broker: <b>%s</b>' % esc(A.broker)
if A.rate: meta += ' &nbsp;&middot;&nbsp; Your rate: <b>%s</b> of total commission' % esc(A.rate)
meta += ' &nbsp;&middot;&nbsp; Statement date: %s' % esc(A.date)
story.append(Paragraph(meta, st['meta']))
story.append(Spacer(1, 12))

# summary
rows = [['', 'Amount']]
import calendar
ABBR = {calendar.month_abbr[i].lower(): calendar.month_name[i] for i in range(1, 13)}
items = [b for b in box if not b['label'].lower().startswith('total')]
this_abbr = A.period.split()[0][:3].lower()
items.sort(key=lambda b: 0 if b['label'].lower()[:3] == this_abbr else 1)     # this month first, then earlier months, then charge-backs
for b in items:
    lab = b['label']
    if lab.lower()[:3] == this_abbr and len(lab) <= 4: lab = 'Policies paid in %s' % A.period
    elif lab.lower() in ABBR: lab = 'Earlier policies paid on this statement (%s)' % ABBR[lab.lower()]
    rows.append([lab, m(b['amount'])])
if total_box is not None: rows.append(['Total payable this statement', m(total_box)])
pend_pay = round(sum(L['pay'] or 0 for L in pending), 2)
s = Table(rows, colWidths=[4.6 * inch, 1.4 * inch], hAlign='LEFT')
sst = [('FONT', (0, 0), (-1, 0), FB, 7.5), ('TEXTCOLOR', (0, 0), (-1, 0), MUTED), ('LINEBELOW', (0, 0), (-1, 0), 0.8, INK),
       ('FONT', (0, 1), (-1, -1), F, 9.5), ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
       ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('LEFTPADDING', (0, 0), (-1, -1), 6)]
if total_box is not None:
    sst += [('FONT', (0, -1), (-1, -1), FB, 11), ('BACKGROUND', (0, -1), (-1, -1), TINT), ('LINEABOVE', (0, -1), (-1, -1), 0.8, INK)]
s.setStyle(TableStyle(sst))
story.append(s)

story.append(Paragraph('1. Policies for %s paid on this statement' % esc(A.period), st['h2']))
if cur_paid:
    t, _ = table(cur_paid); story.append(t)
else:
    story.append(Paragraph('None.', st['note']))

story.append(Paragraph('2. Earlier policies paid on this statement', st['h2']))
if earlier_paid:
    t, _ = table(earlier_paid, with_month=True); story.append(t)
else:
    story.append(Paragraph('None.', st['note']))

story.append(Paragraph('3. Still pending', st['h2']))
if pending:
    t, _ = table(pending, with_month=True, total_label='Pending'); story.append(t)
else:
    story.append(Paragraph('None.', st['note']))


def page(c, doc):
    c.saveState(); c.setFont(F, 7.5); c.setFillColor(MUTED)
    c.drawString(0.5 * inch, 0.35 * inch, '%s  |  %s  |  %s' % (A.brokerage, A.broker, A.period))
    c.drawRightString(landscape(letter)[0] - 0.5 * inch, 0.35 * inch, 'Page %d' % doc.page)
    c.restoreState()


doc = SimpleDocTemplate(A.out, pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch,
                        topMargin=0.5 * inch, bottomMargin=0.6 * inch, title='Commission statement %s - %s' % (A.period, A.broker),
                        author=A.brokerage)
doc.build(story, onFirstPage=page, onLaterPages=page)
print('wrote', A.out, '| paid this month', len(cur_paid), '| earlier paid', len(earlier_paid), '| pending', len(pending), '| total', total_box)
