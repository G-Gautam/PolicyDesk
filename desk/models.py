"""Data model for the Orangeville policy desk.

One place for every policy from the moment a broker asks for it to be uploaded until head office pays it:
Broker -> Policy -> PolicyTerm (one per year/term) -> Statement (a payroll month uploaded by accounting) -> BrokerStatement."""
import datetime as dt
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


def month_start(d):
    return d.replace(day=1)


class Broker(models.Model):
    OWNER, BROKER, HOUSE = 'owner', 'broker', 'house'
    ROLES = [(OWNER, 'Owner'), (BROKER, 'Broker'), (HOUSE, 'House account')]

    name = models.CharField(max_length=120, unique=True, help_text='Full name, used everywhere in the app')
    aliases = models.TextField(blank=True, help_text='Other spellings, one per line (e.g. Bhanu). Used when importing.')
    ho_producer_name = models.CharField('Head office producer name', max_length=120, blank=True,
                                        help_text="The name head office uses for this producer on its statement, if any")
    role = models.CharField(max_length=10, choices=ROLES, default=BROKER)
    email = models.EmailField(blank=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='broker')
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='children',
                               verbose_name='Parent broker')
    active = models.BooleanField(default=True, help_text='Inactive brokers are not paid; their lines go to the house')
    left_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def alias_list(self):
        return [a.strip() for a in self.aliases.splitlines() if a.strip()]

    def current_rate(self, on=None):
        on = on or timezone.localdate()
        if self.role == self.OWNER:
            return Decimal('0.75')
        if self.role == self.HOUSE:
            return Decimal('0')
        r = self.rates.filter(effective_from__lte=on).filter(
            models.Q(effective_to__isnull=True) | models.Q(effective_to__gte=on)).order_by('-effective_from').first()
        return r.rate if r else None


def display_name(user):
    """A person's name for the app: their own name if set, else their broker's name, else the start of their email."""
    if user is None:
        return ''
    full = (user.get_full_name() or '').strip()
    if full:
        return full
    b = getattr(user, 'broker', None)
    if b is not None:
        return b.name
    base = (user.email or user.username or '').split('@')[0]
    return base.replace('.', ' ').replace('_', ' ').title()


def default_rep():
    """The account rep when the writing broker has no parent broker: Deepa Gupta (or DEFAULT_ACCOUNT_REP_EMAIL)."""
    from django.contrib.auth import get_user_model
    users = get_user_model().objects.filter(is_active=True)
    email = getattr(settings, 'DEFAULT_ACCOUNT_REP_EMAIL', '')
    if email:
        u = users.filter(email__iexact=email).first()
        if u:
            return u
    return users.filter(first_name__iexact='Deepa', last_name__iexact='Gupta').order_by('id').first()


def exec_and_rep(broker):
    """Who goes on a policy written by `broker`: (account exec, account rep).
    With a parent broker: the parent is the account exec and the broker is the account rep.
    Without one: the broker is the account exec and the default rep (Deepa Gupta) is the account rep."""
    if broker is None:
        return None, None
    if broker.parent_id:
        return broker.parent, broker.user
    return broker, default_rep()


class AuthorizedUser(models.Model):
    """`user` may work as `profile`: they switch to that person's broker view (without their statements or pay)."""
    profile = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='authorized_users')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='authorized_for')
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name='+')
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['profile', 'user'], name='one_authorization_per_pair')]

    def __str__(self):
        return '%s can work as %s' % (display_name(self.user), display_name(self.profile))


class Rate(models.Model):
    BRANCH, HEAD_OFFICE = 'branch', 'head_office'
    broker = models.ForeignKey(Broker, on_delete=models.CASCADE, related_name='rates')
    rate = models.DecimalField(max_digits=5, decimal_places=4, help_text='Share of total commission, e.g. 0.52')
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=12, choices=[(BRANCH, 'Branch rate card'), (HEAD_OFFICE, 'Head office')],
                              default=BRANCH)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['broker__name', '-effective_from']

    def __str__(self):
        return '%s %s%% from %s' % (self.broker, (self.rate * 100).normalize(), self.effective_from)


