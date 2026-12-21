"""Failed-login throttle for /review/login/ (per client IP and per username, shared through a DatabaseCache)."""
import hashlib

from django.conf import settings
from django.contrib.auth import views as auth_views
from django.core.cache import caches
from django.core.exceptions import NON_FIELD_ERRORS
from django.forms.utils import ErrorDict

LOCKED_MESSAGE = "Too many failed sign-in attempts. Wait 15 minutes and try again, or ask a lead to reset your password."


def _cache():
    return caches["login_throttle"]


def client_ip(request):
    """REMOTE_ADDR, or the address the outermost trusted proxy saw (X-Forwarded-For counted from the right)."""
    proxies = settings.REVIEW_LOGIN_TRUSTED_PROXIES
    if proxies > 0:
        hops = [h.strip() for h in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if h.strip()]
        if len(hops) >= proxies:
            return hops[-proxies]
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def _keys(request, username):
    keys = ["ip:" + client_ip(request)]
    name = (username or "").strip().lower()
    if name:
        keys.append("user:" + name)
    # hashed so an arbitrary posted username never becomes a long or odd cache key
    return ["review_login:" + hashlib.sha256(k.encode()).hexdigest() for k in keys]


def is_locked(request, username):
    counts = _cache().get_many(_keys(request, username))
    return any(v >= settings.REVIEW_LOGIN_MAX_FAILURES for v in counts.values())


def record_failure(request, username):
    cache = _cache()
    for key in _keys(request, username):
        # fixed window from the first failure: add() starts it, incr() keeps its expiry
        if not cache.add(key, 1, settings.REVIEW_LOGIN_WINDOW_SECONDS):
            try:
                cache.incr(key)
            except ValueError:  # expired between add() and incr()
                cache.add(key, 1, settings.REVIEW_LOGIN_WINDOW_SECONDS)


def clear_user(request, username):
    _cache().delete_many(_keys(request, username)[1:])


class ThrottledLoginView(auth_views.LoginView):
    def post(self, request, *args, **kwargs):
        username = request.POST.get("username", "")
        if is_locked(request, username):
            # Unbound form with a preset error: rendering it must not run authenticate() for a locked key.
            form = self.get_form_class()(request, initial={"username": username})
            form._errors = ErrorDict({NON_FIELD_ERRORS: form.error_class([LOCKED_MESSAGE])})
            response = self.render_to_response(self.get_context_data(form=form, throttled=True,
                                                                      throttle_message=LOCKED_MESSAGE))
            response.status_code = 429
            return response
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        record_failure(self.request, self.request.POST.get("username", ""))
        return super().form_invalid(form)

    def form_valid(self, form):
        clear_user(self.request, form.get_user().get_username())
        return super().form_valid(form)


def throttled_admin_login(request, extra_context=None):
    """/admin/login/ with the same counters as /review/login/, so a desk password cannot be guessed through the admin."""
    from django.contrib import admin
    from django.contrib.admin.forms import AdminAuthenticationForm
    from django.contrib.auth import REDIRECT_FIELD_NAME
    from django.template.response import TemplateResponse

    username = request.POST.get("username", "") if request.method == "POST" else ""
    if request.method == "POST" and is_locked(request, username):
        form = AdminAuthenticationForm(request, initial={"username": username})
        form._errors = ErrorDict({NON_FIELD_ERRORS: form.error_class([LOCKED_MESSAGE])})
        context = {
            **admin.site.each_context(request), "title": "Log in", "subtitle": None, "app_path": request.get_full_path(),
            "username": request.user.get_username(), "form": form, "throttled": True, "throttle_message": LOCKED_MESSAGE,
            REDIRECT_FIELD_NAME: request.POST.get(REDIRECT_FIELD_NAME, ""), **(extra_context or {}),
        }
        request.current_app = admin.site.name
        return TemplateResponse(request, admin.site.login_template or "admin/login.html", context, status=429)
    response = admin.site.login(request, extra_context)
    if request.method == "POST":
        # the admin re-renders the form (200) on a failed sign-in and redirects on success
        if response.status_code == 200:
            record_failure(request, username)
        elif 300 <= response.status_code < 400:
            clear_user(request, username)
    return response
