"""Lead queue, adjudication, company sign-off, dashboards and exports. Included by review/urls.py (namespace `review`)."""
from django.urls import path

from . import export, views_lead

urlpatterns = [
    path("lead/", views_lead.queue, name="lead"),
    path("lead/cell/<int:company_id>/<str:data_point>/<str:grain>/<str:period_end>/", views_lead.cell, name="adjudicate"),
    path("lead/item/<str:target_type>/<int:target_id>/", views_lead.item, name="lead_item"),
    path("lead/companies/", views_lead.signoffs, name="lead_companies"),
    path("c/<int:company_id>/signoff/", views_lead.signoff, name="company_signoff"),
    path("dashboard/", views_lead.dashboard, name="dashboard"),
    path("export/wrong.csv", export.wrong_values, name="export_wrong"),
    path("export/additions.csv", export.additions, name="export_additions"),
    path("export/mapping_proposals.csv", export.mapping_proposals, name="export_proposals"),
]