class Insurer(models.Model):
    name = models.CharField(max_length=80, unique=True)
    aliases = models.TextField(blank=True, help_text='Other spellings, one per line')

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Client(models.Model):
    name = models.CharField(max_length=200)
    customer_number = models.CharField('Customer #', max_length=30, blank=True, db_index=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name + (' (#%s)' % self.customer_number if self.customer_number else '')


class Policy(models.Model):
    """The main record: one insurance policy for one client. Each year it renews it gets another PolicyTerm (shown in
    the app as the policy's years / renewal history)."""
    AUTO, HOME, COMMERCIAL, OTHER = 'Auto', 'Home', 'Commercial', 'Other'
    LINES = [(AUTO, 'Auto'), (HOME, 'Home'), (COMMERCIAL, 'Commercial'), (OTHER, 'Other')]

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name='policies')
    insurer = models.ForeignKey(Insurer, null=True, blank=True, on_delete=models.PROTECT)
    line = models.CharField(max_length=12, choices=LINES)
    policy_number = models.CharField(max_length=40, blank=True, db_index=True)
    broker = models.ForeignKey(Broker, on_delete=models.PROTECT, related_name='policies', help_text='Current owner')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name_plural = 'policies'

    def __str__(self):
        return '%s %s %s' % (self.client.name, self.line, self.policy_number or '(no policy #)')

    def latest_term(self):
        return self.terms.order_by('-term_start', '-id').first()

    @property
    def title(self):
        """How the policy is named on screen: its policy # once it has one."""
        return self.policy_number or 'New %s policy' % self.line.lower()


