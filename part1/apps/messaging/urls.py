from django.urls import path

from .views import dispatch_campaign_view, inbound_webhook_view

app_name = "messaging"

urlpatterns = [
    path(
        "api/campaigns/<int:campaign_id>/dispatch/",
        dispatch_campaign_view,
        name="campaign-dispatch",
    ),
    path(
        "webhook/inbound",
        inbound_webhook_view,
        name="inbound-webhook",
    ),
]
