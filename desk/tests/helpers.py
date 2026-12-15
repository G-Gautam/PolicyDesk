"""Made-up data for the tests (no real clients)."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group, User

from desk.models import Broker, Client, Insurer, Policy, PolicyTerm, Rate
from desk.roles import OWNERS, STAFF


def line(exec_='House Account, Orangeville', insured='Doe, Jane', policy='P1000', invoice='900001', eff='11/05/2026',
         lob='OAUTO', txn='NBS', pct=12.5, emp=0.0, premium=1000.0, commission=93.75):
    return dict(exec=exec_, insured=insured, policy=policy, bill='DBI', invoice=invoice, eff=eff, lob=lob, txn=txn,
                broker_pct=pct, emp_rate=emp, premium=premium, commission=commission)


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


def statement_rows():
    """November head office statement: House Account lines plus a memo section for Hana."""
    return [
        line(insured='Doe, Jane', policy='P1000', invoice='900001', eff='11/05/2026', commission=93.75),          # A Bob
        line(insured='Smith, Sam', policy='P2000', invoice='900002', eff='10/20/2026', lob='HOME', pct=20,
             premium=500, commission=75.00),                                                                     # A Bob (Oct)
        line(insured='Acme Ltd', policy='C3000', invoice='900003', eff='11/02/2026', lob='CGL', pct=15,
             premium=2000, commission=225.00),                                                                   # A Olivia
        line(insured='Park, Lee', policy='P4000', invoice='900004', eff='11/09/2026', commission=93.75),          # A Hana
        line(exec_='Hana Ho', insured='Park, Lee', policy='P4000', invoice='900004', eff='11/09/2026', emp=52.0,
             commission=65.00),                                                                                   # memo
        line(insured='Rao, Ravi', policy='P5000', invoice='900005', eff='11/12/2026', txn='RWL', premium=1100,
             commission=103.13),                                                                                 # B Bob renewal
        line(insured='Doe, Jane', policy='P1000', invoice='900006', eff='11/15/2026', txn='PCH', premium=-200,
             commission=-18.75),                                                                                 # C change (paid term)
        line(insured='Nobody, Known', policy='Z9999', invoice='900007', eff='11/20/2026', commission=50.00),     # D held
        line(insured='Client, Old', policy='P6000', invoice='900008', eff='11/01/2026', txn='PCH', premium=100,
             commission=9.38),                                                                                   # C -> inactive -> house
    ]


def user(email, group=None, broker=None):
    u = User.objects.create_user(email, email, 'a-long-password-1')
    if group:
        u.groups.add(Group.objects.get_or_create(name=group)[0])
    if broker:
        broker.user = u
        broker.save()
    return u
