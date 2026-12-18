"""The two files that connect the policy desk to the separate payroll tool.

export_policies(): everything the payroll tool needs to match a head office statement (brokers, aliases, rates and
    every policy term), as one JSON file. Accounting downloads it each month.
import_payroll(): reads the ZIP the payroll tool produces (results.json + one PDF per broker), then marks the paid
    policies Settled, settles the PCH requests head office paid, adds renewals head office paid that weren't in the
    app, stores each broker's statement for "My statements", and keeps the month's totals for the owners.

results.json may carry a "changes" list (PCH lines head office paid, by policy); files from before it existed simply
don't, and nothing is settled for PCH requests then.
"""
import datetime as dt
import io
import json
import re
import zipfile
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from .history import money, pct
from .models import (AuditEvent, exec_and_rep, Broker, BrokerStatement, Client, Insurer, Policy, PolicyChange, PolicyTerm, Statement,
                     audit, audit_event)

EXPORT_FORMAT, RESULTS_FORMAT, VERSION = 'policy-desk-export', 'policy-desk-payroll', 1


def _d(x):
    return x.isoformat() if x else None


def export_policies():
    brokers = []
    for b in Broker.objects.prefetch_related('rates').order_by('name'):
        brokers.append(dict(
            id=b.id, name=b.name, role=b.role, ho_producer_name=b.ho_producer_name, aliases=b.alias_list(),
            active=b.active, left_on=_d(b.left_on), email=b.email or (b.user.email if b.user_id else ''),
            rates=[dict(rate=str(r.rate), effective_from=_d(r.effective_from), effective_to=_d(r.effective_to))
                   for r in b.rates.all()]))
    terms = []
    qs = PolicyTerm.objects.select_related('policy__client', 'policy__insurer', 'broker', 'account_rep__broker').order_by('id')
    for t in qs.iterator(chunk_size=2000):
        p = t.policy
        terms.append(dict(
            id=t.id, policy_id=p.id, client=p.client.name, line=p.line, insurer=p.insurer.name if p.insurer else '',
            policy_number=p.policy_number, broker=t.broker.name if t.broker_id else '', kind=t.kind, status=t.status,
            term_start=_d(t.term_start), premium=str(t.premium) if t.premium is not None else None,
            commission_rate=str(t.commission_rate) if t.commission_rate is not None else None,
            intake_month=_d(t.intake_month), notes=t.notes,
            customer_number=p.client.customer_number, account_exec=t.broker.name if t.broker_id else '',
            account_rep=t.rep_name, paid_to=t.paid_to.name if t.paid_to else ''))
    return dict(format=EXPORT_FORMAT, version=VERSION, exported_at=timezone.now().isoformat(timespec='seconds'),
                branch=settings.BRANCH_NAME, pending_months=settings.PENDING_MONTHS, brokers=brokers, terms=terms)


# ---------------------------------------------------------------------------------------------------- import

class PayrollFileError(ValueError):
    pass


def _dec(x, what):
    if x is None or x == '':
        return None
    try:
        return Decimal(str(x))
    except InvalidOperation:
        raise PayrollFileError('%s is not a number: %r' % (what, x))


