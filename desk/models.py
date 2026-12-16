"""Data model for the Orangeville policy desk.

One place for every policy from the moment a broker asks for it to be uploaded until head office pays it:
Broker -> Policy -> PolicyTerm (one per year/term) <- StatementLine (head office's statement) -> BrokerStatement."""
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


class PolicyTerm(models.Model):
    """One policy year. The thing that gets uploaded, renewed and paid."""
    NBS, RWL, REW = 'NBS', 'RWL', 'REW'
    KINDS = [(NBS, 'New business'), (RWL, 'Renewal'), (REW, 'Rewrite')]   # imported history can hold other codes

    # Waiting to upload -> (office picks it up) Processing upload -> (policy # entered) Uploaded -> Paid
    EXPECTED, SUBMITTED, PROCESSING, UPLOADED, PAID, LOST, CANCELLED = (
        'expected', 'submitted', 'processing', 'uploaded', 'paid', 'lost', 'cancelled')
    STATUSES = [(EXPECTED, 'Renewal expected'), (SUBMITTED, 'Waiting to upload'), (PROCESSING, 'Processing upload'),
                (UPLOADED, 'Uploaded'), (PAID, 'Paid'), (LOST, 'Lost'), (CANCELLED, 'Cancelled')]
    OPEN = (EXPECTED, SUBMITTED, PROCESSING, UPLOADED)       # pending payment
    IN_QUEUE = (SUBMITTED, PROCESSING)                       # the office still has work to do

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

    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+')
    submitted_at = models.DateTimeField(default=timezone.now)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+')
    uploaded_at = models.DateTimeField(null=True, blank=True)
    picked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+', help_text='The office person processing the upload')
    picked_at = models.DateTimeField(null=True, blank=True)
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
    IMPORTED, APPROVED = 'imported', 'approved'
    month = models.DateField(unique=True, help_text='First day of the statement month')
    pdf = models.FileField(upload_to='statements/')
    paid_on = models.DateField(null=True, blank=True, help_text='The date brokers are paid')
    commissions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    overrides = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    eo_premium = models.DecimalField('E&O premium', max_digits=12, decimal_places=2, default=0)
    voip = models.DecimalField('VOIP expense', max_digits=12, decimal_places=2, default=0)
    other_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    transfer_total = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                         help_text="Total transfer on the Commission Summary")
    status = models.CharField(max_length=10, default=IMPORTED)
    imported_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    imported_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    parsed = models.JSONField(default=list, help_text='Every parsed row, House Account and Memo sections')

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


