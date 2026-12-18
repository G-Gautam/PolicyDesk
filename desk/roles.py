"""Who can do what.

Owners      : everything about the business (brokers, rates, people, activity), plus each month's payroll totals.
Office staff: work the upload queue (new policies and policy changes). They open policies from the queue but don't
              browse the policy list, add policies or do renewals.
Brokers do renewals for their own clients.
Accounting  : runs payroll with the separate payroll tool: downloads the policies file, uploads the results; can look
              at (not change) any policy.
Brokers     : add policies for themselves; see only their own policies, pending items and statements.

Owners, office staff and accounting are Django groups. A broker is a user linked to a Broker record."""
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.db.models import Q

OWNERS, STAFF, ACCOUNTING = 'Owners', 'Office staff', 'Accounting'


def _in(user, group):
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
    return getattr(user, 'broker', None) if user.is_authenticated else None


def my_terms_q(user, prefix=''):
    """Policy years that are this person's: they are the account exec or the account rep."""
    if not user.is_authenticated:
        return Q(pk__in=[])
    q = Q(**{prefix + 'account_rep': user})
    b = broker_of(user)
    if b is not None:
        q |= Q(**{prefix + 'broker': b})
    return q


def writes_policy(user, term):
    """Is this person the account exec or the account rep on this policy year?"""
    b = broker_of(user)
    return ((b is not None and term.broker_id == b.id)
            or (term.account_rep_id is not None and term.account_rep_id == user.id))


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


def role_context(request):
    u = request.user
    if not u.is_authenticated:
        return {}
    return {'is_owner': is_owner(u), 'is_office': is_office(u), 'is_accounting': is_accounting(u),
            'sees_all': sees_all_policies(u), 'my_broker': broker_of(u), 'is_staff_only': is_staff_only(u),
            'can_add_policy': can_add_policy(u), 'does_renewals': does_renewals(u),
            'can_list_policies': lists_all_policies(u) or broker_of(u) is not None}
