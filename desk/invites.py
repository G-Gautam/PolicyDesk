from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


def invite_link(user, base_url=''):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return base_url.rstrip('/') + reverse('password_reset_confirm', kwargs=dict(uidb64=uid, token=token))


def send_invite(user, base_url=''):
    link = invite_link(user, base_url or getattr(settings, 'SITE_URL', ''))
    send_mail('Your login for the %s policy desk' % settings.BRANCH_NAME,
              'Hello,\n\nAn account has been made for you. Set your password here:\n\n%s\n\n'
              'Your username is %s.\n' % (link, user.username),
              settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=True)
    return link
