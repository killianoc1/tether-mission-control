"""Browser page routes (HTML).  The data itself comes from the REST API in api/urls.py."""
from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("scenarios/<int:pk>/", views.scenario_detail, name="scenario-detail"),
    path("guide/", views.about, name="guide"),
    # Progressive Web App files (must live at the site root, not under /static/)
    path("manifest.webmanifest", views.manifest, name="manifest"),
    path("sw.js", views.service_worker, name="service-worker"),
    path("offline/", views.offline, name="offline"),
]
