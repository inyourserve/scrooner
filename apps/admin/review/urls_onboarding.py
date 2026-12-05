"""Onboarding, team, audit log and guide. Included by review/urls.py into the `review` namespace (no app_name here)."""
from django.urls import path

from . import views_onboarding as v

urlpatterns = [
    path("guide/", v.guide, name="guide"),
    path("people/", v.people, name="people"),
    path("people/invite/", v.people_invite, name="people_invite"),
    path("people/<int:user_id>/<slug:action>/", v.people_action, name="people_action"),
    path("invite/<uidb64>/<token>/", v.accept_invite, name="accept_invite"),
    path("audit/", v.audit_log, name="audit"),
]
