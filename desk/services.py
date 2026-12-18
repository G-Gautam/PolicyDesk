"""Work done on the database that more than one page needs: renewals, merging duplicate brokers, and sending the
broker statements accounting uploaded. Payroll itself is worked out by the separate payroll tool; see payroll_io.py
for the files that go between them."""
import datetime as dt
import io
import re
import zipfile

from django.conf import settings
from django.db import transaction
from django.db.models import Q

from .models import AuditEvent, Broker, BrokerStatement, Policy, PolicyTerm, audit, month_start


def add_months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return dt.date(y, m + 1, 1)


def house_broker():
    b = Broker.objects.filter(role=Broker.HOUSE).first()
    if not b:
        b = Broker.objects.create(name='House', role=Broker.HOUSE)
    return b


def safe_name(s):
    return re.sub(r'[^A-Za-z0-9 ._-]+', '', s).strip()


def statements_zip(stmt):
    buf = io.BytesIO()
    folder = '%s broker statements' % stmt.label
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for bs in stmt.broker_statements.select_related('broker'):
            if bs.pdf:
                z.writestr('%s/%s - %s.pdf' % (folder, safe_name(bs.broker.name), stmt.label), bs.pdf.read())
    return folder + '.zip', buf.getvalue()


# ---------------------------------------------------------------- renewals

def renewals_due(month, broker=None, user=None):
    """Policy years head office has (uploaded, followed up or settled) whose renewal date falls in `month` and that
    have no next year yet."""
    from django.db.models import Exists, OuterRef
    start, end = month_start(month), add_months(month, 1)
    later = PolicyTerm.objects.filter(policy=OuterRef('policy'), term_start__gt=OuterRef('term_start'))
    return (PolicyTerm.objects.filter(term_end__gte=start, term_end__lt=end,
                                      status__in=PolicyTerm.UPLOADED_STAGES)
            .filter(renewals__isnull=True).exclude(Exists(later))
            .exclude(kind__in=['XLC', 'PCH', 'CORRECTION', 'PAD'])
            .select_related('policy__client', 'policy__insurer', 'broker').order_by('term_end')
            .filter((Q(broker=broker) | Q(policy__broker=broker) | (Q(account_rep=user) if user is not None else Q(pk__in=[])))
                    if broker is not None else Q()))


@transaction.atomic
def create_expected_renewals(month, user=None, broker=None, rep=None):
    made = []
    for t in renewals_due(month, broker=broker, user=rep):
        if t.policy.terms.filter(term_start__gte=t.term_end).exists():
            continue
        nt = PolicyTerm.objects.create(
            policy=t.policy, broker=t.policy.broker if t.policy.broker.role != Broker.HOUSE else t.broker,
            kind=PolicyTerm.RWL, status=PolicyTerm.EXPECTED, term_start=t.term_end, term_end=None,
            premium=t.premium, intake_month=month_start(t.term_end), renewal_of=t, source=PolicyTerm.APP,
            account_rep=t.account_rep, submitted_by=user if user and user.is_authenticated else None)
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
        raise ValueError('Both have a statement for the same month. Ask accounting to upload that month again after '
                         'merging, or ask for help.')
    n = PolicyTerm.objects.filter(broker=src).update(broker=dst)
    Policy.objects.filter(broker=src).update(broker=dst)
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
