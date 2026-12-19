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
from django.contrib.auth.decorators import login_required

from . import payroll_io, services
from .forms import (BrokerForm, ChangeRequestForm, IntakeForm, InviteForm, PayrollUploadForm, PolicyEditForm,
                    PersonForm, PolicyNumberForm, RateForm, TermEditForm, UrgencyForm)
from .history import form_changes, pct
from .invites import send_invite
from .models import (AuditEvent, AuthorizedUser, Broker, BrokerStatement, Client, Insurer, Policy, PolicyChange, PolicyTerm,
                     Statement, audit, display_name, exec_and_rep, month_start)
from .roles import (ACCOUNTING, OWNERS, STAFF, accounting_required, broker_of, can_add_policy, does_renewals,
                    is_accounting, is_office, is_owner, is_staff_only, lists_all_policies, member_required, home_required,
                    office_required, owner_required, require, sees_all_policies, sees_statements, my_terms_q, book_q, writes_policy)
from .roles import who as _who


def _month(s, default=None):
    try:
        return dt.date.fromisoformat(s + '-01') if s else default
    except ValueError:
        return default


# a PCH only makes sense once the policy is going in
CHANGEABLE = (PolicyTerm.PROCESSING, PolicyTerm.FOLLOW_UP, PolicyTerm.PENDING_PAYMENT, PolicyTerm.SETTLED)


def _term_or_404(request, pk):
    t = get_object_or_404(PolicyTerm.objects.select_related('policy__client', 'policy__insurer', 'broker', 'account_rep__broker'), pk=pk)
    if not sees_all_policies(request.user) and not writes_policy(request.user, t):
        raise Http404
    return t


class NoAccess(Exception):
    pass


def _my_policy_ids(user):
    """Policies a broker may open: ones they own now, or any year they were the broker on."""
    me = broker_of(user)
    if me is None:
        return Policy.objects.none().values('id')
    return Policy.objects.filter(Q(broker=me) | my_terms_q(user, 'terms__')).values('id')


def _writer_of(t):
    """The broker who wrote a policy year: its account rep when they are a child of the account exec, else the exec."""
    return t.paid_to


def _my_changes_q(user):
    """PCHs that belong in someone's own book on the home page: same rule as their policies (book_q)."""
    me = broker_of(user)
    q = book_q(user, 'term__') | Q(requested_by=_who(user))
    return q | Q(term__isnull=True, broker=me) if me is not None else q


def _can_open_policy(user, policy):
    return sees_all_policies(user) or Policy.objects.filter(pk=policy.pk, id__in=_my_policy_ids(user)).exists()


def _policy_url(t):
    """The policy's own page, on this year of it when it isn't the latest."""
    url = reverse('policy_detail', args=[t.policy_id])
    latest = t.policy.latest_term()
    return url if latest is None or latest.pk == t.pk else '%s?year=%d' % (url, t.pk)


def _latest_ids(qs_policies=None):
    """The latest year of every policy (one row per policy)."""
    from django.db.models import OuterRef, Subquery
    newest = PolicyTerm.objects.filter(policy=OuterRef('pk')).order_by('-term_start', '-id').values('id')[:1]
    return (qs_policies if qs_policies is not None else Policy.objects.all()).annotate(t=Subquery(newest)).values('t')


def _no_access(request, what='policy'):
    return render(request, 'desk/no_access.html', dict(what=what), status=403)


# ------------------------------------------------------------------ home

