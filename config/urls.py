"""Sweeft URL configuration."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path


def healthz(request):
    """Platform health check: proves the process is alive and serving.

    Deliberately touches nothing (no DB, no session, no chain) so a cold
    boot, an empty projection, or a down RPC can never fail it. Anything
    deeper belongs to /api/health/ or the indexer status endpoints.
    """
    return JsonResponse({"ok": True})


urlpatterns = [
    path("healthz/", healthz),
    path("admin/", admin.site.urls),
    path("", include("apps.marketplace.urls")),
    path("", include("apps.escrow.urls")),
    path("", include("apps.api.urls")),
    path("", include("apps.participants.urls")),
    path("", include("apps.governance.urls")),
    path("", include("apps.oracle.urls")),
    path("", include("apps.ai.urls")),
    path("", include("apps.blockchain.urls")),
    path("", include("apps.logistics.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
