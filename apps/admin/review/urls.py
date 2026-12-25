from importlib.util import find_spec

from django.contrib.auth import views as auth_views
from django.urls import include, path

from . import views
from .login_throttle import ThrottledLoginView

app_name = "review"

urlpatterns = [
    path("login/", ThrottledLoginView.as_view(template_name="review/login.html", redirect_authenticated_user=True,
                                                next_page="/review/"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(next_page="/review/login/"), name="logout"),
    path("", views.home, name="home"),
    path("search/", views.search, name="search"),
    path("api/companies/", views.company_search_api, name="company_search_api"),
    path("c/<int:company_id>/", views.company, name="company"),
    path("c/<int:company_id>/assign/", views.company_assign, name="company_assign"),
    path("c/<int:company_id>/next/", views.next_cell, name="next_cell"),
    path("c/<int:company_id>/bulk/", views.bulk_verify, name="bulk"),
    path("c/<int:company_id>/cell/<str:data_point>/<str:grain>/<str:period_end>/", views.cell_review, name="cell"),
    path("c/<int:company_id>/line/<str:accession>/<int:report>/<int:line>/", views.fsn_line, name="fsn_line"),
    path("c/<int:company_id>/add/", views.addition_new, name="addition_new"),
    path("c/<int:company_id>/add/<int:supersedes_id>/revise/", views.addition_new, name="addition_revise"),
    path("queue/", views.queue, name="queue"),
    path("assignment/<int:assignment_id>/", views.assignment, name="assignment"),
    path("batches/", views.batches, name="batches"),
    path("batches/<int:batch_id>/", views.batch_detail, name="batch"),
    path("settings/", views.desk_settings, name="settings"),
]

# Lead queue / dashboards / exports and onboarding / guide / audit live in sibling modules (same `review` namespace).
for _module in ("review.urls_lead", "review.urls_onboarding", "review.urls_quality", "review.urls_changes"):
    if find_spec(_module) is not None:
        urlpatterns.append(path("", include(_module)))
