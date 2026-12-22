"""Reviewer quality (gold cells, calibration) and comment threads. Included by review/urls.py (namespace `review`)."""
from django.urls import path

from . import views_quality as v

urlpatterns = [
    path("quality/", v.quality, name="quality"),
    path("quality/settings/", v.quality_settings, name="quality_settings"),
    path("quality/clear/<int:user_id>/", v.quality_clear, name="quality_clear"),
    path("quality/gold/seed/", v.gold_seed, name="gold_seed"),
    path("quality/gold/<int:gold_id>/retire/", v.gold_retire, name="gold_retire"),
    path("quality/gold/place/<int:batch_id>/", v.gold_place, name="gold_place"),
    path("quality/gold/<int:company_id>/<str:data_point>/<str:grain>/<str:period_end>/", v.gold_new, name="gold_new"),
    path("comments/cell/<int:company_id>/<str:data_point>/<str:grain>/<str:period_end>/", v.comments_cell, name="comments_cell"),
    path("comments/<str:target_type>/<int:target_id>/", v.comments_item, name="comments_item"),
]
