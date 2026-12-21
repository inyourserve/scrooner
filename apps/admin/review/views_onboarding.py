"""Reviewer Desk onboarding: invite, accept, team, audit log, guide.

Desk users are never ``is_staff``, so every staff-only cockpit page (``/``, ``/ops/*``, ``/coverage/*``, ``/admin/``)
refuses them. Invitation links use Django's password-reset token generator: the token hashes the password, so setting
the password (accept), re-issuing (resend) or revoking all invalidate every earlier link, and it expires after
``PASSWORD_RESET_TIMEOUT`` (``REVIEW_INVITE_TIMEOUT_DAYS``).
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Max
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from . import audit
from .forms import InviteForm
from .models import Addition, DeskAuditEvent, Invitation, MappingProposal, MappingReview, Outcome, Verdict, WrongReason
from .roles import REVIEWER, ROLE_PERMISSIONS, ROLES, admin_required, reviewer_required, role_of

User = get_user_model()
INVITE_SESSION_TOKEN = "_review_invite_token"
INVITE_URL_TOKEN = "set-password"  # placeholder in the URL once the real token is moved into the session
AUDIT_PAGE_SIZE = 100


# ---- roles + invitation helpers -----------------------------------------------------------------------------------------
def ensure_role_group(role):
    """The Django group for a desk role, with exactly the permissions roles.py lists for it."""
    group, _ = Group.objects.get_or_create(name=role)
    perms = Permission.objects.filter(content_type__app_label="review", codename__in=ROLE_PERMISSIONS[role])
    group.permissions.set(perms)
    return group


def set_role(user, role):
    user.groups.remove(*Group.objects.filter(name__in=ROLES))
    user.groups.add(ensure_role_group(role))


def invitation_link(request, user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    path = reverse("review:accept_invite", kwargs={"uidb64": uid, "token": token})
    base = getattr(settings, "REVIEW_DESK_BASE_URL", "") or (request.build_absolute_uri("/")[:-1] if request else "")
    return base.rstrip("/") + path


def send_invitation(request, invitation):
    """Email a fresh one-time link. Resetting the unusable password first invalidates every earlier link."""
    user = invitation.user
    user.set_unusable_password()
    user.save(update_fields=["password"])
    link = invitation_link(request, user)
    days = getattr(settings, "REVIEW_INVITE_TIMEOUT_DAYS", 7)
    context = {"invitation": invitation, "user": user, "link": link, "days": days,
               "inviter": invitation.invited_by.get_full_name() or invitation.invited_by.get_username() if invitation.invited_by else "Scrooner"}
    send_mail(
        subject="Your Scrooner Reviewer Desk invitation",
        message=render_to_string("review/onboarding/invite_email.txt", context),
        from_email=None,
        recipient_list=[invitation.email],
    )
    return link


def _invite_state(user, invitation):
    if invitation is None or invitation.accepted_at:
        return "active" if user.is_active else "deactivated"
    if not user.is_active:
        return "revoked"
    days = getattr(settings, "REVIEW_INVITE_TIMEOUT_DAYS", 7)
    sent = invitation.created_at
    if timezone.now() - sent > timedelta(days=days):
        return "expired"
    return "invited"


def _latest_invitations(user_ids):
    latest = {}
    for inv in Invitation.objects.filter(user_id__in=user_ids).order_by("created_at", "id"):
        latest[inv.user_id] = inv  # last one wins
    return latest


def _cells_reviewed(user_ids):
    """Distinct cell keys with at least one verdict, per reviewer (one query)."""
    seen = defaultdict(set)
    rows = Verdict.objects.filter(reviewer_id__in=user_ids).values_list("reviewer_id", "company_id", "data_point", "grain", "period_end").distinct()
    for reviewer_id, *key in rows:
        seen[reviewer_id].add(tuple(key))
    return {uid: len(keys) for uid, keys in seen.items()}


def _count_by(model, field, user_ids):
    rows = model.objects.filter(**{f"{field}__in": user_ids}).values(field).annotate(n=Count("id"))
    return {row[field]: row["n"] for row in rows}


# ---- team (admin) --------------------------------------------------------------------------------------------------------
@admin_required
def people(request):
    users = list(User.objects.filter(groups__name__in=ROLES).distinct().prefetch_related("groups").order_by("-is_active", "username"))
    ids = [u.pk for u in users]
    invitations = _latest_invitations(ids)
    cells = _cells_reviewed(ids)
    proposals = _count_by(MappingProposal, "reviewer_id", ids)
    additions = _count_by(Addition, "reviewer_id", ids)
    mapping_reviews = _count_by(MappingReview, "reviewer_id", ids)
    last_event = {row["actor_id"]: row["last"] for row in
                  DeskAuditEvent.objects.filter(actor_id__in=ids).values("actor_id").annotate(last=Max("created_at"))}
    rows = []
    for u in users:
        candidates = [t for t in (u.last_login, last_event.get(u.pk)) if t]
        rows.append({
            "user": u,
            "role": role_of(u) or next((g.name for g in u.groups.all() if g.name in ROLES), ""),
            "state": _invite_state(u, invitations.get(u.pk)),
            "invitation": invitations.get(u.pk),
            "last_active": max(candidates) if candidates else None,
            "cells_reviewed": cells.get(u.pk, 0),
            "proposals": proposals.get(u.pk, 0),
            "additions": additions.get(u.pk, 0),
            "mapping_reviews": mapping_reviews.get(u.pk, 0),
        })
    return render(request, "review/onboarding/people.html", {
        "rows": rows, "form": InviteForm(), "roles": ROLES,
        "email_backend": settings.EMAIL_BACKEND.split(".")[-2] if settings.EMAIL_BACKEND.count(".") > 1 else settings.EMAIL_BACKEND,
    })


@admin_required
def people_invite(request):
    form = InviteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        with transaction.atomic():
            user = User.objects.create_user(username=data["email"], email=data["email"],
                                            first_name=data.get("first_name", ""), last_name=data.get("last_name", ""))
            user.is_staff = False  # never staff: the operations cockpit stays closed to desk users
            user.is_superuser = False
            user.set_unusable_password()
            user.save()
            set_role(user, data["role"])
            invitation = Invitation.objects.create(email=data["email"], role=data["role"], user=user, invited_by=request.user)
            link = send_invitation(request, invitation)
        audit.record(request, "invite.sent", "user", user.pk, email=data["email"], role=data["role"])
        messages.success(request, f"Invitation sent to {data['email']}.")
        if request.POST.get("show_link"):
            messages.info(request, f"One-time link (share privately): {link}")
        return redirect("review:people")
    return render(request, "review/onboarding/invite.html", {"form": form})


@admin_required
@require_POST
def people_action(request, user_id, action):
    user = get_object_or_404(User, pk=user_id)
    if user == request.user and action in ("deactivate", "revoke", "role"):
        messages.error(request, "You cannot change your own access here.")
        return redirect("review:people")
    if user.is_staff or user.is_superuser:
        messages.error(request, "Staff and superuser accounts are managed in /admin/, not on the desk.")
        return redirect("review:people")
    latest = Invitation.objects.filter(user=user).order_by("-created_at", "-id").first()
    detail = {}
    if action == "resend":
        if latest is not None and latest.accepted_at:
            messages.error(request, "This person already accepted; use a password reset instead.")
            return redirect("review:people")
        role = role_of(user) or (latest.role if latest else REVIEWER)
        user.is_active = True
        user.save(update_fields=["is_active"])
        invitation = Invitation.objects.create(email=user.email, role=role, user=user, invited_by=request.user)
        link = send_invitation(request, invitation)
        messages.success(request, f"New invitation sent to {user.email}; earlier links no longer work.")
        if request.POST.get("show_link"):
            messages.info(request, f"One-time link (share privately): {link}")
    elif action == "revoke":
        if latest is not None and latest.accepted_at:
            messages.error(request, "Already accepted; deactivate the person instead.")
            return redirect("review:people")
        user.is_active = False
        user.set_unusable_password()  # new hash: the emailed link stops working
        user.save(update_fields=["is_active", "password"])
        messages.success(request, f"Invitation for {user.email} revoked.")
    elif action == "deactivate":
        user.is_active = False  # ModelBackend refuses inactive users at login and on every request (session too)
        user.save(update_fields=["is_active"])
        messages.success(request, f"{user.email} deactivated. Their work stays on record.")
    elif action == "activate":
        user.is_active = True
        user.save(update_fields=["is_active"])
        messages.success(request, f"{user.email} reactivated.")
    elif action == "role":
        role = request.POST.get("role")
        if role not in ROLES:
            messages.error(request, "Pick a role.")
            return redirect("review:people")
        set_role(user, role)
        detail["role"] = role
        messages.success(request, f"{user.email} is now {role}.")
    else:
        return redirect("review:people")
    audit.record(request, f"team.{action}", "user", user.pk, email=user.email, **detail)
    return redirect("review:people")


# ---- accept invitation (public, token-gated) -----------------------------------------------------------------------------
def _invited_user(uidb64):
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(uidb64)))
    except (User.DoesNotExist, ValueError, TypeError, OverflowError):
        return None
    # Revoked / deactivated people and staff accounts never accept through the desk.
    if not user.is_active or user.is_staff or user.is_superuser:
        return None
    return user


@sensitive_post_parameters()
@never_cache
def accept_invite(request, uidb64, token):
    user = _invited_user(uidb64)
    if user is not None and token != INVITE_URL_TOKEN:
        if default_token_generator.check_token(user, token):
            # Move the token into the session so it never sits in the address bar or a Referer header.
            request.session[INVITE_SESSION_TOKEN] = token
            return redirect(request.path.replace(token, INVITE_URL_TOKEN))
        user = None
    elif user is not None:
        session_token = request.session.get(INVITE_SESSION_TOKEN)
        if not session_token or not default_token_generator.check_token(user, session_token):
            user = None
    if user is None:
        audit.record(None, "invite.link_rejected", "user", uidb64[:40])
        return render(request, "review/onboarding/invite_invalid.html", {}, status=400)

    form = SetPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()  # new password hash: this link and every earlier one stop working
        request.session.pop(INVITE_SESSION_TOKEN, None)
        Invitation.objects.filter(user=user, accepted_at__isnull=True).update(accepted_at=timezone.now())
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        audit.record(request, "invite.accepted", "user", user.pk)
        messages.success(request, "Welcome. Your password is set. Start with the guide if this is your first time.")
        return redirect("/review/")
    return render(request, "review/onboarding/accept.html", {"form": form, "invitee": user})


# ---- audit log (admin) ---------------------------------------------------------------------------------------------------
def _date(value):
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


@admin_required
def audit_log(request):
    events = DeskAuditEvent.objects.select_related("actor")
    user_id = request.GET.get("user", "").strip()
    action = request.GET.get("action", "").strip()
    start, end = _date(request.GET.get("from")), _date(request.GET.get("to"))
    if user_id.isdigit():
        events = events.filter(actor_id=int(user_id))
    if action:
        events = events.filter(action__startswith=action)
    tz = timezone.get_current_timezone()
    if start:
        events = events.filter(created_at__gte=timezone.make_aware(datetime.combine(start, time.min), tz))
    if end:
        events = events.filter(created_at__lt=timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), tz))
    page = Paginator(events, AUDIT_PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "review/onboarding/audit.html", {
        "page": page,
        "users": User.objects.filter(pk__in=DeskAuditEvent.objects.exclude(actor=None).values("actor_id")).order_by("username"),
        "actions": DeskAuditEvent.objects.order_by("action").values_list("action", flat=True).distinct(),
        "selected": {"user": user_id, "action": action, "from": start.isoformat() if start else "", "to": end.isoformat() if end else ""},
        "querystring": query.urlencode(),
    })


# ---- guide (every desk user) ---------------------------------------------------------------------------------------------
@reviewer_required
def guide(request):
    return render(request, "review/guide.html", {
        "outcomes": Outcome.choices, "reasons": WrongReason.choices,
        "invite_days": getattr(settings, "REVIEW_INVITE_TIMEOUT_DAYS", 7),
    })


