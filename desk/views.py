import datetime as dt
from urllib.parse import urlencode
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import services
from .forms import (AdjustmentForm, AssignForm, BrokerForm, ChangeRequestForm, ChargebackForm, IntakeForm, InviteForm,
                    PolicyEditForm, PolicyNumberForm, RateForm, StatementFiguresForm, StatementUploadForm, TermEditForm,
                    UrgencyForm)
from .history import form_changes, pct
from .invites import send_invite
from .models import (Adjustment, AuditEvent, Broker, BrokerStatement, Client, Insurer, Policy, PolicyChange, PolicyTerm,
                     Statement, StatementLine, audit, month_start)
from .roles import OWNERS, STAFF, broker_of, is_office, is_owner, member_required, office_required, owner_required


def _month(s, default=None):
    try:
        return dt.date.fromisoformat(s + '-01') if s else default
    except ValueError:
        return default


CHANGEABLE = (PolicyTerm.PROCESSING, PolicyTerm.UPLOADED, PolicyTerm.PAID)   # a PCH only makes sense once it's going in


def _term_or_404(request, pk):
    t = get_object_or_404(PolicyTerm.objects.select_related('policy__client', 'policy__insurer', 'broker'), pk=pk)
    if not is_office(request.user) and t.broker_id != getattr(broker_of(request.user), 'id', None):
        raise Http404
    return t


# ------------------------------------------------------------------ home

@member_required
def home(request):
    today = timezone.localdate()
    this_month = today.replace(day=1)
    ctx = dict(this_month=this_month)
    me = broker_of(request.user)
    if is_office(request.user):
        open_qs = PolicyTerm.objects.filter(status__in=PolicyTerm.OPEN)
        ctx.update(
            to_upload=PolicyTerm.objects.filter(status=PolicyTerm.SUBMITTED).count(),
            processing=PolicyTerm.objects.filter(status=PolicyTerm.PROCESSING).count(),
            pch_waiting=PolicyChange.objects.filter(status=PolicyChange.SUBMITTED).count(),
            pch_red=PolicyChange.objects.exclude(status=PolicyChange.DONE).filter(urgency=PolicyChange.RED).count(),
            pch_processing=PolicyChange.objects.filter(status=PolicyChange.PROCESSING).count(),
            renewals_this=PolicyTerm.objects.filter(status=PolicyTerm.EXPECTED, intake_month=this_month).count(),
            renewals_due_next=services.renewals_due(services.add_months(this_month, 1)).count(),
            open_count=open_qs.count(),
            recent=PolicyTerm.objects.filter(source=PolicyTerm.APP).exclude(status=PolicyTerm.EXPECTED)
            .select_related('policy__client', 'broker').order_by('-submitted_at')[:8],
            latest=Statement.objects.first())
        if ctx['latest']:
            ctx['latest_recon'] = services.reconciliation(ctx['latest'])
            ctx['latest_exceptions'] = ctx['latest'].lines.filter(bucket='D').count()
        if is_owner(request.user):
            hist = []
            for s in Statement.objects.all()[:6]:
                r = services.reconciliation(s)
                hist.append(dict(s=s, **r))
            ctx['history'] = hist
    if me:
        mine = PolicyTerm.objects.filter(broker=me)
        ctx.update(me=me, my_open=mine.filter(status__in=PolicyTerm.OPEN).count(),
                   my_waiting=mine.filter(status__in=PolicyTerm.IN_QUEUE).count(),
                   my_changes=PolicyChange.objects.filter(broker=me).exclude(status=PolicyChange.DONE).count(),
                   my_recent=mine.select_related('policy__client', 'policy__insurer').order_by('-intake_month', '-id')[:8],
                   my_statement=BrokerStatement.objects.filter(broker=me, statement__status=Statement.APPROVED)
                   .select_related('statement').order_by('-statement__month').first())
    return render(request, 'desk/home.html', ctx)


# ------------------------------------------------------------------ policies

