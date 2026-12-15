"""Who can do what.

Owners    : everything, including rates, brokers, importing statements and approving payroll.
Office staff: add and edit policies for any broker, work the upload queue and the exceptions.
Brokers   : add policies for themselves; see only their own policies, pending items and statements.

Owners and office staff are Django groups ("Owners", "Office staff"). A broker is a user linked to a Broker record."""
from functools import wraps

from django.core.exceptions import PermissionDenied

OWNERS, STAFF = 'Owners', 'Office staff'


def _in(user, group):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name=group).exists())


def is_owner(user):
    return _in(user, OWNERS)


def is_office(user):
    return is_owner(user) or _in(user, STAFF)


def broker_of(user):
    return getattr(user, 'broker', None) if user.is_authenticated else None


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
member_required = require(lambda u: is_office(u) or broker_of(u) is not None)


def visible_terms(user, qs):
    """Office sees everything; a broker sees only terms on policies they own."""
    if is_office(user):
        return qs
    b = broker_of(user)
    return qs.filter(broker=b) if b else qs.none()


def role_context(request):
    u = request.user
    return {'is_owner': is_owner(u), 'is_office': is_office(u), 'my_broker': broker_of(u)} if u.is_authenticated else {}