class PolicyTerm(models.Model):
    """One year of a policy: the thing that gets uploaded, followed up, renewed and paid. Users never see the word
    "term"; the app shows these as the policy's years."""
    NBS, RWL, REW = 'NBS', 'RWL', 'REW'
    KINDS = [(NBS, 'New business'), (RWL, 'Renewal'), (REW, 'Rewrite')]   # imported history can hold other codes

    # Waiting to upload -> (office picks it up) Processing upload -> (office enters the policy #) Pending follow-up
    # -> (broker has checked the documents in SIG and sent them to the client) Pending payment -> (on a payroll month)
    # Settled.
    # 'uploaded' and 'paid' are the values stored before follow-up existed; they are kept so the payroll tool's files
    # stay the same. They now read Pending payment and Settled.
    EXPECTED, SUBMITTED, PROCESSING, FOLLOW_UP, PENDING_PAYMENT, SETTLED, LOST, CANCELLED = (
        'expected', 'submitted', 'processing', 'followup', 'uploaded', 'paid', 'lost', 'cancelled')
    UPLOADED, PAID = PENDING_PAYMENT, SETTLED                # older names, same values
    STATUSES = [(EXPECTED, 'Renewal expected'), (SUBMITTED, 'Waiting to upload'), (PROCESSING, 'Processing upload'),
                (FOLLOW_UP, 'Pending follow-up'), (PENDING_PAYMENT, 'Pending payment'), (SETTLED, 'Settled'),
                (LOST, 'Lost'), (CANCELLED, 'Cancelled')]
    OPEN = (EXPECTED, SUBMITTED, PROCESSING, FOLLOW_UP, PENDING_PAYMENT)     # not settled yet
    IN_QUEUE = (SUBMITTED, PROCESSING)                                      # the office still has work to do
    UPLOADED_STAGES = (FOLLOW_UP, PENDING_PAYMENT, SETTLED)                  # head office has it

    APP, IMPORT, STATEMENT = 'app', 'import', 'statement'

    policy = models.ForeignKey(Policy, on_delete=models.CASCADE, related_name='terms')
    broker = models.ForeignKey(Broker, null=True, blank=True, on_delete=models.PROTECT, related_name='terms',
                               help_text='The broker credited for this term (a policy can change hands between terms)')
    kind = models.CharField(max_length=20, choices=KINDS, default=NBS)
    status = models.CharField(max_length=10, choices=STATUSES, default=SUBMITTED, db_index=True)
    term_start = models.DateField()
    term_end = models.DateField()
    premium = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                  help_text="Broker's premium; replaced by head office's when paid")
    commission_rate = models.DecimalField(max_digits=6, decimal_places=4, null=True, blank=True,
                                          help_text="Head office's rate once paid; until then the usual rate for the line")
    intake_month = models.DateField(help_text='The month this term belongs to for payroll (first day of month)')
    renewal_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='renewals')
    notes = models.TextField(blank=True)
    account_rep = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+', verbose_name='Account rep')

    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+')
    submitted_at = models.DateTimeField(default=timezone.now)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+')
    uploaded_at = models.DateTimeField(null=True, blank=True)
    picked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+', help_text='The office person processing the upload')
    picked_at = models.DateTimeField(null=True, blank=True)
    followed_up_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='+', help_text='Who marked the follow-up complete')
    followed_up_at = models.DateTimeField(null=True, blank=True)
    paid_statement = models.ForeignKey('Statement', null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='paid_terms')
    source = models.CharField(max_length=10, default=APP)
    source_ref = models.CharField(max_length=80, blank=True, help_text='e.g. the AR sheet tab and row it came from')

    class Meta:
        ordering = ['-intake_month', 'id']

    def __str__(self):
        return '%s %s %s' % (self.policy, self.kind, self.term_start)

    @property
    def is_open(self):
        return self.status in self.OPEN

    @property
    def is_uploaded(self):
        return self.status in self.UPLOADED_STAGES

    @property
    def period(self):
        """'Dec 28, 2026 to Dec 28, 2027'."""
        return '%s to %s' % (self.term_start.strftime('%b %-d, %Y'), self.term_end.strftime('%b %-d, %Y'))

    @property
    def rep_name(self):
        return display_name(self.account_rep) if self.account_rep_id else ''

    @property
    def paid_to(self):
        """Who the commission goes to: the account rep when they write under this account exec (a child broker),
        otherwise the account exec."""
        rep_broker = getattr(self.account_rep, 'broker', None) if self.account_rep_id else None
        if rep_broker is not None and self.broker_id and rep_broker.parent_id == self.broker_id:
            return rep_broker
        return self.broker

    @property
    def years(self):
        """'2026–27', a short name for this year of the policy."""
        return '%d–%s' % (self.term_start.year, str(self.term_end.year)[-2:])

    def save(self, *args, **kwargs):
        if not self.term_end and self.term_start:
            try:
                self.term_end = self.term_start.replace(year=self.term_start.year + 1)
            except ValueError:
                self.term_end = self.term_start + dt.timedelta(days=365)
        if not self.intake_month:
            self.intake_month = month_start(self.term_start)
        self.intake_month = month_start(self.intake_month)
        super().save(*args, **kwargs)


class Statement(models.Model):
    """One month of payroll, uploaded by accounting from the separate payroll tool. Policies paid that month point
    here, brokers' statements hang off it, and `totals` keeps the month's figures for the owners."""
    IMPORTED, APPROVED = 'imported', 'approved'
    month = models.DateField(unique=True, help_text='First day of the statement month')
    paid_on = models.DateField(null=True, blank=True, help_text='The date brokers are paid')
    status = models.CharField(max_length=10, default=APPROVED)
    totals = models.JSONField(default=dict, blank=True,
                              help_text='Commission, broker pay, branch keeps, held, transfer and line counts')
    source_name = models.CharField(max_length=200, blank=True, help_text='The uploaded file')
    imported_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    imported_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+', help_text='Who uploaded the latest version')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-month']

    def __str__(self):
        return self.month.strftime('%B %Y')

    @property
    def label(self):
        return self.month.strftime('%B %Y')

    @property
    def is_approved(self):
        return self.status == self.APPROVED

    def total(self, key):
        """A figure from `totals` as a Decimal (None if the upload didn't include it)."""
        v = (self.totals or {}).get(key)
        return Decimal(str(v)) if v not in (None, '') else None