@member_required
def policy_list(request):
    qs = PolicyTerm.objects.select_related('policy__client', 'policy__insurer', 'broker')
    me = broker_of(request.user)
    if not is_office(request.user):
        qs = qs.filter(broker=me)
    f = dict(q=request.GET.get('q', '').strip(), status=request.GET.get('status', ''),
             broker=request.GET.get('broker', ''), month=request.GET.get('month', ''), line=request.GET.get('line', ''))
    if f['q']:
        qs = qs.filter(Q(policy__client__name__icontains=f['q']) | Q(policy__policy_number__icontains=f['q'])
                       | Q(policy__client__customer_number=f['q']))
    if f['status'] == 'open':
        qs = qs.filter(status__in=PolicyTerm.OPEN)
    elif f['status']:
        qs = qs.filter(status=f['status'])
    if f['broker'] and is_office(request.user):
        qs = qs.filter(broker_id=f['broker'])
    m = _month(f['month'])
    if m:
        qs = qs.filter(intake_month=m)
    if f['line']:
        qs = qs.filter(policy__line=f['line'])
    qs = qs.order_by('-intake_month', '-id')
    page = Paginator(qs, 50).get_page(request.GET.get('page'))
    keep = request.GET.copy()
    keep.pop('page', None)
    return render(request, 'desk/policy_list.html', dict(
        page=page, f=f, statuses=PolicyTerm.STATUSES, lines=Policy.LINES, keep=keep.urlencode(),
        brokers=Broker.objects.exclude(role=Broker.HOUSE) if is_office(request.user) else None))


@member_required
def intake_new(request):
    me = broker_of(request.user)
    office = is_office(request.user)
    if not office and not me:
        raise PermissionDenied
    renew_of = None
    initial = {}
    if request.GET.get('from'):
        renew_of = _term_or_404(request, int(request.GET['from']))
        p = renew_of.policy
        initial = dict(broker=renew_of.broker, client_name=p.client.name, customer_number=p.client.customer_number,
                       line=p.line if p.line in ('Auto', 'Home', 'Commercial') else 'Commercial', insurer=p.insurer,
                       kind=PolicyTerm.RWL, term_start=renew_of.term_end, premium=renew_of.premium,
                       policy_number=p.policy_number)
    form = IntakeForm(request.POST or None, initial=initial, broker=None if office else me)
    if request.method == 'POST' and form.is_valid():
        c = form.cleaned_data
        broker = c['broker'] if office else me
        with transaction.atomic():
            ins = c['insurer']
            if c['new_insurer']:
                ins = Insurer.objects.get_or_create(name=c['new_insurer'].strip())[0]
            if renew_of:
                policy = renew_of.policy
                if c['policy_number']:
                    policy.policy_number = c['policy_number']
                policy.broker = broker
                policy.save()
            else:
                client = None
                if c['customer_number']:
                    client = Client.objects.filter(customer_number=c['customer_number']).first()
                if client is None:
                    client = Client.objects.filter(name__iexact=c['client_name'], customer_number=c['customer_number']).first()
                if client is None:
                    client = Client.objects.create(name=c['client_name'], customer_number=c['customer_number'])
                policy = Policy.objects.create(client=client, insurer=ins, line=c['line'],
                                               policy_number=c['policy_number'], broker=broker)
            t = PolicyTerm.objects.create(
                policy=policy, broker=broker, kind=c['kind'], term_start=c['term_start'], term_end=None,
                premium=c['premium'], intake_month=month_start(c['term_start']), renewal_of=renew_of,
                notes=c['notes'], submitted_by=request.user,
                status=PolicyTerm.SUBMITTED)
            audit(request.user, 'Added next term for upload' if renew_of else 'Added for upload', t,
                  detail=' · '.join(x for x in [
                      t.get_kind_display(), str(policy.insurer or ins or ''), 'starts %s' % t.term_start.strftime('%b %-d, %Y'),
                      'premium $%s' % ('{:,.2f}'.format(t.premium) if t.premium is not None else '-'),
                      'broker %s' % (broker or '-'), ('note: %s' % t.notes) if t.notes else ''] if x))
        messages.success(request, 'Added. It is now in the upload queue.')
        return redirect('term_detail', t.pk)
    return render(request, 'desk/intake.html', dict(form=form, renew_of=renew_of))


@member_required
def term_detail(request, pk):
    t = _term_or_404(request, pk)
    lines = (StatementLine.objects.filter(Q(term=t) | Q(created_term=t)).select_related('statement', 'broker')
             .order_by('statement__month', 'sid'))
    if not is_office(request.user):
        lines = lines.filter(statement__status=Statement.APPROVED)
    chain = list(t.policy.terms.select_related('broker').order_by('term_start', 'id'))
    events = AuditEvent.objects.filter(Q(policy=t.policy) | Q(object_type='PolicyTerm', object_id=str(t.pk))) \
        .select_related('user')[:200]
    return render(request, 'desk/term_detail.html', dict(
        t=t, lines=lines, chain=chain, events=events, number_form=PolicyNumberForm(initial={'policy_number': t.policy.policy_number}),
        changes=t.policy.changes.select_related('requested_by', 'picked_by', 'done_by'),
        change_form=ChangeRequestForm(), can_request_change=t.status in CHANGEABLE, urgencies=PolicyChange.URGENCIES,
        my_broker_id=getattr(broker_of(request.user), 'id', None),
        can_edit=is_office(request.user) or (t.status == PolicyTerm.SUBMITTED and t.broker == broker_of(request.user))))