@home_required
def home(request):
    today = timezone.localdate()
    this_month = today.replace(day=1)
    ctx = dict(this_month=this_month, hello_name=display_name(request.user).split(' ')[0])
    me = broker_of(request.user)
    if is_staff_only(request.user):
        # office staff: their own work and what's waiting, nothing else
        u = request.user
        ctx.update(
            my_uploading=PolicyTerm.objects.filter(status=PolicyTerm.PROCESSING, picked_by=u).count(),
            my_pch_active=PolicyChange.objects.filter(status=PolicyChange.PROCESSING, picked_by=u).count(),
            my_uploaded_month=PolicyTerm.objects.filter(uploaded_by=u, uploaded_at__date__gte=this_month).count(),
            my_uploaded_total=PolicyTerm.objects.filter(uploaded_by=u).count(),
            my_pch_done_month=PolicyChange.objects.filter(done_by=u, done_at__date__gte=this_month).count(),
            my_pch_done_total=PolicyChange.objects.filter(done_by=u).count(),
            to_upload=PolicyTerm.objects.filter(status=PolicyTerm.SUBMITTED).count(),
            pch_waiting=PolicyChange.objects.filter(status=PolicyChange.SUBMITTED).count(),
            pch_red=PolicyChange.objects.filter(status__in=PolicyChange.WITH_OFFICE, urgency=PolicyChange.RED).count())
    elif is_office(request.user):
        open_qs = PolicyTerm.objects.filter(status__in=PolicyTerm.OPEN)
        ctx.update(
            in_queue=PolicyTerm.objects.filter(status__in=PolicyTerm.IN_QUEUE).count(),
            pch_with_office=PolicyChange.objects.filter(status__in=PolicyChange.WITH_OFFICE).count(),
            pch_red=PolicyChange.objects.filter(status__in=PolicyChange.WITH_OFFICE, urgency=PolicyChange.RED).count(),
            renewals_this=PolicyTerm.objects.filter(status=PolicyTerm.EXPECTED, intake_month=this_month).count(),
            renewals_due_next=services.renewals_due(services.add_months(this_month, 1)).count(),
            open_count=open_qs.count(),
            followups_all=PolicyTerm.objects.filter(status=PolicyTerm.FOLLOW_UP).count()
            + PolicyChange.objects.filter(status=PolicyChange.FOLLOW_UP).count(),
            recent=PolicyTerm.objects.filter(source=PolicyTerm.APP).exclude(status=PolicyTerm.EXPECTED)
            .select_related('policy__client', 'broker', 'account_rep__broker').order_by('-submitted_at')[:8])
    if is_owner(request.user):
        ctx['history'] = Statement.objects.all()[:6]
    if is_accounting(request.user):
        ctx['latest'] = Statement.objects.first()
        ctx['open_count_all'] = PolicyTerm.objects.filter(status__in=PolicyTerm.OPEN).count()
    if me:
        mine = PolicyTerm.objects.filter(book_q(request.user))
        written = (mine.filter(intake_month=this_month).exclude(status__in=[PolicyTerm.EXPECTED, PolicyTerm.LOST, PolicyTerm.CANCELLED])
                   .aggregate(s=Sum('premium'), n=Count('id')))
        ctx.update(me=me, my_open=mine.filter(status__in=PolicyTerm.OPEN).count(),
                   my_waiting=mine.filter(status__in=PolicyTerm.IN_QUEUE).count(),
                   my_changes=PolicyChange.objects.filter(_my_changes_q(request.user), status__in=PolicyChange.OPEN).count(),
                   my_written=written['s'] or Decimal('0'), my_written_n=written['n'],
                   my_followups=list(mine.filter(status=PolicyTerm.FOLLOW_UP)
                                     .select_related('policy__client', 'policy__insurer', 'uploaded_by').order_by('uploaded_at', 'id')),
                   my_change_followups=list(PolicyChange.objects.filter(_my_changes_q(request.user), status=PolicyChange.FOLLOW_UP)
                                            .select_related('policy__client', 'policy__insurer', 'done_by').order_by('done_at')),
                   my_recent=mine.select_related('policy__client', 'policy__insurer').order_by('-intake_month', '-id')[:8],
                   my_statement=BrokerStatement.objects.filter(broker=me, statement__status=Statement.APPROVED)
                   .select_related('statement').order_by('-statement__month').first() if sees_statements(request.user) else None)
    if me:
        ctx['my_followup_n'] = len(ctx['my_followups']) + len(ctx['my_change_followups'])
    return render(request, 'desk/home.html', ctx)


# ------------------------------------------------------------------ policies

@require(lambda u: lists_all_policies(u) or broker_of(u) is not None)
def policy_list(request):
    """Owners and accounting see every policy; a broker sees their own. Office staff work from the upload queue."""
    qs = PolicyTerm.objects.select_related('policy__client', 'policy__insurer', 'broker', 'account_rep__broker')
    me = broker_of(request.user)
    all_of_them = lists_all_policies(request.user)
    if not all_of_them:
        qs = qs.filter(book_q(request.user))
    f = dict(q=request.GET.get('q', '').strip(), status=request.GET.get('status', ''),
             broker=request.GET.get('broker', ''), month=request.GET.get('month', ''), line=request.GET.get('line', ''))
    if f['q']:
        qs = qs.filter(Q(policy__client__name__icontains=f['q']) | Q(policy__policy_number__icontains=f['q'])
                       | Q(policy__client__customer_number=f['q']))
    if f['status'] == 'open':
        qs = qs.filter(status__in=PolicyTerm.OPEN)
    elif f['status'] == 'queue':
        qs = qs.filter(status__in=PolicyTerm.IN_QUEUE)
    elif f['status']:
        qs = qs.filter(status=f['status'])
    if f['broker'] and all_of_them:
        qs = qs.filter(broker_id=f['broker'])
    m = _month(f['month'])
    if m:
        qs = qs.filter(intake_month=m)
    if f['line']:
        qs = qs.filter(policy__line=f['line'])
    # One row per policy (its latest year), unless you filter by status or payroll month: then every year that matches,
    # so a renewal pending payment shows even when last year's is settled.
    one_per_policy = not f['status'] and not m
    if one_per_policy:
        qs = qs.filter(id__in=_latest_ids())
    qs = qs.order_by('-intake_month', '-id')
    page = Paginator(qs, 50).get_page(request.GET.get('page'))
    keep = request.GET.copy()
    keep.pop('page', None)
    return render(request, 'desk/policy_list.html', dict(
        page=page, f=f, statuses=[(v, l) for v, l in PolicyTerm.STATUSES if v not in PolicyTerm.IN_QUEUE], lines=Policy.LINES, keep=keep.urlencode(), one_per_policy=one_per_policy,
        brokers=Broker.objects.exclude(role=Broker.HOUSE) if all_of_them else None, all_of_them=all_of_them))


