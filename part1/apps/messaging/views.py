from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.messaging.models import Campaign
from apps.messaging.services.dispatcher import dispatch_campaign


@csrf_exempt
@require_POST
def dispatch_campaign_view(request, campaign_id: int) -> JsonResponse:
    """Trigger dispatch for a single campaign and return the execution summary."""
    campaign = Campaign.objects.filter(pk=campaign_id).first()
    if campaign is None:
        return JsonResponse({"detail": "Campaign not found."}, status=404)

    report = dispatch_campaign(campaign)
    return JsonResponse(report.to_dict(), status=200)