@require_POST
@member_required
def term_action(request, pk, action):
    t = _term_or_404(request, pk)
    office = is_office(request.user)
    now = timezone.now()
    back = request.POST.get('next') or reverse('term_detail', args=[t.pk])
    old_status, old_number = t.get_status_display(), t.policy.policy_number
    label, detail = None, ''

    def set_number():
        f = PolicyNumberForm(request.POST)
        if not f.is_valid():
            return False
        p = t.policy
        p.policy_number = f.cleaned_data['policy_number'].strip()
        p.save(update_fields=['policy_number'])
        return True

    if action == 'pickup' and office and t.status in (PolicyTerm.SUBMITTED, PolicyTerm.EXPECTED):
        t.status, t.picked_by, t.picked_at = PolicyTerm.PROCESSING, request.user, now
        label = 'Picked up for upload'
        if t.submitted_at:
            detail = 'Had been waiting %s' % _span(now - t.submitted_at)
    elif action == 'release' and office and t.status == PolicyTerm.PROCESSING:
        if t.picked_by:
            detail = 'Was being processed by %s%s' % (t.picked_by.get_full_name() or t.picked_by.username,
                                                      ' for %s' % _span(now - t.picked_at) if t.picked_at else '')
        t.status, t.picked_by, t.picked_at = PolicyTerm.SUBMITTED, None, None
        label = 'Put back in the queue'
    elif action == 'uploaded' and office and t.status in (PolicyTerm.SUBMITTED, PolicyTerm.EXPECTED, PolicyTerm.PROCESSING):
        if not set_number():                         # uploading ends with the policy number
            messages.error(request, 'Enter the policy number to mark it uploaded.')
            return redirect(back)
        if not t.picked_by_id:
            t.picked_by, t.picked_at = request.user, now
        if t.picked_at:
            detail = 'Took %s from pick-up' % _span(now - t.picked_at)
        t.status, t.uploaded_by, t.uploaded_at = PolicyTerm.UPLOADED, request.user, now
        label = 'Marked uploaded'
    elif action == 'number' and office and t.status in PolicyTerm.OPEN:
        if not set_number():                         # fix a typo in the policy number; the status stays as it is
            messages.error(request, 'Enter the policy number.')
            return redirect(back)
        label = 'Corrected policy #'
    elif action == 'lost' and office and t.status in PolicyTerm.OPEN:
        t.status, label = PolicyTerm.LOST, 'Marked lost'
    elif action == 'cancelled' and office and t.status in PolicyTerm.OPEN:
        t.status, label = PolicyTerm.CANCELLED, 'Marked cancelled'
    elif action == 'reopen' and is_owner(request.user) and t.status in (PolicyTerm.LOST, PolicyTerm.CANCELLED):
        t.status = PolicyTerm.UPLOADED if t.policy.policy_number else PolicyTerm.SUBMITTED
        t.picked_by, t.picked_at = None, None
        label = 'Reopened'
    elif action == 'withdraw' and t.status == PolicyTerm.SUBMITTED and (office or t.broker == broker_of(request.user)):
        audit(request.user, 'Withdrew upload request', t, detail='%s · starts %s · premium $%s · broker %s' % (
            t.get_kind_display(), t.term_start.strftime('%b %-d, %Y'),
            '{:,.2f}'.format(t.premium) if t.premium is not None else '-', t.broker or '-'),
            changes=[('Status', old_status, 'Withdrawn')])
        policy = t.policy
        t.delete()
        if not policy.terms.exists():
            policy.delete()
        messages.success(request, 'Withdrawn.')
        return redirect('policy_list')
    else:
        raise PermissionDenied
    t.save()
    audit(request.user, label, t, detail=detail,
          changes=[('Status', old_status, t.get_status_display()), ('Policy #', old_number, t.policy.policy_number)])
    messages.success(request, '%s: %s' % (t.policy.client.name, t.get_status_display()))
    return redirect(back)


