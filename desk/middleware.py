"""Authorized users: a login can switch to working as another person's broker profile."""
from .models import AuthorizedUser

SESSION_KEY = 'acting_as'


class ActingAsMiddleware:
    """If this login has switched to another person's profile (and is still authorized), mark request.user with it.
    The role checks in roles.py then give them that person's broker view, without statements or pay."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        u = request.user
        if u.is_authenticated:
            pid = request.session.get(SESSION_KEY)
            if pid:
                a = (AuthorizedUser.objects.filter(profile_id=pid, user=u, profile__is_active=True)
                     .select_related('profile__broker').first())
                if a is not None and getattr(a.profile, 'broker', None) is not None:
                    u._acting_for = a.profile
                else:
                    request.session.pop(SESSION_KEY, None)
        return self.get_response(request)
