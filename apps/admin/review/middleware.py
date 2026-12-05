from django.shortcuts import redirect

ALLOWED_PREFIXES = ("/review/", "/static/", "/health/")


class DeskUserBoundaryMiddleware:
    """Signed-in non-staff users (desk reviewers) only ever see the desk.

    The cockpit's own views already refuse them (staff_member_required); this sends them to /review/ instead of the
    Django admin login page. Staff users are untouched."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not user.is_staff and not request.path.startswith(ALLOWED_PREFIXES):
            return redirect("/review/")
        return self.get_response(request)