@member_required
def intake_new(request):
    me = broker_of(request.user)
    office = is_owner(request.user)                 # owners add for any broker; brokers add for themselves
    if not can_add_policy(request.user):
        raise PermissionDenied
    renew_of = None
    initial = {}
    if request.GET.get('client'):
        cl = get_object_or_404(Client, pk=request.GET['client'])
        if sees_all_policies(request.user) or cl.policies.filter(id__in=_my_policy_ids(request.user)).exists():
            initial = dict(client_name=cl.name, customer_number=cl.customer_number)
    if request.GET.get('from'):
        renew_of = _term_or_404(request, int(request.GET['from']))
        p = renew_of.policy
        initial = dict(broker=_writer_of(renew_of), client_name=p.client.name, customer_number=p.client.customer_number,
                       line=p.line if p.line in ('Auto', 'Home', 'Commercial') else 'Commercial', insurer=p.insurer,
                       kind=PolicyTerm.RWL, term_start=renew_of.term_end, premium=renew_of.premium,
                       policy_number=p.policy_number)
    form = IntakeForm(request.POST or None, initial=initial, broker=None if office else me)
    if request.method == 'POST' and form.is_valid():
        c = form.cleaned_data
        writer = c['broker'] if office else me
        if renew_of and writer == _writer_of(renew_of):
            broker, account_rep = renew_of.broker, renew_of.account_rep      # a renewal keeps its exec and rep
        else:
            broker, account_rep = exec_and_rep(writer)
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
                notes=c['notes'], submitted_by=request.user, account_rep=account_rep,
                status=PolicyTerm.SUBMITTED)
            audit(request.user, 'Added renewal for upload' if renew_of else 'Added for upload', t,
                  detail=' · '.join(x for x in [
                      t.get_kind_display(), str(policy.insurer or ins or ''), 'starts %s' % t.term_start.strftime('%b %-d, %Y'),
                      'premium $%s' % ('{:,.2f}'.format(t.premium) if t.premium is not None else '-'),
                      'account exec %s' % (broker or '-'), ('account rep %s' % t.rep_name) if t.rep_name else '',
                      ('note: %s' % t.notes) if t.notes else ''] if x))
        messages.success(request, 'Added to the upload queue.')
        return redirect(_policy_url(t))
    return render(request, 'desk/intake.html', dict(form=form, renew_of=renew_of))


@member_required
def term_detail(request, pk):
    """Old links to one year of a policy open the policy's page on that year."""
    t = get_object_or_404(PolicyTerm.objects.select_related('policy'), pk=pk)
    if not _can_open_policy(request.user, t.policy):
        return _no_access(request)
    return redirect(_policy_url(t))


@member_required
def policy_detail(request, pk):
    """A policy's own page, at a link that can be shared: /policies/<id>/. Shows its latest year, or ?year=<id>."""
    policy = get_object_or_404(Policy.objects.select_related('client', 'insurer', 'broker'), pk=pk)
    if not _can_open_policy(request.user, policy):
        return _no_access(request)
    chain = list(policy.terms.select_related('broker', 'paid_statement', 'renewal_of', 'submitted_by', 'picked_by',
                                             'uploaded_by', 'followed_up_by').order_by('term_start', 'id'))
    if not chain:
        raise Http404
    t = chain[-1]
    if request.GET.get('year'):
        t = next((x for x in chain if str(x.pk) == request.GET['year']), t)
    t.policy = policy
    me = broker_of(request.user)
    office = is_office(request.user)
    mine = writes_policy(request.user, t)
    events = AuditEvent.objects.filter(policy=policy).select_related('user')[:200]
    others = (policy.client.policies.exclude(pk=policy.pk).select_related('insurer') if sees_all_policies(request.user)
              else policy.client.policies.exclude(pk=policy.pk).filter(id__in=_my_policy_ids(request.user)).select_related('insurer'))
    stages = [(PolicyTerm.SUBMITTED, 'Waiting to upload'), (PolicyTerm.PROCESSING, 'Processing upload'),
              (PolicyTerm.FOLLOW_UP, 'Pending follow-up'), (PolicyTerm.PENDING_PAYMENT, 'Pending payment'),
              (PolicyTerm.SETTLED, 'Settled')]
    stage_index = next((i for i, (code, _) in enumerate(stages) if code == t.status), -1)
    return render(request, 'desk/policy_detail.html', dict(
        t=t, policy=policy, chain=chain, latest=chain[-1], events=events, other_policies=others.distinct(),
        stages=stages, stage_index=stage_index,
        share_url=request.build_absolute_uri(reverse('policy_detail', args=[policy.pk])),
        number_form=PolicyNumberForm(initial={'policy_number': policy.policy_number}),
        changes=policy.changes.select_related('requested_by', 'picked_by', 'done_by', 'followed_up_by', 'settled_statement'),
        change_form=ChangeRequestForm(), urgencies=PolicyChange.URGENCIES,
        may_request_change=office or mine, can_request_change=t.status in CHANGEABLE and (office or mine),
        can_follow_up=t.status == PolicyTerm.FOLLOW_UP and (office or mine),
        can_renew=is_owner(request.user) or mine,
        my_broker_id=getattr(me, 'id', None),
        can_edit=office or (t.status == PolicyTerm.SUBMITTED and mine)))


