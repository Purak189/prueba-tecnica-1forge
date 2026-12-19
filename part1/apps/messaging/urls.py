from django.urls import path

from .views import dispatch_campaign_view

app_name = "messaging"

urlpatterns = [
    path(
        "campaigns/<int:campaign_id>/dispatch/",
        dispatch_campaign_view,
        name="campaign-dispatch",
    ),
]
