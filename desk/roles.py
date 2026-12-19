"""Who can do what.

Owners      : everything about the business (brokers, rates, people, activity), plus each month's payroll totals.
Office staff: work the upload queue (new policies and policy changes). They open policies from the queue but don't
              browse the policy list, add policies or do renewals.
Brokers do renewals for their own clients.
Accounting  : runs payroll with the separate payroll tool: downloads the policies file, uploads the results; can look
              at (not change) any policy.
Brokers     : add policies for themselves; see only their own policies, pending items and statements.

Owners, office staff and accounting are Django groups. A broker is a user linked to a Broker record.

Authorized users: a login added to someone's profile can switch to working as them. While they do, they get only that
person's broker view (never owner, office or accounting), without statements or pay. See middleware.py."""
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.db.models import Q

OWNERS, STAFF, ACCOUNTING = 'Owners', 'Office staff', 'Accounting'


def acting_for(user):
    """The person this login is working as right now, or None."""
    return getattr(user, '_acting_for', None)


def who(user):
    """Whose profile this request works in: the person switched to, else the login itself."""
    return acting_for(user) or user


def _in(user, group):
    if acting_for(user) is not None:          # working as someone else: broker view only
        return False
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name=group).exists())


def is_owner(user):
    return _in(user, OWNERS)


def is_office(user):
    return is_owner(user) or _in(user, STAFF)


def is_accounting(user):
    return _in(user, ACCOUNTING)


def is_staff_only(user):
    """Office staff who aren't owners."""
    return _in(user, STAFF) and not is_owner(user)


def can_add_policy(user):
    """Owners (for any broker) and brokers (for themselves)."""
    return is_owner(user) or broker_of(user) is not None


def does_renewals(user):
    """Brokers for their own clients; owners for everyone."""
    return is_owner(user) or broker_of(user) is not None


def lists_all_policies(user):
    """Who gets the full Policies list: owners and accounting. Brokers get a list of their own."""
    return is_owner(user) or is_accounting(user)


def sees_all_policies(user):
    """Office staff and owners work on every policy; accounting can look at every policy but not change it."""
    return is_office(user) or is_accounting(user)


def broker_of(user):
    if not user.is_authenticated:
        return None
    return getattr(who(user), 'broker', None)


def sees_statements(user):
    """Statements and pay are personal: not shown while working as someone else."""
    return broker_of(user) is not None and acting_for(user) is None


def my_terms_q(user, prefix=''):
    """Policy years that are this person's: they are the account exec or the account rep."""
    if not user.is_authenticated:
        return Q(pk__in=[])
    q = Q(**{prefix + 'account_rep': who(user)})
    b = broker_of(user)
    if b is not None:
        q |= Q(**{prefix + 'broker': b})
    return q


def book_q(user, prefix=''):
    """What shows in someone's own book (home page and their Policies page): policy years where they are the account
    rep, plus those where they are the account exec and the rep isn't another broker (it's the default rep, Deepa)."""
    if not user.is_authenticated:
        return Q(pk__in=[])
    q = Q(**{prefix + 'account_rep': who(user)})
    b = broker_of(user)
    if b is not None:
        rep_not_a_broker = (Q(**{prefix + 'account_rep__isnull': True}) | Q(**{prefix + 'account_rep__broker__isnull': True})
                            | Q(**{prefix + 'account_rep__broker': b}))
        q |= Q(**{prefix + 'broker': b}) & rep_not_a_broker
    return q


def writes_policy(user, term):
    """Is this person the account exec or the account rep on this policy year?"""
    b = broker_of(user)
    return ((b is not None and term.broker_id == b.id)
            or (term.account_rep_id is not None and term.account_rep_id == who(user).id))


def require(check):
    def deco(view):
        @wraps(view)
        def wrapped(request, *a, **kw):
            if not request.user.is_authenticated:
                from django.contrib.auth.views import redirect_to_login
                return redirect_to_login(request.get_full_path())
            if not check(request.user):
                raise PermissionDenied
            return view(request, *a, **kw)
        return wrapped
    return deco


owner_required = require(is_owner)
office_required = require(is_office)
accounting_required = require(is_accounting)
member_required = require(lambda u: sees_all_policies(u) or broker_of(u) is not None)
home_required = require(lambda u: sees_all_policies(u) or broker_of(u) is not None or bool(switch_profiles(u)))


def visible_terms(user, qs):
    """Office sees everything; a broker sees only terms on policies they own."""
    if sees_all_policies(user):
        return qs
    return qs.filter(my_terms_q(user)) if broker_of(user) else qs.none()


def role_of(user):
    """'owner', 'staff', 'accounting', 'broker' or '' (no access yet), as the People page shows it."""
    if is_owner(user):
        return 'owner'
    if _in(user, STAFF):
        return 'staff'
    if _in(user, ACCOUNTING):
        return 'accounting'
    return 'broker' if broker_of(user) is not None else ''


ROLE_NAMES = {'owner': 'Owner', 'staff': 'Office staff', 'accounting': 'Accounting', 'broker': 'Broker', '': 'No access'}


def role_names(user):
    """Every role a login holds, for the People page."""
    names = []
    if user.is_superuser:
        names.append('Administrator')
    groups = {g.name for g in user.groups.all()}
    names += [label for group, label in ((OWNERS, 'Owner'), (STAFF, 'Office staff'), (ACCOUNTING, 'Accounting'))
              if group in groups]
    if getattr(user, 'broker', None) is not None:
        names.append('Broker')
    return names or ['No access']


def user_roles(user):
    """The role codes a login holds as groups: 'owner', 'staff', 'accounting'."""
    groups = {g.name for g in user.groups.all()}
    return [code for code, group in (('owner', OWNERS), ('staff', STAFF), ('accounting', ACCOUNTING)) if group in groups]


def switch_profiles(user):
    """Profiles this login may work as (people with a broker profile who added them as an authorized user)."""
    from .models import AuthorizedUser
    if not user.is_authenticated:
        return []
    return [a.profile for a in AuthorizedUser.objects.filter(user=user, profile__is_active=True, profile__broker__isnull=False)
            .select_related('profile__broker').order_by('profile__first_name', 'profile__username')]


def role_context(request):
    u = request.user
    if not u.is_authenticated:
        return {}
    return {'is_owner': is_owner(u), 'is_office': is_office(u), 'is_accounting': is_accounting(u),
            'sees_all': sees_all_policies(u), 'my_broker': broker_of(u), 'is_staff_only': is_staff_only(u),
            'can_add_policy': can_add_policy(u), 'does_renewals': does_renewals(u),
            'can_list_policies': lists_all_policies(u) or broker_of(u) is not None,
            'sees_statements': sees_statements(u), 'acting_for': acting_for(u), 'switch_to': switch_profiles(u)}