@member_required
def client_detail(request, pk):
    """A client and all their policies (each at its latest year)."""
    client = get_object_or_404(Client, pk=pk)
    policies = client.policies.all()
    if not sees_all_policies(request.user):
        policies = policies.filter(id__in=_my_policy_ids(request.user))
        if not policies.exists():
            return _no_access(request, 'client')
    rows = (PolicyTerm.objects.filter(id__in=_latest_ids(policies))
            .select_related('policy__client', 'policy__insurer', 'broker', 'account_rep__broker').order_by('-term_start'))
    return render(request, 'desk/client_detail.html', dict(client=client, rows=rows))


@require_POST
@member_required
def term_action(request, pk, action):
    t = _term_or_404(request, pk)
    office = is_office(request.user)
    now = timezone.now()
    back = request.POST.get('next') or _policy_url(t)
    old_status, old_number = t.get_status_display(), t.policy.policy_number
    mine = writes_policy(request.user, t)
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
        t.status, t.uploaded_by, t.uploaded_at = PolicyTerm.FOLLOW_UP, request.user, now
        label = 'Marked uploaded'
        detail = (detail + ' · ' if detail else '') + 'now pending follow-up by the broker'
    elif action == 'followup' and t.status == PolicyTerm.FOLLOW_UP and (office or mine):
        t.status, t.followed_up_by, t.followed_up_at = PolicyTerm.PENDING_PAYMENT, request.user, now
        label = 'Follow-up complete'
        detail = 'Documents checked in SIG and sent to the client' + (
            ' · %s after upload' % _span(now - t.uploaded_at) if t.uploaded_at else '')
    elif action == 'number' and office and t.status in PolicyTerm.OPEN:
        if not set_number():                         # fix a typo in the policy number; the status stays as it is
            messages.error(request, 'Enter the policy number.')
            return redirect(back)
        label = 'Corrected policy #'
    elif action == 'lost' and t.status in PolicyTerm.OPEN and (office or (mine and t.status == PolicyTerm.EXPECTED)):
        t.status, label = PolicyTerm.LOST, 'Marked lost'
    elif action == 'submit' and t.status == PolicyTerm.EXPECTED and (is_owner(request.user) or mine):
        t.status, t.submitted_by, t.submitted_at = PolicyTerm.SUBMITTED, request.user, now
        label, detail = 'Sent renewal for upload', 'Renewal starting %s' % t.term_start.strftime('%b %-d, %Y')
    elif action == 'notrenewing' and t.status in PolicyTerm.UPLOADED_STAGES and (is_owner(request.user) or mine):
        if t.policy.terms.filter(term_start__gt=t.term_start).exists():
            messages.error(request, 'This policy already has a later year.')
            return redirect(back)
        nt = PolicyTerm.objects.create(policy=t.policy, broker=t.broker, account_rep=t.account_rep, kind=PolicyTerm.RWL, status=PolicyTerm.LOST,
                                       term_start=t.term_end, term_end=None, premium=t.premium, renewal_of=t,
                                       submitted_by=request.user, source=PolicyTerm.APP)
        audit(request.user, 'Marked not renewing', nt, detail='The %s year ends %s and the client is not renewing' % (
            t.years, t.term_end.strftime('%b %-d, %Y')), changes=[('Status', '', nt.get_status_display())])
        messages.success(request, '%s (%s): not renewing.' % (t.policy.title, t.policy.client.name))
        return redirect(back)
    elif action == 'cancelled' and office and t.status in PolicyTerm.OPEN:
        t.status, label = PolicyTerm.CANCELLED, 'Marked cancelled'
    elif action == 'reopen' and is_owner(request.user) and t.status in (PolicyTerm.LOST, PolicyTerm.CANCELLED):
        t.status = (PolicyTerm.PENDING_PAYMENT if t.followed_up_at else
                    PolicyTerm.FOLLOW_UP if t.policy.policy_number else PolicyTerm.SUBMITTED)
        t.picked_by, t.picked_at = None, None
        label = 'Reopened'
    elif action == 'withdraw' and t.status == PolicyTerm.SUBMITTED and (office or mine):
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
    messages.success(request, '%s (%s): %s' % (t.policy.title, t.policy.client.name, t.get_status_display()))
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
    if t.status not in CHANGEABLE or not (is_office(request.user) or writes_policy(request.user, t)):
        raise PermissionDenied
    f = ChangeRequestForm(request.POST)
    if not f.is_valid():
        messages.error(request, 'Describe the change you need and pick how urgent it is.')
        return redirect(_policy_url(t))
    c = PolicyChange.objects.create(policy=t.policy, term=t, broker=t.broker or t.policy.broker,
                                    request=f.cleaned_data['request'].strip(), urgency=f.cleaned_data['urgency'],
                                    requested_by=request.user)
    audit(request.user, 'Requested a change (PCH)', c, detail=c.request,
          changes=[('Urgency', '', c.get_urgency_display()), ('Status', '', c.get_status_display())])
    messages.success(request, 'Change request sent (%s).' % c.urgency_word.lower())
    return redirect(_policy_url(t))