class StatementLine(models.Model):
    # The codes are internal (they match the payroll skills); everything the person sees uses the names.
    PAID, REVERSED, ADDED, PCH, HELD, ASSIGNED = 'A', 'A0', 'B', 'C', 'D', 'M'
    BUCKETS = [('A', 'Paid'), ('A0', 'Reversed'), ('B', 'Added'), ('C', 'PCH'), ('D', 'Held'), ('M', 'Assigned')]
    BUCKET_HELP = {
        'A': 'Head office paid a policy we had uploaded. It is ticked Paid, like the Paid box on the AR sheet.',
        'A0': 'Charged and then reversed on the same statement. Nets to zero, nothing to pay.',
        'B': "Head office paid a renewal or new policy that wasn't entered yet. The app adds it as Paid, "
             "like a new row on the AR sheet, and the policy's usual broker is paid.",
        'C': 'A policy change, cancellation or other adjustment (head office codes such as PCH or CAN). '
             "These go to the PCH tab on the AR sheet. It is charged to the policy's broker.",
        'D': 'No broker found for this policy. Nobody is paid until you give it to someone.',
        'M': 'A held line you gave to a broker by hand.'}
    statement = models.ForeignKey(Statement, on_delete=models.CASCADE, related_name='lines')
    sid = models.PositiveIntegerField(help_text='Order on the statement')
    insured = models.CharField(max_length=200)
    policy_number = models.CharField(max_length=40)
    bill = models.CharField(max_length=4)
    invoice = models.CharField(max_length=12)
    eff = models.DateField()
    lob = models.CharField(max_length=10)
    txn = models.CharField(max_length=4)
    broker_pct = models.DecimalField(max_digits=6, decimal_places=2)
    premium = models.DecimalField(max_digits=12, decimal_places=2)
    commission = models.DecimalField(max_digits=12, decimal_places=2, help_text="Branch's 75% share")
    ho_producer = models.CharField(max_length=120, blank=True)

    bucket = models.CharField(max_length=2, choices=BUCKETS, blank=True)
    match_how = models.CharField(max_length=80, blank=True)
    term = models.ForeignKey(PolicyTerm, null=True, blank=True, on_delete=models.SET_NULL, related_name='lines')
    broker = models.ForeignKey(Broker, null=True, blank=True, on_delete=models.SET_NULL, related_name='lines')
    sheet_broker = models.ForeignKey(Broker, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                     help_text='Owner in our records before the inactive-broker rule')
    split = models.DecimalField(max_digits=6, decimal_places=4, null=True, blank=True)
    split_source = models.CharField(max_length=80, blank=True)
    producer_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    house_keep = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    flags = models.TextField(blank=True)
    override_broker = models.ForeignKey(Broker, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
                                        help_text='Set by hand on the exceptions page; survives re-matching')
    override_note = models.CharField(max_length=200, blank=True)
    created_term = models.ForeignKey(PolicyTerm, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['sid']
        unique_together = [('statement', 'sid')]

    def __str__(self):
        return '%s %s %s' % (self.insured, self.txn, self.policy_number)

    @property
    def total_commission(self):
        return (self.commission / Decimal('0.75')).quantize(Decimal('0.01'))

    @property
    def held(self):
        return self.bucket == 'D'

    @property
    def bucket_help(self):
        return self.BUCKET_HELP.get(self.bucket, '')

    @property
    def flag_list(self):
        return [f for f in self.flags.split('\n') if f]


class Adjustment(models.Model):
    AR_CHARGEBACK, PAYMENT, OTHER = 'ar', 'payment', 'other'
    KINDS = [(AR_CHARGEBACK, 'AR charge-back'), (PAYMENT, 'Payment already made'), (OTHER, 'Other')]
    statement = models.ForeignKey(Statement, on_delete=models.CASCADE, related_name='adjustments')
    broker = models.ForeignKey(Broker, on_delete=models.PROTECT, related_name='adjustments')
    kind = models.CharField(max_length=10, choices=KINDS, default=AR_CHARGEBACK)
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text='Negative reduces pay')
    description = models.CharField(max_length=200, help_text='e.g. the client and policy for an AR charge-back')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return '%s %s %s' % (self.broker, self.get_kind_display(), self.amount)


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
              'withdrew change': 'Withdrew PCH', 'rate': 'Set commission rate', 'edited broker': 'Edited broker',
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
            t = self.policy.latest_term()
            return ('term_detail', t.pk) if t else (None, None)
        if self.object_type == 'Statement' and Statement.objects.filter(pk=self.object_id).exists():
            return ('statement_detail', self.object_id)
        if self.object_type == 'Broker' and Broker.objects.filter(pk=self.object_id).exists():
            return ('broker_edit', self.object_id)
        return (None, None)


def subject_of(obj):
    """A short human name for a record, for the history."""
    name = obj.__class__.__name__
    if name == 'PolicyTerm':
        p = obj.policy
        return '%s · %s %s · %s term' % (p.client.name, p.line, p.policy_number or '(no policy # yet)',
                                         obj.term_start.strftime('%b %Y') if obj.term_start else '')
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
    """A PCH: a broker (or staff) asks the office to change a policy. It sits in the upload queue until staff
    pick it up and mark it done."""
    SUBMITTED, PROCESSING, DONE = 'submitted', 'processing', 'done'
    STATUSES = [(SUBMITTED, 'Waiting'), (PROCESSING, 'Processing'), (DONE, 'Done')]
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
