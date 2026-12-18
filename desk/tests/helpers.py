"""Made-up data for the tests (no real clients)."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group, User

from desk.models import Broker, Client, Insurer, Policy, PolicyTerm, Rate
from desk.roles import OWNERS, STAFF


def world():
    """Owner Olivia (75%), broker Bob (50% rate card), broker Hana (head office knows her: 52%), an inactive broker,
    the house account, and a few policies."""
    house = Broker.objects.create(name='House', role=Broker.HOUSE)
    olivia = Broker.objects.create(name='Olivia Owner', role=Broker.OWNER)
    bob = Broker.objects.create(name='Bob Broker', aliases='Bobby')
    hana = Broker.objects.create(name='Hana Ho')
    gone = Broker.objects.create(name='Gary Gone')
    for b, r in ((bob, '0.50'), (hana, '0.40'), (gone, '0.50')):
        Rate.objects.create(broker=b, rate=Decimal(r), effective_from=dt.date(2020, 1, 1))
    aviva = Insurer.objects.create(name='Aviva')

    def term(broker, client, pol, line, start, month, status=PolicyTerm.UPLOADED, premium=1000, kind='NBS'):
        c, _ = Client.objects.get_or_create(name=client)
        p = Policy.objects.filter(policy_number=pol, line=line).first() if pol else None
        if p is None:
            p = Policy.objects.create(client=c, insurer=aviva, line=line, policy_number=pol, broker=broker)
        return PolicyTerm.objects.create(policy=p, broker=broker, kind=kind, status=status, term_start=start, term_end=None,
                                         premium=Decimal(premium), intake_month=month)

    nov, oct_ = dt.date(2026, 11, 1), dt.date(2026, 10, 1)
    t = dict(
        bob_nov=term(bob, 'Jane Doe', 'P1000', 'Auto', dt.date(2026, 11, 5), nov),
        bob_oct=term(bob, 'Sam Smith', 'P2000', 'Home', dt.date(2026, 10, 20), oct_),
        olivia_nov=term(olivia, 'Acme Ltd', 'C3000', 'Commercial', dt.date(2026, 11, 2), nov),
        hana_nov=term(hana, 'Lee Park', 'P4000', 'Auto', dt.date(2026, 11, 9), nov),
        bob_last_year=term(bob, 'Ravi Rao', 'P5000', 'Auto', dt.date(2025, 11, 12), dt.date(2025, 11, 1), status=PolicyTerm.PAID),
        gone_old=term(gone, 'Old Client', 'P6000', 'Auto', dt.date(2025, 3, 1), dt.date(2025, 3, 1), status=PolicyTerm.PAID),
        bob_pending=term(bob, 'Pat Pending', '', 'Auto', dt.date(2026, 11, 25), nov, status=PolicyTerm.SUBMITTED, premium=2000),
    )
    return dict(house=house, olivia=olivia, bob=bob, hana=hana, gone=gone, terms=t)


def payroll_zip(w, month='2026-11', paid=None, added=None, statements=None, totals=None, extra_pdfs=None, changes=None):
    """A payroll upload ZIP like the payroll tool makes, for the made-up world: Bob's, Olivia's and Hana's November
    policies paid, and last year's Ravi Rao policy renewed."""
    import io, json, zipfile
    t = w['terms']
    if paid is None:
        paid = [dict(term_id=t['bob_nov'].id, premium='1000.00', commission_rate='0.1250', broker_pay='62.50'),
                dict(term_id=t['bob_oct'].id, premium='500.00', commission_rate='0.2000', broker_pay='50.00',
                     policy_number_from_head_office='P2000-01'),
                dict(term_id=t['olivia_nov'].id, premium='2000.00', commission_rate='0.1500', broker_pay='225.00'),
                dict(term_id=t['hana_nov'].id, premium='1000.00', commission_rate='0.1250', broker_pay='65.00')]
    if added is None:
        prior = t['bob_last_year']
        added = [dict(prior_term_id=prior.id, same_policy=True, client='Ravi Rao', line='Auto', policy_number='P5000',
                      broker='Bob Broker', kind='RWL', term_start='2026-11-12', premium='1100.00', commission_rate='0.1250')]
    if statements is None:
        statements = [dict(broker='Bob Broker', file='Bob Broker - November 2026.pdf', total='181.25'),
                      dict(broker='Olivia Owner', file='Olivia Owner - November 2026.pdf', total='225.00'),
                      dict(broker='Hana Ho', file='Hana Ho - November 2026.pdf', total='65.00')]
    res = dict(format='policy-desk-payroll', version=1, month=month, paid_on='2026-12-14',
               totals=totals or dict(commission='1012.50', broker_pay='471.25', house_keep='541.25', held='0.00',
                                     ar_chargebacks='0.00', transfer='1012.50', lines={'Paid': 5, 'Added': 1}),
               paid=paid, added=added, statements=statements)
    if changes is not None:
        res['changes'] = changes
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('results.json', json.dumps(res))
        for st in statements:
            z.writestr('statements/' + st['file'], b'%PDF-1.4 sample ' + st['broker'].encode())
        for name, body in (extra_pdfs or {}).items():
            z.writestr('statements/' + name, body)
    return buf.getvalue()


def user(email, group=None, broker=None):
    u = User.objects.create_user(email, email, 'a-long-password-1')
    if group:
        u.groups.add(Group.objects.get_or_create(name=group)[0])
    if broker:
        broker.user = u
        broker.save()
    return u
