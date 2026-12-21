"""/review/login/ throttle: failed attempts per client IP and per username, counted in the shared DatabaseCache."""
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.urls import reverse

from review import login_throttle

User = get_user_model()
PASSWORD = "Ledger-Tie-Out-2026!"


@pytest.fixture(autouse=True)
def _setup(settings, db):
    settings.SECURE_SSL_REDIRECT = False
    settings.REVIEW_LOGIN_MAX_FAILURES = 3
    settings.REVIEW_LOGIN_TRUSTED_PROXIES = 0
    caches["login_throttle"].clear()
    User.objects.create_user("cfa@example.com", email="cfa@example.com", password=PASSWORD)
    User.objects.create_user("other@example.com", email="other@example.com", password=PASSWORD)


def _login(client, username, password, ip="10.0.0.1", **extra):
    return client.post(reverse("review:login"), {"username": username, "password": password}, REMOTE_ADDR=ip, **extra)


def test_throttle_uses_the_shared_database_cache():
    assert caches["login_throttle"].__class__.__name__ == "DatabaseCache"


def test_username_locked_after_max_failures_even_with_right_password_and_new_ip(client):
    for i in range(3):
        assert _login(client, "cfa@example.com", "wrong", ip=f"10.0.0.{i}").status_code == 200
    with patch("django.contrib.auth.forms.authenticate") as auth:
        response = _login(client, "CFA@example.com", PASSWORD, ip="10.9.9.9")
    assert response.status_code == 429
    assert response.context["throttle_message"] == login_throttle.LOCKED_MESSAGE
    auth.assert_not_called()  # a locked attempt never reaches authenticate()
    assert "_auth_user_id" not in client.session


def test_ip_locked_across_usernames(client):
    for name in ("a@example.com", "b@example.com", "c@example.com"):
        _login(client, name, "wrong", ip="10.1.1.1")
    assert _login(client, "other@example.com", PASSWORD, ip="10.1.1.1").status_code == 429
    assert _login(client, "other@example.com", PASSWORD, ip="10.2.2.2").status_code == 302


def test_below_limit_success_clears_the_username_counter(client):
    for _ in range(2):
        _login(client, "cfa@example.com", "wrong", ip="10.3.3.3")
    assert _login(client, "cfa@example.com", PASSWORD, ip="10.4.4.4").status_code == 302
    client.logout()
    for _ in range(2):
        _login(client, "cfa@example.com", "wrong", ip="10.5.5.5")
    assert _login(client, "cfa@example.com", PASSWORD, ip="10.6.6.6").status_code == 302


def test_window_expiry_unlocks(client):
    for _ in range(3):
        _login(client, "cfa@example.com", "wrong")
    assert _login(client, "cfa@example.com", PASSWORD).status_code == 429
    caches["login_throttle"].clear()  # stands in for the window expiring
    assert _login(client, "cfa@example.com", PASSWORD).status_code == 302


def test_trusted_proxy_count_picks_the_client_address(client, settings):
    settings.REVIEW_LOGIN_TRUSTED_PROXIES = 1
    for i in range(3):
        _login(client, f"x{i}@example.com", "wrong", ip="172.16.0.1", HTTP_X_FORWARDED_FOR=f"6.6.6.{i}, 203.0.113.7")
    # same proxy, different real client: not locked; spoofed left-most entries do not help the locked client
    assert _login(client, "other@example.com", PASSWORD, ip="172.16.0.1", HTTP_X_FORWARDED_FOR="198.51.100.2").status_code == 302
    client.logout()
    assert _login(client, "other@example.com", PASSWORD, ip="172.16.0.1",
                  HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.7").status_code == 429


def _admin_login(client, username, password, ip="10.0.0.1"):
    return client.post("/admin/login/", {"username": username, "password": password, "next": "/admin/"}, REMOTE_ADDR=ip)


def test_admin_login_is_throttled_and_shares_counters_with_the_desk(client):
    User.objects.create_user("ops@example.com", password=PASSWORD, is_staff=True)
    for i in range(2):
        assert _admin_login(client, "cfa@example.com", "wrong", ip=f"10.7.0.{i}").status_code == 200
    _login(client, "cfa@example.com", "wrong", ip="10.7.0.9")  # third failure, on the desk
    with patch("django.contrib.auth.forms.authenticate") as auth:
        response = _admin_login(client, "cfa@example.com", PASSWORD, ip="10.7.1.1")
    assert response.status_code == 429
    assert response.context["throttle_message"] == login_throttle.LOCKED_MESSAGE
    auth.assert_not_called()
    assert _login(client, "cfa@example.com", PASSWORD, ip="10.7.1.2").status_code == 429  # and the desk is locked too
    # a staff account below the limit still signs in, and success clears its username counter
    for _ in range(2):
        _admin_login(client, "ops@example.com", "wrong", ip="10.8.0.1")
    assert _admin_login(client, "ops@example.com", PASSWORD, ip="10.8.0.2").status_code == 302
    client.logout()
    for _ in range(2):
        _admin_login(client, "ops@example.com", "wrong", ip="10.8.0.3")
    assert _admin_login(client, "ops@example.com", PASSWORD, ip="10.8.0.4").status_code == 302


def test_admin_login_get_still_renders(client):
    assert client.get("/admin/login/").status_code == 200