class BrokerStatement(models.Model):
    statement = models.ForeignKey(Statement, on_delete=models.CASCADE, related_name='broker_statements')
    broker = models.ForeignKey(Broker, on_delete=models.PROTECT, related_name='statements')
    total = models.DecimalField(max_digits=12, decimal_places=2)
    pdf = models.FileField(upload_to='broker_statements/', blank=True)
    generated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('statement', 'broker')]
        ordering = ['broker__name']


class AuditEvent(models.Model):
    """One entry in the history: who did what, to which record, and what changed (before -> after)."""
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=80)                 # e.g. "Marked uploaded"
    object_type = models.CharField(max_length=40)
    object_id = models.CharField(max_length=40)
    subject = models.CharField(max_length=200, blank=True)   # what it was about, kept even if the record is deleted
    policy = models.ForeignKey('Policy', null=True, blank=True, on_delete=models.SET_NULL, related_name='events',
                               help_text='The policy this is about, so the policy page can show its whole history')
    changes = models.JSONField(default=list, blank=True)     # [[field, before, after], ...]
    detail = models.TextField(blank=True)                    # anything else worth knowing (request text, a note)

    class Meta:
        ordering = ['-at', '-id']

    # Entries written before the history was made specific used short codes; show them readably.
    LEGACY = {'submitted': 'Added for upload', 'withdrew': 'Withdrew upload request', 'pickup': 'Picked up for upload',
              'release': 'Put back in the queue', 'uploaded': 'Marked uploaded', 'number': 'Corrected policy #',
              'lost': 'Marked lost', 'cancelled': 'Marked cancelled', 'reopen': 'Reopened', 'edited': 'Edited policy',
              'requested change': 'Requested a change (PCH)', 'pickup change': 'Picked up PCH',
              'release change': 'Put PCH back in the queue', 'done change': 'Finished PCH',
              'withdrew change': 'Withdrew PCH', 'Added next term for upload': 'Added renewal for upload', 'rate': 'Set commission rate', 'edited broker': 'Edited broker',
              'invited': 'Invited user', 'edited figures': 'Edited statement figures'}

    @property
    def label(self):
        return self.LEGACY.get(self.action, self.action[:1].upper() + self.action[1:])

    @property
    def link(self):
        """(url name, pk) for the record's page, when it still exists."""
        if self.object_type == 'PolicyTerm' and PolicyTerm.objects.filter(pk=self.object_id).exists():
            return ('term_detail', self.object_id)
        if self.policy_id:
            return ('policy_detail', self.policy_id)
        if self.object_type == 'Statement' and Statement.objects.filter(pk=self.object_id).exists():
            return ('payroll_month', self.object_id)
        if self.object_type == 'Broker' and Broker.objects.filter(pk=self.object_id).exists():
            return ('broker_edit', self.object_id)
        return (None, None)


def subject_of(obj):
    """A short human name for a record, for the history."""
    name = obj.__class__.__name__
    if name == 'PolicyTerm':
        p = obj.policy
        return '%s · %s %s · %s' % (p.client.name, p.line, p.policy_number or '(no policy # yet)',
                                    obj.years if obj.term_start and obj.term_end else '')
    if name == 'PolicyChange':
        p = obj.policy
        return '%s · %s %s · PCH' % (p.client.name, p.line, p.policy_number or '(no policy #)')
    if name == 'Policy':
        return '%s · %s %s' % (obj.client.name, obj.line, obj.policy_number or '(no policy #)')
    if name == 'Statement':
        return '%s statement' % obj
    if name == 'User':
        return obj.get_full_name() or obj.username
    return str(obj)[:200]


def policy_of(obj):
    name = obj.__class__.__name__
    if name == 'Policy':
        return obj
    if name in ('PolicyTerm', 'PolicyChange'):
        return obj.policy
    return None