def _span(delta):
    """'40 minutes', '5 hours', '2 days'."""
    secs = max(0, delta.total_seconds())
    if secs < 3600:
        n, unit = max(1, int(secs // 60)), 'minute'
    elif secs < 86400:
        n, unit = int(secs // 3600), 'hour'
    else:
        n, unit = int(secs // 86400), 'day'
    return '%d %s%s' % (n, unit, '' if n == 1 else 's')


# ------------------------------------------------------------------ policy changes (PCH)

@require_POST
@member_required
def change_new(request, pk):
    t = _term_or_404(request, pk)                       # a broker can only reach their own policies
    if t.status not in CHANGEABLE:
        raise PermissionDenied
    f = ChangeRequestForm(request.POST)
    if not f.is_valid():
        messages.error(request, 'Describe the change you need and pick how urgent it is.')
        return redirect('term_detail', t.pk)
    c = PolicyChange.objects.create(policy=t.policy, term=t, broker=t.broker or t.policy.broker,
                                    request=f.cleaned_data['request'].strip(), urgency=f.cleaned_data['urgency'],
                                    requested_by=request.user)
    audit(request.user, 'Requested a change (PCH)', c, detail=c.request,
          changes=[('Urgency', '', c.get_urgency_display()), ('Status', '', c.get_status_display())])
    messages.success(request, 'Change request sent (%s). It is in the upload queue as a PCH.' % c.urgency_word.lower())
    return redirect('term_detail', t.pk)


def _change_mine(request, c):
    return c.broker_id is not None and c.broker_id == getattr(broker_of(request.user), 'id', None)


@require_POST
@member_required
def change_action(request, pk, action):
    c = get_object_or_404(PolicyChange.objects.select_related('policy__client'), pk=pk)
    office = is_office(request.user)
    mine = _change_mine(request, c)
    if not (office or mine):
        raise Http404
    now = timezone.now()
    back = request.POST.get('next') or (reverse('term_detail', args=[c.term_id]) if c.term_id else reverse('upload_queue'))
    old_status, old_urgency = c.get_status_display(), c.get_urgency_display()
    detail = ''
    if action == 'pickup' and office and c.status == PolicyChange.SUBMITTED:
        c.status, c.picked_by, c.picked_at = PolicyChange.PROCESSING, request.user, now
        label, detail = 'Picked up PCH', 'Had been waiting %s' % _span(now - c.requested_at)
    elif action == 'release' and office and c.status == PolicyChange.PROCESSING:
        if c.picked_by:
            detail = 'Was being processed by %s' % (c.picked_by.get_full_name() or c.picked_by.username)
        c.status, c.picked_by, c.picked_at = PolicyChange.SUBMITTED, None, None
        label = 'Put PCH back in the queue'
    elif action == 'done' and office and c.status in (PolicyChange.SUBMITTED, PolicyChange.PROCESSING):
        if not c.picked_by_id:
            c.picked_by, c.picked_at = request.user, now
        c.status, c.done_by, c.done_at = PolicyChange.DONE, request.user, now
        c.outcome = request.POST.get('outcome', '').strip()[:2000]
        label = 'Finished PCH'
        detail = ('Note: %s · ' % c.outcome if c.outcome else '') + 'took %s from request' % _span(now - c.requested_at)
    elif action == 'urgency' and c.status != PolicyChange.DONE and (office or mine):
        f = UrgencyForm(request.POST)
        if not f.is_valid():
            raise PermissionDenied
        c.urgency = f.cleaned_data['urgency']
        label = 'Changed PCH urgency'
    elif action == 'withdraw' and c.status == PolicyChange.SUBMITTED:
        audit(request.user, 'Withdrew PCH', c, detail=c.request,
              changes=[('Status', old_status, 'Withdrawn'), ('Urgency', old_urgency, old_urgency)])
        c.delete()
        messages.success(request, 'Change request withdrawn.')
        return redirect(back)
    else:
        raise PermissionDenied
    c.save()
    audit(request.user, label, c, detail=detail,
          changes=[('Status', old_status, c.get_status_display()), ('Urgency', old_urgency, c.get_urgency_display())])
    messages.success(request, 'PCH for %s: %s · %s' % (c.policy.client.name, c.get_status_display(), c.urgency_word))
    return redirect(back)


@member_required
def term_edit(request, pk):
    t = _term_or_404(request, pk)
    office = is_office(request.user)
    if not (office or (t.status == PolicyTerm.SUBMITTED and t.broker == broker_of(request.user))):
        raise PermissionDenied
    form = TermEditForm(request.POST or None, instance=t)
    pform = PolicyEditForm(request.POST or None, instance=t.policy, prefix='p') if office else None
    if request.method == 'POST' and form.is_valid() and (pform is None or pform.is_valid()):
        changes = form_changes(form) + form_changes(pform)        # before saving, while the old values are known
        old_term_broker = str(t.broker or '')
        form.save()
        if pform:
            pform.save()
            if t.broker_id != t.policy.broker_id and t.status in PolicyTerm.OPEN:
                t.broker = t.policy.broker
                t.save(update_fields=['broker'])
                changes.append(('Broker on this term', old_term_broker, str(t.broker or '')))
        if changes:
            audit(request.user, 'Edited policy', t, changes=changes)
        messages.success(request, 'Saved.')
        return redirect('term_detail', t.pk)
    return render(request, 'desk/term_edit.html', dict(t=t, form=form, pform=pform))


# ------------------------------------------------------------------ office queues

@office_required
def upload_queue(request):
    """Waiting -> Processing -> done, for new uploads and for PCH change requests together."""
    sel = ('policy__client', 'policy__insurer', 'broker', 'picked_by')
    csel = ('policy__client', 'policy__insurer', 'broker', 'picked_by', 'requested_by', 'term')
    week = timezone.now() - dt.timedelta(days=7)
    mine = request.GET.get('mine') == '1'

    def rows(terms, changes, key_t, key_c):
        """Red PCH requests first, then yellow, then everything else; oldest first within each."""
        out = [dict(kind='term', o=o, since=getattr(o, key_t), rank=2) for o in terms] + \
              [dict(kind='change', o=o, since=getattr(o, key_c), rank=o.urgency_rank) for o in changes]
        return sorted(out, key=lambda r: (r['rank'], r['since'] or timezone.now()))

    waiting = rows(PolicyTerm.objects.filter(status=PolicyTerm.SUBMITTED).select_related(*sel),
                   PolicyChange.objects.filter(status=PolicyChange.SUBMITTED).select_related(*csel),
                   'submitted_at', 'requested_at')
    pt = PolicyTerm.objects.filter(status=PolicyTerm.PROCESSING).select_related(*sel)
    pc = PolicyChange.objects.filter(status=PolicyChange.PROCESSING).select_related(*csel)
    if mine:
        pt, pc = pt.filter(picked_by=request.user), pc.filter(picked_by=request.user)
    processing = rows(pt, pc, 'picked_at', 'picked_at')
    done = rows(PolicyTerm.objects.filter(status=PolicyTerm.UPLOADED, uploaded_at__gte=week).select_related(*sel),
                PolicyChange.objects.filter(status=PolicyChange.DONE, done_at__gte=week).select_related(*csel),
                'uploaded_at', 'done_at')
    done.sort(key=lambda r: r['since'] or timezone.now(), reverse=True)
    return render(request, 'desk/queue.html', dict(waiting=waiting, processing=processing, done=done, mine=mine))


@office_required
def renewals(request):
    today = timezone.localdate().replace(day=1)
    m = _month(request.GET.get('month'), services.add_months(today, 1))
    if request.method == 'POST':
        made = services.create_expected_renewals(m, request.user)
        messages.success(request, '%d renewals added as expected for %s.' % (len(made), m.strftime('%B %Y')))
        return redirect(reverse('renewals') + '?month=' + m.strftime('%Y-%m'))
    expected = (PolicyTerm.objects.filter(status=PolicyTerm.EXPECTED, intake_month=m)
                .select_related('policy__client', 'policy__insurer', 'broker').order_by('term_start'))
    due = services.renewals_due(m)
    return render(request, 'desk/renewals.html', dict(
        month=m, expected=expected, due=due, prev=services.add_months(m, -1), next=services.add_months(m, 1)))


# ------------------------------------------------------------------ payroll

@office_required
def statement_list(request):
    rows = []
    for s in Statement.objects.all():
        rows.append(dict(s=s, r=services.reconciliation(s), held=s.lines.filter(bucket='D').count(),
                         counts=services.bucket_counts(s)))
    return render(request, 'desk/statement_list.html', dict(rows=rows))


@owner_required
def statement_upload(request):
    form = StatementUploadForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        c = form.cleaned_data
        import os
        import tempfile
        with tempfile.NamedTemporaryFile(suffix='.pdf', delete=False) as tmp:
            for chunk in c['pdf'].chunks():
                tmp.write(chunk)
        try:
            rows = services.parse_statement_pdf(tmp.name)
        except Exception as e:
            form.add_error('pdf', 'Could not read this PDF: %s' % e)
            os.unlink(tmp.name)
            return render(request, 'desk/statement_upload.html', dict(form=form))
        os.unlink(tmp.name)
        with transaction.atomic():
            s = Statement.objects.create(month=c['month'], pdf=c['pdf'], paid_on=c['paid_on'], overrides=c['overrides'],
                                         eo_premium=c['eo_premium'], voip=c['voip'], other_deductions=c['other_deductions'],
                                         transfer_total=c['transfer_total'], parsed=rows, imported_by=request.user)
            audit(request.user, 'Imported head office statement', s, detail='%d lines read from %s' % (len(rows), s.pdf.name.rsplit('/', 1)[-1]))
            services.run_matching(s, request.user)
            if c['ar_chargebacks'].strip():
                _, problems = services.add_ar_chargebacks(s, c['ar_chargebacks'], request.user)
                for p in problems:
                    messages.warning(request, p)
        messages.success(request, '%s imported and matched: %s' % (s.label, services.summary_text(s)))
        return redirect('statement_detail', s.pk)
    return render(request, 'desk/statement_upload.html', dict(form=form))


@office_required
def statement_detail(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    counts = services.bucket_counts(s)
    by_bucket = {b: s.lines.filter(bucket=b).aggregate(n=Count('id'), c=Sum('commission'), p=Sum('producer_pay'))
                 for b, _ in StatementLine.BUCKETS}
    return render(request, 'desk/statement_detail.html', dict(
        s=s, r=services.reconciliation(s), counts=counts, by_bucket=by_bucket, buckets=StatementLine.BUCKETS, bucket_help=StatementLine.BUCKET_HELP,
        totals=services.broker_totals(s), adjustments=s.adjustments.select_related('broker'),
        figures=StatementFiguresForm(instance=s), adj_form=AdjustmentForm(), cb_form=ChargebackForm(),
        flagged=s.lines.exclude(flags='').count(),
        broker_statements={bs.broker_id: bs for bs in s.broker_statements.all()}))


@require_POST
@owner_required
def statement_figures(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    f = StatementFiguresForm(request.POST, instance=s)
    if f.is_valid():
        changes = form_changes(f)
        f.save()
        if changes:
            audit(request.user, 'Edited statement figures', s, changes=changes)
        messages.success(request, 'Saved.')
    else:
        messages.error(request, 'Check the figures: %s' % f.errors.as_text())
    return redirect('statement_detail', s.pk)


@require_POST
@office_required
def statement_rematch(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    try:
        services.run_matching(s, request.user)
        messages.success(request, 'Matched again: %s' % services.summary_text(s))
    except ValueError as e:
        messages.error(request, str(e))
    return redirect('statement_detail', s.pk)


@require_POST
@owner_required
def statement_approve(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    try:
        services.approve(s, request.user)
        messages.success(request, '%s approved. %d broker statements are ready.' % (s.label, s.broker_statements.count()))
    except ValueError as e:
        messages.error(request, str(e))
    return redirect('statement_detail', s.pk)


@require_POST
@owner_required
def statement_rebuild(request, pk):
    s = get_object_or_404(Statement, pk=pk, status=Statement.APPROVED)
    made = services.build_broker_statements(s)
    audit(request.user, 'Rebuilt broker statement PDFs', s, detail='%d statements' % len(made))
    messages.success(request, '%d broker statements rebuilt.' % len(made))
    return redirect('statement_detail', s.pk)


@require_POST
@owner_required
def statement_email(request, pk):
    s = get_object_or_404(Statement, pk=pk, status=Statement.APPROVED)
    try:
        sent, skipped = services.email_statements(s, request.user)
    except Exception as e:
        messages.error(request, 'Email failed: %s. Check the email settings.' % e)
        return redirect('statement_detail', s.pk)
    messages.success(request, '%d statements emailed.' % sent)
    if skipped:
        messages.warning(request, 'No email address for: %s. Add one on the Brokers page.' % ', '.join(skipped))
    return redirect('statement_detail', s.pk)


@require_POST
@owner_required
def adjustment_add(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    if 'text' in request.POST:
        f = ChargebackForm(request.POST)
        if f.is_valid():
            added, problems = services.add_ar_chargebacks(s, f.cleaned_data['text'], request.user)
            for p in problems:
                messages.warning(request, p)
            if added:
                messages.success(request, '%d charge-backs added.' % len(added))
    else:
        f = AdjustmentForm(request.POST)
        if f.is_valid():
            a = f.save(commit=False)
            a.statement, a.created_by = s, request.user
            a.save()
            audit(request.user, 'Added adjustment', s, detail='%s · %s · $%s · %s' % (a.broker, a.get_kind_display(), '{:,.2f}'.format(a.amount), a.description))
            messages.success(request, 'Adjustment added.')
        else:
            messages.error(request, f.errors.as_text())
    return redirect('statement_detail', s.pk)


@require_POST
@owner_required
def adjustment_delete(request, pk):
    a = get_object_or_404(Adjustment, pk=pk)
    s = a.statement
    if s.is_approved:
        raise PermissionDenied
    audit(request.user, 'Deleted adjustment', s, detail='%s · %s · $%s · %s' % (a.broker, a.get_kind_display(), '{:,.2f}'.format(a.amount), a.description))
    a.delete()
    return redirect('statement_detail', s.pk)


@office_required
def statement_lines(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    qs = s.lines.select_related('broker', 'term__policy')
    f = dict(bucket=request.GET.get('bucket', ''), broker=request.GET.get('broker', ''), q=request.GET.get('q', '').strip(),
             flagged=request.GET.get('flagged', ''))
    if f['bucket']:
        qs = qs.filter(bucket=f['bucket'])
    if f['broker']:
        qs = qs.filter(broker_id=f['broker'])
    if f['q']:
        qs = qs.filter(Q(insured__icontains=f['q']) | Q(policy_number__icontains=f['q']) | Q(invoice=f['q']))
    if f['flagged']:
        qs = qs.exclude(flags='')
    agg = qs.aggregate(c=Sum('commission'), p=Sum('producer_pay'), h=Sum('house_keep'))
    page = Paginator(qs, 100).get_page(request.GET.get('page'))
    keep = request.GET.copy()
    keep.pop('page', None)
    return render(request, 'desk/statement_lines.html', dict(
        s=s, page=page, f=f, agg=agg, buckets=StatementLine.BUCKETS, keep=keep.urlencode(),
        brokers=Broker.objects.filter(id__in=s.lines.values('broker')).order_by('name')))


@office_required
def statement_exceptions(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    held = s.lines.filter(bucket='D').order_by('-commission')
    manual = s.lines.exclude(override_broker=None).select_related('broker')
    flagged = s.lines.exclude(flags='').exclude(bucket='D').select_related('broker', 'term')
    return render(request, 'desk/exceptions.html', dict(
        s=s, held=held, manual=manual, flagged=flagged,
        brokers=Broker.objects.filter(active=True).order_by('name')))


@require_POST
@office_required
def line_assign(request, pk):
    line = get_object_or_404(StatementLine, pk=pk)
    if line.statement.is_approved:
        messages.error(request, 'This month is approved.')
    elif request.POST.get('clear'):
        services.clear_assignment(line, request.user)
        messages.success(request, 'Assignment removed; matched again.')
    else:
        f = AssignForm(request.POST)
        if f.is_valid():
            services.assign_line(line, f.cleaned_data['broker'], f.cleaned_data['note'], request.user)
            messages.success(request, '%s assigned to %s; matched again.' % (line.insured, f.cleaned_data['broker']))
        else:
            messages.error(request, 'Pick a broker.')
    return redirect('statement_exceptions', line.statement_id)


def _can_see_statement(user, bs):
    if is_office(user):
        return True
    return bs.broker == broker_of(user) and bs.statement.is_approved


@member_required
def broker_statement_pdf(request, pk):
    bs = get_object_or_404(BrokerStatement.objects.select_related('broker', 'statement'), pk=pk)
    if not _can_see_statement(request.user, bs) or not bs.pdf:
        raise Http404
    return FileResponse(bs.pdf.open('rb'), content_type='application/pdf', as_attachment=False,
                        filename='%s - %s.pdf' % (services.safe_name(bs.broker.name), bs.statement.label))


@office_required
def statements_zip(request, pk):
    s = get_object_or_404(Statement, pk=pk, status=Statement.APPROVED)
    name, data = services.statements_zip(s)
    resp = HttpResponse(data, content_type='application/zip')
    resp['Content-Disposition'] = 'attachment; filename="%s"' % name
    return resp


@office_required
def statement_pdf(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    return FileResponse(s.pdf.open('rb'), content_type='application/pdf', filename='%s head office statement.pdf' % s.label)


@member_required
def my_statements(request):
    me = broker_of(request.user)
    if not me:
        raise Http404
    rows = BrokerStatement.objects.filter(broker=me, statement__status=Statement.APPROVED).select_related('statement').order_by('-statement__month')
    return render(request, 'desk/my_statements.html', dict(rows=rows, me=me))


# ------------------------------------------------------------------ brokers, people, audit

@owner_required
def broker_list(request):
    rows = (Broker.objects.annotate(open=Count('terms', filter=Q(terms__status__in=PolicyTerm.OPEN)))
            .select_related('user').order_by('-active', 'name'))
    return render(request, 'desk/broker_list.html', dict(rows=rows))


@owner_required
def broker_edit(request, pk=None):
    b = get_object_or_404(Broker, pk=pk) if pk else None
    form = BrokerForm(request.POST or None, instance=b, prefix='b')
    rform = RateForm(prefix='r')
    if request.method == 'POST' and 'merge_into' in request.POST and b:
        dst = get_object_or_404(Broker, pk=request.POST['merge_into'])
        try:
            n = services.merge_brokers(b, dst, request.user)
            messages.success(request, '%s merged into %s (%d policy terms moved).' % (b.name, dst.name, n))
            return redirect('broker_edit', dst.pk)
        except ValueError as e:
            messages.error(request, str(e))
            return redirect('broker_edit', b.pk)
    if request.method == 'POST' and 'r-rate_pct' in request.POST and b:
        rform = RateForm(request.POST, prefix='r')
        if rform.is_valid():
            with transaction.atomic():
                r = rform.save(commit=False)
                r.broker, r.created_by = b, request.user
                r.rate = (rform.cleaned_data['rate_pct'] / 100).quantize(Decimal('0.0001'))
                prev = b.rates.filter(effective_to__isnull=True, effective_from__lt=r.effective_from).first()
                before = pct(prev.rate) if prev else ''
                if prev:
                    prev.effective_to = r.effective_from - dt.timedelta(days=1)
                    prev.save(update_fields=['effective_to'])
                r.save()
            audit(request.user, 'Set commission rate', b,
                  detail='From %s · %s%s' % (r.effective_from.strftime('%b %-d, %Y'), r.get_source_display(),
                                             ' · %s' % r.note if r.note else ''),
                  changes=[('Rate', before, pct(r.rate))])
            messages.success(request, 'Rate saved.')
            return redirect('broker_edit', b.pk)
    elif request.method == 'POST' and form.is_valid():
        changes = form_changes(form)
        b = form.save()
        if changes:
            audit(request.user, 'Edited broker' if pk else 'Added broker', b, changes=changes)
        messages.success(request, 'Saved.')
        return redirect('broker_edit', b.pk)
    return render(request, 'desk/broker_edit.html', dict(
        b=b, form=form, rform=rform, rates=b.rates.all() if b else [],
        others=Broker.objects.exclude(pk=b.pk).order_by('name') if b else [],
        n_terms=b.terms.count() if b else 0))


@owner_required
def people(request):
    form = InviteForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        c = form.cleaned_data
        email = c['email'].lower()
        u, made = User.objects.get_or_create(username=email, defaults=dict(email=email))
        if made:
            u.set_unusable_password()
            u.save()
        if c['role'] == 'owner':
            u.groups.add(Group.objects.get_or_create(name=OWNERS)[0])
        if c['role'] == 'staff':
            u.groups.add(Group.objects.get_or_create(name=STAFF)[0])
        if c['broker']:
            b = c['broker']
            Broker.objects.filter(user=u).exclude(pk=b.pk).update(user=None)
            b.user, b.email = u, email
            b.save(update_fields=['user', 'email'])
        link = send_invite(u, request.build_absolute_uri('/'))
        audit(request.user, 'Invited user', u, detail='%s as %s%s' % (email, dict(form.fields['role'].choices).get(c['role'], c['role']),
                                                              ' · linked to broker %s' % c['broker'] if c['broker'] else ''))
        messages.success(request, 'Invited %s. If the email doesn\'t arrive, send them this link: %s' % (email, link))
        return redirect('people')
    users = User.objects.prefetch_related('groups').select_related('broker').order_by('username')
    return render(request, 'desk/people.html', dict(form=form, users=users))


@require_POST
@owner_required
def person_disable(request, pk):
    u = get_object_or_404(User, pk=pk)
    if u == request.user:
        raise PermissionDenied
    u.is_active = not u.is_active
    u.save(update_fields=['is_active'])
    audit(request.user, 'Turned login on' if u.is_active else 'Turned login off', u, changes=[('Can sign in', 'No' if u.is_active else 'Yes', 'Yes' if u.is_active else 'No')])
    return redirect('people')


@owner_required
def audit_log(request):
    qs = AuditEvent.objects.select_related('user', 'policy')
    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(Q(subject__icontains=q) | Q(detail__icontains=q) | Q(action__icontains=q) |
                       Q(user__username__icontains=q) | Q(user__first_name__icontains=q) |
                       Q(user__last_name__icontains=q) | Q(policy__policy_number__icontains=q))
    page = Paginator(qs, 100).get_page(request.GET.get('page'))
    return render(request, 'desk/audit.html', dict(page=page, q=q, keep=urlencode({'q': q}) if q else ''))
