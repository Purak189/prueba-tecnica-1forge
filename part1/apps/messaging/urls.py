from django.urls import path

from .views import (
    campaign_metrics_view,
    campaigns_view,
    contacts_import_view,
    dispatch_campaign_view,
    health_check_view,
    inbound_webhook_view,
    line_messages_view,
    lines_list_view,
    lines_seed_view,
)

app_name = "messaging"

urlpatterns = [
    path("", health_check_view, name="health-check"),
    path("api/campaigns/", campaigns_view, name="campaigns-list-create"),
    path(
        "api/campaigns/<int:campaign_id>/dispatch/",
        dispatch_campaign_view,
        name="campaign-dispatch",
    ),
    path(
        "api/contacts/import/",
        contacts_import_view,
        name="contacts-import",
    ),
    path("api/lines/", lines_list_view, name="lines-list"),
    path("api/lines/seed/", lines_seed_view, name="lines-seed"),
    path("api/lines/<str:line_name>/messages/", line_messages_view, name="line-messages"),
    path(
        "campaigns/<int:campaign_id>/metrics",
        campaign_metrics_view,
        name="campaign-metrics",
    ),
    path(
        "webhook/inbound",
        inbound_webhook_view,
        name="inbound-webhook",
    ),
]