def read_payroll_zip(data):
    """(results dict, {file name: pdf bytes}) from the payroll tool's upload ZIP. Raises PayrollFileError."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PayrollFileError("That isn't a ZIP file. Upload the 'payroll upload' ZIP the payroll tool made.")
    names = z.namelist()
    if 'results.json' not in names:
        raise PayrollFileError('The ZIP has no results.json. Upload the ZIP made by the payroll tool, not the statements folder.')
    try:
        res = json.loads(z.read('results.json'))
    except ValueError:
        raise PayrollFileError('results.json in the ZIP is damaged.')
    if res.get('format') != RESULTS_FORMAT or res.get('version') != VERSION:
        raise PayrollFileError('This file was made by a different version of the payroll tool.')
    pdfs = {}
    for n in names:
        if n.startswith('statements/') and n.lower().endswith('.pdf'):
            body = z.read(n)
            if not body.startswith(b'%PDF'):
                raise PayrollFileError('%s is not a PDF.' % n)
            pdfs[n[len('statements/'):]] = body
    return res, pdfs


def check_payroll(res, pdfs):
    """Problems that stop the import (a list of sentences). Nothing is changed."""
    problems = []
    try:
        month = dt.date.fromisoformat(res['month'] + '-01')
    except (KeyError, ValueError):
        return ['The file has no valid month.']
    ids = [p['term_id'] for p in res.get('paid', [])]
    found = PolicyTerm.objects.in_bulk(ids)
    missing = [i for i in ids if i not in found]
    if missing:
        problems.append('%d paid policies are no longer in the app (they were deleted or withdrawn after the export). '
                        'Download a fresh policies file and run payroll again.' % len(missing))
    other = [t for t in found.values() if t.paid_statement_id and t.paid_statement.month != month]
    if other:
        problems.append('%d policies in this file were already paid on another month (for example %s, paid in %s).' % (
            len(other), other[0].policy.client.name, other[0].paid_statement.label))
    names = set(Broker.objects.values_list('name', flat=True))
    unknown = sorted({s['broker'] for s in res.get('statements', [])} - names |
                     {a['broker'] for a in res.get('added', []) if a.get('broker')} - names)
    if unknown:
        problems.append('These brokers are not in the app: %s. Add them on the Brokers page (same spelling), then upload again.'
                        % ', '.join(unknown))
    for s in res.get('statements', []):
        if s.get('file') and s['file'] not in pdfs:
            problems.append('The statement PDF for %s is missing from the ZIP.' % s['broker'])
    return problems


@transaction.atomic
def import_payroll(res, pdfs, user, source_name=''):
    """Apply a checked payroll file. Uploading the same month again replaces its statements and totals; policies
    already marked paid stay paid and renewals already added are not added twice. Returns a summary dict."""
    problems = check_payroll(res, pdfs)
    if problems:
        raise PayrollFileError(' '.join(problems))
    month = dt.date.fromisoformat(res['month'] + '-01')
    paid_on = dt.date.fromisoformat(res['paid_on']) if res.get('paid_on') else None
    stmt, created = Statement.objects.get_or_create(month=month, defaults=dict(imported_by=user))
    stmt.status, stmt.paid_on, stmt.totals, stmt.source_name = Statement.APPROVED, paid_on, res.get('totals', {}), source_name[:200]
    stmt.approved_by, stmt.approved_at = user, timezone.now()
    stmt.save()
    brokers = {b.name: b for b in Broker.objects.all()}
    events, n_paid, n_already = [], 0, 0

    # 1. policies head office paid
    terms = PolicyTerm.objects.select_related('policy').in_bulk([p['term_id'] for p in res.get('paid', [])])
    for p in res.get('paid', []):
        t = terms[p['term_id']]
        if t.paid_statement_id == stmt.id:
            n_already += 1
            continue
        before = (t.get_status_display(), t.premium, t.commission_rate)
        t.status, t.paid_statement = PolicyTerm.PAID, stmt
        prem, rate = _dec(p.get('premium'), 'premium'), _dec(p.get('commission_rate'), 'commission rate')
        if prem:
            t.premium = prem
        if rate is not None:
            t.commission_rate = rate
        t.save()
        n_paid += 1
        events.append(audit_event(user, 'Paid on head office statement', t,
                                  detail='%s payroll · broker pay %s' % (stmt.label, money(_dec(p.get('broker_pay'), 'pay')))
                                  if p.get('broker_pay') is not None else '%s payroll' % stmt.label,
                                  changes=[('Status', before[0], t.get_status_display()), ('Premium', money(before[1]), money(t.premium)),
                                           ('Commission rate', pct(before[2]), pct(t.commission_rate))]))
        ho = (p.get('policy_number_from_head_office') or '').strip()
        if ho and ho != t.policy.policy_number:
            pol, old = t.policy, t.policy.policy_number
            pol.policy_number = ho
            pol.save(update_fields=['policy_number'])
            events.append(audit_event(user, 'Policy # updated from head office', pol,
                                      detail='As printed on the %s statement' % stmt.label, changes=[('Policy #', old, ho)]))

    # 2. renewals / new terms head office paid that weren't in the app
    n_added = 0
    for a in res.get('added', []):
        start = dt.date.fromisoformat(a['term_start'])
        if PolicyTerm.objects.filter(paid_statement=stmt, source=PolicyTerm.STATEMENT, term_start=start,
                                     policy__policy_number=a['policy_number']).exists():
            continue                                              # added by an earlier upload of this month
        prior = PolicyTerm.objects.select_related('policy__client', 'policy__insurer').filter(pk=a.get('prior_term_id')).first()
        broker = brokers.get(a.get('broker') or '')
        if prior and a.get('same_policy'):
            policy = prior.policy
        else:
            client = prior.policy.client if prior else Client.objects.create(name=a.get('client') or 'Unknown client')
            insurer = prior.policy.insurer if prior else None
            policy = Policy.objects.create(client=client, insurer=insurer, line=a.get('line') or Policy.OTHER,
                                           policy_number=a['policy_number'], broker=broker or _house())
        nt = PolicyTerm.objects.create(
            policy=policy, broker=broker, kind=a.get('kind') or PolicyTerm.RWL, status=PolicyTerm.PAID, term_start=start,
            term_end=None, premium=_dec(a.get('premium'), 'premium'), commission_rate=_dec(a.get('commission_rate'), 'rate'),
            intake_month=month, renewal_of=prior, paid_statement=stmt, source=PolicyTerm.STATEMENT,
            account_rep=prior.account_rep if prior and prior.broker_id == getattr(broker, 'id', None) else exec_and_rep(broker)[1],
            notes='Renewal added from the %s head office statement' % month.strftime('%b %Y'))
        n_added += 1
        events.append(audit_event(user, 'Added from head office statement', nt,
                                  detail="Head office paid this %s on the %s statement; it was not in the app · broker %s" % (
                                      nt.get_kind_display().lower(), stmt.label, broker or '-'),
                                  changes=[('Status', '', nt.get_status_display()), ('Premium', '', money(nt.premium))]))
        if broker and policy.broker_id != broker.id:
            policy.broker = broker
            policy.save(update_fields=['broker'])

    # 3. PCH requests head office paid: each paid change on a policy settles that policy's oldest PCH the office has
    #    finished (pending follow-up or pending payment). Re-uploading the month doesn't settle more.
    n_changes = 0
    if res.get('changes'):
        tids = {c.get('term_id') for c in res['changes'] if c.get('term_id')}
        policy_of = dict(PolicyTerm.objects.filter(pk__in=tids).values_list('id', 'policy_id'))
        per_policy = {}
        for c in res['changes']:
            pid = policy_of.get(c.get('term_id'))
            if pid:
                per_policy.setdefault(pid, []).append(c)
        for pid, paid_changes in per_policy.items():
            already = PolicyChange.objects.filter(policy_id=pid, settled_statement=stmt).count()
            todo = list(PolicyChange.objects.filter(policy_id=pid, status__in=[PolicyChange.FOLLOW_UP, PolicyChange.PENDING_PAYMENT])
                        .select_related('policy__client').order_by('done_at', 'requested_at')[:max(0, len(paid_changes) - already)])
            for ch, line in zip(todo, paid_changes[already:]):
                before = ch.get_status_display()
                ch.status, ch.settled_at, ch.settled_statement = PolicyChange.SETTLED, timezone.now(), stmt
                ch.save(update_fields=['status', 'settled_at', 'settled_statement'])
                n_changes += 1
                events.append(audit_event(user, 'PCH paid on head office statement', ch,
                                          detail='%s payroll · effective %s · premium %s' % (
                                              stmt.label, line.get('effective') or '-', money(_dec(line.get('premium'), 'premium'))),
                                          changes=[('Status', before, ch.get_status_display())]))

    # 4. each broker's statement, for "My statements" (replaces this month's earlier upload)
    keep = set()
    for s in res.get('statements', []):
        b = brokers[s['broker']]
        bs, _ = BrokerStatement.objects.update_or_create(statement=stmt, broker=b,
                                                         defaults=dict(total=_dec(s.get('total'), 'total') or Decimal('0')))
        if s.get('file'):
            if bs.pdf:
                bs.pdf.delete(save=False)
            bs.pdf.save(s['file'], ContentFile(pdfs[s['file']]), save=True)
        keep.add(bs.pk)
    for old in stmt.broker_statements.exclude(pk__in=keep):
        if old.pdf:
            old.pdf.delete(save=False)
        old.delete()

    AuditEvent.objects.bulk_create(events)
    summary = dict(month=stmt.label, paid=n_paid, already=n_already, added=n_added, statements=len(keep), again=not created,
                   changes=n_changes)
    audit(user, 'Uploaded payroll' if created else 'Uploaded payroll again', stmt,
          detail='%d policies settled%s · %d renewals added · %d PCH requests settled · %d broker statements%s' % (
              n_paid, ' (%d already settled)' % n_already if n_already else '', n_added, n_changes, len(keep),
              ' · from %s' % source_name if source_name else ''))
    return stmt, summary


def _house():
    b = Broker.objects.filter(role=Broker.HOUSE).first()
    return b or Broker.objects.create(name='House', role=Broker.HOUSE)