def _change_mine(request, c):
    if c.broker_id is not None and c.broker_id == getattr(broker_of(request.user), 'id', None):
        return True
    me = _who(request.user)
    return c.requested_by_id == me.id or (c.term_id is not None and c.term.account_rep_id == me.id)


@require_POST
@member_required
def change_action(request, pk, action):
    c = get_object_or_404(PolicyChange.objects.select_related('policy__client'), pk=pk)
    office = is_office(request.user)
    mine = _change_mine(request, c)
    if not (office or mine):
        raise Http404
    now = timezone.now()
    back = request.POST.get('next') or reverse('policy_detail', args=[c.policy_id])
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
    elif action == 'done' and office and c.status in PolicyChange.WITH_OFFICE:
        if not c.picked_by_id:
            c.picked_by, c.picked_at = request.user, now
        c.status, c.done_by, c.done_at = PolicyChange.FOLLOW_UP, request.user, now
        c.outcome = request.POST.get('outcome', '').strip()[:2000]
        label = 'Finished PCH'
        detail = ('Note: %s · ' % c.outcome if c.outcome else '') + 'took %s from request · now pending follow-up by the broker' % (
            _span(now - c.requested_at))
    elif action == 'followup' and c.status == PolicyChange.FOLLOW_UP and (office or mine):
        c.followed_up_by, c.followed_up_at = request.user, now
        if request.POST.get('no_premium_change'):
            c.status, c.settled_at, c.no_premium_change = PolicyChange.SETTLED, now, True
            label, detail = 'PCH follow-up complete', 'Documents sent to the client · no premium change, so nothing for head office to pay: settled'
        else:
            c.status = PolicyChange.PENDING_PAYMENT
            label, detail = 'PCH follow-up complete', 'Documents checked in SIG and sent to the client'
    elif action == 'settle' and office and c.status == PolicyChange.PENDING_PAYMENT:
        c.status, c.settled_at = PolicyChange.SETTLED, now
        label, detail = 'Settled PCH by hand', request.POST.get('why', '').strip()[:500]
    elif action == 'urgency' and c.status in PolicyChange.WITH_OFFICE and (office or mine):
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
    if not (office or (t.status == PolicyTerm.SUBMITTED and writes_policy(request.user, t))):
        raise PermissionDenied
    form = TermEditForm(request.POST or None, instance=t)
    if not office:
        del form.fields['account_rep']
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
                changes.append(('Account exec for this year', old_term_broker, str(t.broker or '')))
        if changes:
            audit(request.user, 'Edited policy', t, changes=changes)
        messages.success(request, 'Saved.')
        return redirect(_policy_url(t))
    return render(request, 'desk/term_edit.html', dict(t=t, form=form, pform=pform))


# ------------------------------------------------------------------ office queues

def _queue_rows(terms, changes, key_t, key_c):
    """Red PCH requests first, then yellow, then everything else; oldest first within each."""
    out = [dict(kind='term', o=o, since=getattr(o, key_t), rank=2) for o in terms] + \
          [dict(kind='change', o=o, since=getattr(o, key_c), rank=o.urgency_rank) for o in changes]
    return sorted(out, key=lambda r: (r['rank'], r['since'] or timezone.now()))


def _newest_first(rows):
    return sorted(rows, key=lambda r: r['since'] or timezone.now(), reverse=True)


@office_required
def upload_queue(request):
    """New policies to upload: Waiting -> Processing -> Uploaded."""
    sel = ('policy__client', 'policy__insurer', 'broker', 'picked_by', 'account_rep')
    week = timezone.now() - dt.timedelta(days=7)
    mine = request.GET.get('mine') == '1'
    none_c = PolicyChange.objects.none()
    pt = PolicyTerm.objects.filter(status=PolicyTerm.PROCESSING).select_related(*sel)
    if mine:
        pt = pt.filter(picked_by=request.user)
    uploads = dict(
        waiting=_queue_rows(PolicyTerm.objects.filter(status=PolicyTerm.SUBMITTED).select_related(*sel), none_c, 'submitted_at', 'requested_at'),
        processing=_queue_rows(pt, none_c, 'picked_at', 'picked_at'),
        done=_newest_first(_queue_rows(PolicyTerm.objects.filter(status__in=PolicyTerm.UPLOADED_STAGES, uploaded_at__gte=week)
                                       .select_related(*sel), none_c, 'uploaded_at', 'done_at')))
    return render(request, 'desk/queue.html', dict(uploads=uploads, mine=mine))


@office_required
def pch_queue(request):
    """Policy changes (PCH): Waiting -> Processing -> Done. Red first, then yellow, then the rest."""
    csel = ('policy__client', 'policy__insurer', 'broker', 'picked_by', 'requested_by', 'term__broker', 'term__account_rep')
    week = timezone.now() - dt.timedelta(days=7)
    mine = request.GET.get('mine') == '1'
    none_t = PolicyTerm.objects.none()
    pc = PolicyChange.objects.filter(status=PolicyChange.PROCESSING).select_related(*csel)
    if mine:
        pc = pc.filter(picked_by=request.user)
    changes = dict(
        waiting=_queue_rows(none_t, PolicyChange.objects.filter(status=PolicyChange.SUBMITTED).select_related(*csel), 'submitted_at', 'requested_at'),
        processing=_queue_rows(none_t, pc, 'picked_at', 'picked_at'),
        done=_newest_first(_queue_rows(none_t, PolicyChange.objects.filter(status__in=PolicyChange.OFFICE_DONE, done_at__gte=week)
                                       .select_related(*csel), 'uploaded_at', 'done_at')))
    red = sum(1 for r in changes['waiting'] + changes['processing'] if r['o'].urgency == PolicyChange.RED)
    return render(request, 'desk/pch_queue.html', dict(changes=changes, mine=mine, red=red))


