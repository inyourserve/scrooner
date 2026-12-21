"""Desk roles are Django groups. Reviewers are never is_staff, so every staff-only cockpit page refuses them."""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

REVIEWER = "Reviewer"
LEAD = "Lead reviewer"
ADMIN = "Admin"
ROLES = (REVIEWER, LEAD, ADMIN)

PERM_REVIEW = "review.review_cells"
PERM_LEAD = "review.lead_review"
PERM_ADMIN = "review.admin_desk"
PERM_EXPORT = "review.export_findings"

ROLE_PERMISSIONS = {
    REVIEWER: ["review_cells"],
    LEAD: ["review_cells", "lead_review", "export_findings"],
    ADMIN: ["review_cells", "lead_review", "export_findings", "admin_desk"],
}

LOGIN_URL = "/review/login/"


def is_lead(user):
    return user.has_perm(PERM_LEAD)


def is_desk_admin(user):
    return user.has_perm(PERM_ADMIN)


def role_of(user):
    if user.has_perm(PERM_ADMIN):
        return ADMIN
    if user.has_perm(PERM_LEAD):
        return LEAD
    if user.has_perm(PERM_REVIEW):
        return REVIEWER
    return None


def desk_permission(perm):
    """Login (desk login page) + permission. Authenticated users without the permission get 403, not a redirect loop."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), LOGIN_URL)
            if not request.user.is_active or not request.user.has_perm(perm):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


reviewer_required = desk_permission(PERM_REVIEW)
lead_required = desk_permission(PERM_LEAD)
admin_required = desk_permission(PERM_ADMIN)
export_required = desk_permission(PERM_EXPORT)
