"""Reviewer Desk onboarding: invite -> set password -> sign in, one-time/expiring links, isolation from the cockpit."""
import re
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.urls import reverse

from review.models import DeskAuditEvent, Invitation
from review.roles import ADMIN, REVIEWER

User = get_user_model()
PASSWORD = "Ledger-Tie-Out-2026!"
LINK_RE = re.compile(r"https?://[^\s]+(/review/invite/[^\s]+/)")

COCKPIT_PAGES = [
    reverse("cockpit:overview"),
    reverse("coverage:dashboard"),
    *(reverse(f"operations:{name}") for name in (
        "pipeline", "quality", "companies", "mappings", "commands", "activity", "work-queue", "tickets", "ticket-analytics")),
]
ADMIN_PAGES = ["/admin/", "/admin/auth/user/", "/admin/review/verdict/"]


@pytest.fixture(autouse=True)
def _plain_http(settings):
    settings.SECURE_SSL_REDIRECT = False
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"


def _desk_user(username, role, **extra):
    user = User.objects.create_user(username, email=username, password=PASSWORD, **extra)
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def desk_admin(db):
    return _desk_user("admin@example.com", ADMIN)


def _invite(client, admin, email="cfa@example.com", role=REVIEWER):
    client.force_login(admin)
    response = client.post(reverse("review:people_invite"), {"email": email, "first_name": "Ada", "last_name": "Lovelace", "role": role})
    assert response.status_code == 302, response.content[:2000]
    client.logout()
    match = LINK_RE.search(mail.outbox[-1].body)
    assert match, mail.outbox[-1].body
    return User.objects.get(username=email), match.group(1)


def _accept(client, path, password=PASSWORD):
    first = client.get(path)
    assert first.status_code == 302 and first.url.endswith("/set-password/")  # token moved into the session
    return client.post(first.url, {"new_password1": password, "new_password2": password})


@pytest.mark.django_db
def test_invite_set_password_login_lands_on_desk(client, desk_admin):
    user, path = _invite(client, desk_admin)
    assert not user.has_usable_password() and user.is_active and not user.is_staff and not user.is_superuser
    assert user.groups.filter(name=REVIEWER).exists()
    assert mail.outbox[-1].to == ["cfa@example.com"]

    response = _accept(client, path)
    assert response.status_code == 302 and response.url == "/review/"
    assert Invitation.objects.get(user=user).accepted_at is not None
    assert client.get("/review/").status_code == 200  # signed in straight after setting the password

    client.logout()
    response = client.post(reverse("review:login"), {"username": "cfa@example.com", "password": PASSWORD})
    assert response.status_code == 302 and response.url == "/review/"
    assert client.get(reverse("review:guide")).status_code == 200
    actions = set(DeskAuditEvent.objects.values_list("action", flat=True))
    assert {"invite.sent", "invite.accepted", "auth.login"} <= actions


@pytest.mark.django_db
def test_used_link_is_rejected(client, desk_admin):
    _user, path = _invite(client, desk_admin)
    _accept(client, path)
    client.logout()
    assert client.get(path).status_code == 400


@pytest.mark.django_db
def test_expired_link_is_rejected(client, desk_admin, settings):
    _user, path = _invite(client, desk_admin)
    later = datetime.now() + timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT + 60)
    with patch.object(default_token_generator, "_now", return_value=later):
        assert client.get(path).status_code == 400


@pytest.mark.django_db
def test_garbage_and_tampered_links_are_rejected(client, desk_admin):
    _user, path = _invite(client, desk_admin)
    assert client.get(path[:-3] + "xx/").status_code == 400
    assert client.get("/review/invite/zzz/abc-def/").status_code == 400
    # The placeholder URL without a token in the session is not a way in either.
    assert client.get(re.sub(r"/[^/]+/$", "/set-password/", path)).status_code == 400


@pytest.mark.django_db
def test_resend_invalidates_the_earlier_link_and_revoke_kills_it(client, desk_admin):
    user, old_path = _invite(client, desk_admin)
    client.force_login(desk_admin)
    client.post(reverse("review:people_action", args=[user.pk, "resend"]))
    new_path = LINK_RE.search(mail.outbox[-1].body).group(1)
    client.logout()
    assert new_path != old_path
    assert client.get(old_path).status_code == 400
    assert client.get(new_path).status_code == 302

    client.force_login(desk_admin)
    client.post(reverse("review:people_action", args=[user.pk, "revoke"]))
    client.logout()
    user.refresh_from_db()
    assert not user.is_active
    assert client.get(new_path).status_code == 400


@pytest.mark.django_db
def test_reviewer_cannot_reach_cockpit_or_django_admin(client, desk_admin):
    user, path = _invite(client, desk_admin)
    _accept(client, path)  # signed in as the freshly invited reviewer, exactly as created by the invite flow
    for url in COCKPIT_PAGES + ADMIN_PAGES:
        response = client.get(url)
        assert response.status_code in (302, 403), url
        if response.status_code == 302:
            # DeskUserBoundaryMiddleware sends signed-in non-staff users back to the desk.
            assert response.url == "/review/", (url, response.url)
    for name in ("people", "audit"):  # admin-only desk pages
        assert client.get(reverse(f"review:{name}")).status_code == 403
    assert client.post(reverse("review:people_action", args=[desk_admin.pk, "deactivate"])).status_code == 403
    assert client.get(reverse("review:guide")).status_code == 200


@pytest.mark.django_db
def test_desk_admin_role_is_not_staff_either(client, desk_admin):
    other, path = _invite(client, desk_admin, email="admin2@example.com", role=ADMIN)
    _accept(client, path)
    assert not User.objects.get(pk=other.pk).is_staff
    assert client.get(reverse("cockpit:overview")).status_code == 302
    assert client.get(reverse("review:people")).status_code == 200


@pytest.mark.django_db
def test_deactivated_reviewer_cannot_sign_in_and_is_signed_out(client, desk_admin):
    reviewer = _desk_user("rev@example.com", REVIEWER)
    reviewer_client = client.__class__()
    assert reviewer_client.login(username="rev@example.com", password=PASSWORD)
    assert reviewer_client.get(reverse("review:guide")).status_code == 200

    client.force_login(desk_admin)
    assert client.post(reverse("review:people_action", args=[reviewer.pk, "deactivate"])).status_code == 302
    reviewer.refresh_from_db()
    assert not reviewer.is_active
    assert reviewer_client.get(reverse("review:guide")).status_code == 302  # existing session no longer authenticates
    response = reviewer_client.post(reverse("review:login"), {"username": "rev@example.com", "password": PASSWORD})
    assert response.status_code == 200  # login form re-rendered with an error
    assert reviewer_client.get(reverse("review:guide")).status_code == 302
    assert not client.__class__().login(username="rev@example.com", password=PASSWORD)


@pytest.mark.django_db
def test_team_page_counts_and_audit_filters(client, desk_admin):
    user, _path = _invite(client, desk_admin)
    client.force_login(desk_admin)
    page = client.get(reverse("review:people"))
    assert page.status_code == 200
    assert b"cfa@example.com" in page.content and b"invited" in page.content

    log = client.get(reverse("review:audit"), {"action": "invite.sent", "user": desk_admin.pk})
    assert log.status_code == 200 and b"invite.sent" in log.content
    empty = client.get(reverse("review:audit"), {"action": "invite.sent", "from": "2000-01-01", "to": "2000-01-02"})
    assert b"No events match" in empty.content