@require(does_renewals)
def renewals(request):
    """Brokers renew their own clients' policies; owners see everyone's."""
    today = timezone.localdate().replace(day=1)
    m = _month(request.GET.get('month'), services.add_months(today, 1))
    who = None if is_owner(request.user) else broker_of(request.user)
    if request.method == 'POST':
        made = services.create_expected_renewals(m, request.user, broker=who, rep=_who(request.user) if who is not None else None)
        messages.success(request, '%d renewals added as expected for %s.' % (len(made), m.strftime('%B %Y')))
        return redirect(reverse('renewals') + '?month=' + m.strftime('%Y-%m'))
    expected = (PolicyTerm.objects.filter(status=PolicyTerm.EXPECTED, intake_month=m)
                .select_related('policy__client', 'policy__insurer', 'broker', 'account_rep__broker').order_by('term_start'))
    due = services.renewals_due(m, broker=who, user=_who(request.user) if who is not None else None)
    if who is not None:
        expected = expected.filter(my_terms_q(request.user))
    return render(request, 'desk/renewals.html', dict(
        month=m, expected=expected, due=due, prev=services.add_months(m, -1), next=services.add_months(m, 1),
        everyone=who is None))


# ------------------------------------------------------------------ payroll (worked out by the separate payroll tool)

@accounting_required
def payroll(request):
    """Accounting: download the policies file for the payroll tool, upload what it made, see past months."""
    form = PayrollUploadForm()
    return render(request, 'desk/payroll.html', dict(form=form, months=Statement.objects.all()[:24],
                                                     open_count=PolicyTerm.objects.filter(status__in=PolicyTerm.OPEN).count()))


@accounting_required
def payroll_export(request):
    import json
    data = payroll_io.export_policies()
    audit(request.user, 'Downloaded policies for payroll', request.user,
          detail='%d policy terms, %d brokers' % (len(data['terms']), len(data['brokers'])))
    name = 'policies %s.json' % timezone.localtime().strftime('%Y-%m-%d %H%M')
    resp = HttpResponse(json.dumps(data), content_type='application/json')
    resp['Content-Disposition'] = 'attachment; filename="%s"' % name
    return resp


@require_POST
@accounting_required
def payroll_upload(request):
    form = PayrollUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, 'Choose the payroll upload ZIP first.')
        return redirect('payroll')
    f = form.cleaned_data['file']
    if f.size > 200 * 1024 * 1024:
        messages.error(request, 'That file is too big to be a payroll upload.')
        return redirect('payroll')
    try:
        res, pdfs = payroll_io.read_payroll_zip(f.read())
        stmt, summary = payroll_io.import_payroll(res, pdfs, request.user, source_name=f.name)
    except payroll_io.PayrollFileError as e:
        messages.error(request, 'Nothing was changed. %s' % e)
        return redirect('payroll')
    messages.success(request, '%s %s: %d policies settled%s, %d renewals added, %d PCH requests settled, %d broker statements ready.' % (
        summary['month'], 'uploaded again' if summary['again'] else 'uploaded', summary['paid'],
        ' (%d were already settled)' % summary['already'] if summary['already'] else '', summary['added'],
        summary.get('changes', 0), summary['statements']))
    return redirect('payroll_month', stmt.pk)


