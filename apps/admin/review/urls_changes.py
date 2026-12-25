"""My changes (reviewer changes sent to the pipeline). Included by review/urls.py (namespace `review`)."""
from django.urls import path

from . import views_changes

urlpatterns = [
    path("changes/", views_changes.my_changes, name="changes"),
    path("changes/<int:item_id>/withdraw/", views_changes.withdraw_change, name="change_withdraw"),
]
