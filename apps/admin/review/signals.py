from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from .audit import record


@receiver(user_logged_in)
def _logged_in(sender, request, user, **_kwargs):
    if request is not None and request.path.startswith("/review/"):
        record(request, "auth.login", "user", user.pk)


@receiver(user_logged_out)
def _logged_out(sender, request, user, **_kwargs):
    if request is not None and user is not None and request.path.startswith("/review/"):
        record(request, "auth.logout", "user", user.pk)


@receiver(user_login_failed)
def _login_failed(sender, credentials, request=None, **_kwargs):
    if request is not None and request.path.startswith("/review/"):
        record(None, "auth.login_failed", "user", credentials.get("username", "")[:150])