@accounting_required
def payroll_month(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    return render(request, 'desk/payroll_month.html', dict(
        s=s, statements=s.broker_statements.select_related('broker').order_by('broker__name'),
        paid=PolicyTerm.objects.filter(paid_statement=s).count(),
        added=PolicyTerm.objects.filter(paid_statement=s, source=PolicyTerm.STATEMENT).count(),
        events=AuditEvent.objects.filter(object_type='Statement', object_id=str(s.pk)).select_related('user')[:20]))


@require_POST
@accounting_required
def payroll_email(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    sent, skipped = services.email_statements(s, request.user)
    messages.success(request, 'Emailed %d statements.%s' % (sent, ' No email address for: %s.' % ', '.join(skipped) if skipped else ''))
    return redirect('payroll_month', s.pk)


@accounting_required
def statements_zip(request, pk):
    s = get_object_or_404(Statement, pk=pk)
    name, data = services.statements_zip(s)
    resp = HttpResponse(data, content_type='application/zip')
    resp['Content-Disposition'] = 'attachment; filename="%s"' % name
    return resp


@owner_required
def payroll_totals(request):
    """Owners: each month's figures only, no per-broker detail."""
    return render(request, 'desk/payroll_totals.html', dict(months=Statement.objects.all()[:36]))


def _can_see_statement(user, bs):
    if is_accounting(user):
        return True
    return sees_statements(user) and bs.broker == broker_of(user) and bs.statement.is_approved


@member_required
def broker_statement_pdf(request, pk):
    bs = get_object_or_404(BrokerStatement.objects.select_related('broker', 'statement'), pk=pk)
    if not _can_see_statement(request.user, bs) or not bs.pdf:
        raise Http404
    return FileResponse(bs.pdf.open('rb'), content_type='application/pdf', as_attachment=False,
                        filename='%s - %s.pdf' % (services.safe_name(bs.broker.name), bs.statement.label))


@member_required
def my_statements(request):
    me = broker_of(request.user)
    if not me or not sees_statements(request.user):
        raise Http404
    rows = BrokerStatement.objects.filter(broker=me, statement__status=Statement.APPROVED).select_related('statement').order_by('-statement__month')
    return render(request, 'desk/my_statements.html', dict(rows=rows, me=me))


# ------------------------------------------------------------------ brokers, people, audit

@owner_required
def broker_list(request):
    rows = (Broker.objects.annotate(open=Count('terms', filter=Q(terms__status__in=PolicyTerm.OPEN)))
            .select_related('user', 'parent').order_by('-active', 'name'))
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


def _apply_roles(u, roles):
    groups = {code: Group.objects.get_or_create(name=name)[0]
              for code, name in (('owner', OWNERS), ('staff', STAFF), ('accounting', ACCOUNTING))}
    u.groups.remove(*groups.values())
    u.groups.add(*[groups[r] for r in roles])


def _can_manage(request, u):
    """Owners manage everyone but administrators; administrators manage everyone. Nobody manages themselves here."""
    return u != request.user and (request.user.is_superuser or not u.is_superuser)


def _would_leave_no_owner(u):
    """True if `u` is the only active owner (administrators count as owners)."""
    from .roles import is_owner
    return is_owner(u) and u.is_active and _owner_count() <= 1


@owner_required
def people(request):
    form = InviteForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        c = form.cleaned_data
        email = c['email']
        u, made = User.objects.get_or_create(username=email, defaults=dict(email=email))
        if made:
            u.set_unusable_password()
            u.save()
        _set_name(u, c['full_name'])
        _apply_roles(u, c['roles'])
        if c['broker']:
            _link_broker(u, c['broker'], email=email)
        link = send_invite(u, request.build_absolute_uri('/'))
        from .roles import role_names
        audit(request.user, 'Invited user', u, detail='%s · %s%s' % (email, ', '.join(role_names(u)),
                                                                  ' · broker %s' % c['broker'] if c['broker'] else ''))
        messages.success(request, 'Invited %s. If the email doesn\'t arrive, send them this link: %s' % (email, link))
        return redirect('people')
    from .roles import role_names
    users = list(User.objects.prefetch_related('groups').select_related('broker').order_by('first_name', 'last_name', 'username'))
    auth_names = {}
    for a in AuthorizedUser.objects.select_related('user'):
        auth_names.setdefault(a.profile_id, []).append(display_name(a.user))
    for u in users:
        u.role_list = role_names(u)
        u.manageable = _can_manage(request, u)
        u.auth_names = sorted(auth_names.get(u.pk, []))
    return render(request, 'desk/people.html', dict(form=form, users=[u for u in users if u.is_active],
                                                    archived=[u for u in users if not u.is_active]))


@owner_required
def person_role(request, pk):
    """Edit a person: name, email, every role they hold and the broker they are."""
    from .roles import role_names, user_roles
    u = get_object_or_404(User.objects.select_related('broker').prefetch_related('groups'), pk=pk)
    is_self = u == request.user
    if not is_self and not _can_manage(request, u):
        raise PermissionDenied
    form = PersonForm(request.POST or None, person=u, initial={
        'full_name': u.get_full_name(), 'email': u.email or u.username, 'roles': user_roles(u),
        'broker': getattr(u, 'broker', None)})
    if is_self or u.is_superuser:                   # your own roles, and an administrator's, aren't changed here
        form.fields['roles'].disabled = True
        form.fields['broker'].disabled = True
    if request.method == 'POST' and form.is_valid():
        c = form.cleaned_data
        from .roles import is_owner
        if is_owner(u) and 'owner' not in c['roles'] and not u.is_superuser and _owner_count() <= 1:
            messages.error(request, 'This is the only owner. Make someone else an owner first.')
            return redirect('person_role', u.pk)
        before = dict(name=u.get_full_name(), email=u.email or u.username, roles=', '.join(role_names(u)),
                      broker=str(getattr(u, 'broker', None) or ''))
        _set_name(u, c['full_name'])
        if c['email'] != (u.email or u.username):
            u.email = u.username = c['email']
            u.save(update_fields=['email', 'username'])
        if not form.fields['roles'].disabled:
            _apply_roles(u, c['roles'])
            _link_broker(u, c['broker'])
        u = User.objects.select_related('broker').prefetch_related('groups').get(pk=u.pk)
        after = dict(name=u.get_full_name(), email=u.email or u.username, roles=', '.join(role_names(u)),
                     broker=str(getattr(u, 'broker', None) or ''))
        changes = [(label, before[k], after[k]) for k, label in
                   (('name', 'Name'), ('email', 'Email'), ('roles', 'Roles'), ('broker', 'Broker')) if before[k] != after[k]]
        if changes:
            audit(request.user, 'Changed person', u, changes=changes)
        messages.success(request, 'Saved.')
        return redirect('people')
    events = AuditEvent.objects.filter(object_type='User', object_id=str(u.pk)).select_related('user')[:50]
    auths = list(AuthorizedUser.objects.filter(profile=u).select_related('user').order_by('user__first_name', 'user__username'))
    taken = {a.user_id for a in auths} | {u.pk}
    candidates = [x for x in User.objects.filter(is_active=True).order_by('first_name', 'last_name', 'username') if x.pk not in taken]
    works_as = list(AuthorizedUser.objects.filter(user=u).select_related('profile').order_by('profile__first_name', 'profile__username'))
    return render(request, 'desk/person_role.html', dict(person=u, form=form, roles=role_names(u), is_self=is_self,
                                                         manageable=_can_manage(request, u), events=events,
                                                         auths=auths, candidates=candidates, works_as=works_as))


def _set_name(u, full_name):
    full_name = (full_name or '').strip()
    first, _, last = full_name.partition(' ')
    if (u.first_name, u.last_name) != (first, last.strip()):
        u.first_name, u.last_name = first, last.strip()
        u.save(update_fields=['first_name', 'last_name'])


def _link_broker(u, broker, email=None):
    Broker.objects.filter(user=u).exclude(pk=getattr(broker, 'pk', None)).update(user=None)
    if broker is not None and (broker.user_id != u.pk or email):
        Broker.objects.filter(pk=broker.pk).update(user=u, email=email or u.email or broker.email)


def _owner_count():
    return User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(groups__name=OWNERS)).distinct().count()


@require_POST
@owner_required
def person_disable(request, pk):
    """Archive a person (they can't sign in and move to Archived) or restore them."""
    u = get_object_or_404(User, pk=pk)
    if not _can_manage(request, u):
        raise PermissionDenied
    if u.is_active and _would_leave_no_owner(u):
        messages.error(request, 'This is the only owner. Make someone else an owner first.')
        return redirect('people')
    u.is_active = not u.is_active
    u.save(update_fields=['is_active'])
    audit(request.user, 'Restored person' if u.is_active else 'Archived person', u,
          changes=[('Archived', 'Yes' if u.is_active else 'No', 'No' if u.is_active else 'Yes')])
    messages.success(request, '%s %s.' % (display_name(u), 'restored' if u.is_active else 'archived'))
    return redirect('people')


@require_POST
@owner_required
def person_delete(request, pk):
    """Delete a login for good. Their history stays, without a name on it."""
    u = get_object_or_404(User, pk=pk)
    if not _can_manage(request, u):
        raise PermissionDenied
    if _would_leave_no_owner(u):
        messages.error(request, 'This is the only owner. Make someone else an owner first.')
        return redirect('people')
    name = '%s (%s)' % (display_name(u), u.username)
    audit(request.user, 'Deleted person', u, detail=name)
    Broker.objects.filter(user=u).update(user=None)
    u.delete()
    messages.success(request, 'Deleted %s.' % name)
    return redirect('people')


@require_POST
@login_required
def switch_profile(request):
    """Work as another person's profile (if they added this login as an authorized user), or switch back."""
    from .middleware import SESSION_KEY
    pid = request.POST.get('profile') or ''
    current = request.session.get(SESSION_KEY)
    if not pid:
        if current:
            request.session.pop(SESSION_KEY, None)
            prev = User.objects.filter(pk=current).first()
            if prev is not None:
                audit(request.user, 'Stopped working as', prev, detail=display_name(prev))
        return redirect('home')
    a = (AuthorizedUser.objects.filter(profile_id=pid, user=request.user, profile__is_active=True,
                                       profile__broker__isnull=False).select_related('profile').first())
    if a is None:
        raise PermissionDenied
    request.session[SESSION_KEY] = a.profile_id
    audit(request.user, 'Started working as', a.profile, detail=display_name(a.profile))
    return redirect('home')


@require_POST
@owner_required
def person_auth_add(request, pk):
    """Let someone work as this person (their broker view, without statements or pay)."""
    profile = get_object_or_404(User.objects.select_related('broker'), pk=pk)
    other = User.objects.filter(pk=request.POST.get('user') or 0, is_active=True).first()
    if getattr(profile, 'broker', None) is None:
        messages.error(request, '%s has no broker.' % display_name(profile))
    elif other is None or other == profile:
        messages.error(request, 'Pick someone else.')
    else:
        a, made = AuthorizedUser.objects.get_or_create(profile=profile, user=other, defaults={'added_by': request.user})
        if made:
            audit(request.user, 'Added authorized user', profile, changes=[('Authorized user', '', display_name(other))])
    return redirect('person_role', profile.pk)


@require_POST
@owner_required
def person_auth_remove(request, pk, auth_id):
    a = get_object_or_404(AuthorizedUser.objects.select_related('user'), pk=auth_id, profile_id=pk)
    audit(request.user, 'Removed authorized user', a.profile, changes=[('Authorized user', display_name(a.user), '')])
    a.delete()
    return redirect('person_role', pk)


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