def audit_event(user, action, obj, detail='', changes=None, policy=None):
    """An unsaved history entry. `changes` is a list of (field, before, after); rows that didn't change are dropped."""
    rows = [[str(f), '' if a is None else str(a), '' if b is None else str(b)] for f, a, b in (changes or [])
            if str(a if a is not None else '') != str(b if b is not None else '')]
    acting = getattr(user, '_acting_for', None)        # an authorized user working as someone else
    if acting is not None:
        detail = (detail + ' · ' if detail else '') + 'working as %s' % display_name(acting)
    return AuditEvent(
        user=user if user and getattr(user, 'is_authenticated', False) else None, action=action[:80],
        object_type=obj.__class__.__name__, object_id=str(obj.pk), subject=subject_of(obj)[:200],
        policy=policy if policy is not None else policy_of(obj), changes=rows, detail=detail)


def audit(user, action, obj, detail='', changes=None, policy=None):
    """Record what happened, with who did it, what it was about and what changed."""
    e = audit_event(user, action, obj, detail, changes, policy)
    e.save()
    return e


class StoredFile(models.Model):
    """File bytes for DatabaseStorage (see storage.py)."""
    name = models.CharField(max_length=255, unique=True)
    content = models.BinaryField()
    size = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)



class PolicyChange(models.Model):
    """A PCH: a broker (or staff) asks the office to change a policy. Waiting -> Processing (the office has it) ->
    Pending follow-up (the office has done it; the broker checks the documents in SIG and sends them to the client) ->
    Pending payment -> Settled (head office paid the change on a payroll month, or it had no premium change)."""
    SUBMITTED, PROCESSING, FOLLOW_UP, PENDING_PAYMENT, SETTLED = 'submitted', 'processing', 'followup', 'payment', 'settled'
    STATUSES = [(SUBMITTED, 'Waiting'), (PROCESSING, 'Processing'), (FOLLOW_UP, 'Pending follow-up'),
                (PENDING_PAYMENT, 'Pending payment'), (SETTLED, 'Settled')]
    WITH_OFFICE = (SUBMITTED, PROCESSING)
    OFFICE_DONE = (FOLLOW_UP, PENDING_PAYMENT, SETTLED)
    OPEN = (SUBMITTED, PROCESSING, FOLLOW_UP, PENDING_PAYMENT)
    GREEN, YELLOW, RED = 'green', 'yellow', 'red'
    URGENCIES = [(GREEN, 'Green · routine'), (YELLOW, 'Yellow · soon'), (RED, 'Red · urgent')]
    URGENCY_RANK = {RED: 0, YELLOW: 1, GREEN: 2}      # the queue lists red first, then yellow, then the rest

    policy = models.ForeignKey(Policy, on_delete=models.CASCADE, related_name='changes')
    term = models.ForeignKey(PolicyTerm, null=True, blank=True, on_delete=models.SET_NULL, related_name='changes',
                             help_text='The term the broker was looking at')
    broker = models.ForeignKey(Broker, null=True, blank=True, on_delete=models.PROTECT, related_name='changes')
    request = models.TextField(help_text='What needs to change')
    urgency = models.CharField(max_length=6, choices=URGENCIES, default=GREEN, db_index=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=SUBMITTED, db_index=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+')
    requested_at = models.DateTimeField(default=timezone.now)
    picked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+')
    picked_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='+')
    done_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(blank=True, help_text='Optional note from the office when it is done')
    followed_up_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name='+')
    followed_up_at = models.DateTimeField(null=True, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)
    settled_statement = models.ForeignKey('Statement', null=True, blank=True, on_delete=models.SET_NULL,
                                          related_name='settled_changes', help_text='The payroll month that paid it')
    no_premium_change = models.BooleanField(default=False, help_text='Settled at follow-up: nothing for head office to pay')

    class Meta:
        ordering = ['-requested_at']

    def __str__(self):
        return 'PCH %s: %s' % (self.policy, self.request[:40])

    @property
    def urgency_rank(self):
        return self.URGENCY_RANK.get(self.urgency, 2)

    @property
    def urgency_word(self):
        return self.get_urgency_display().split(' · ')[-1].capitalize()
