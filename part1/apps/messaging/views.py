import json
from datetime import datetime, timezone as dt_timezone

from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.messaging.models import Campaign
from apps.messaging.services.dispatcher import dispatch_campaign
from apps.messaging.services.inbound_classifier import process_inbound_webhook
from apps.messaging.services.metrics import build_campaign_metrics, get_lines_status


def _parse_timestamp(raw_ts) -> datetime:
    if raw_ts is None or raw_ts == "":
        return timezone.now()
    if isinstance(raw_ts, (int, float)):
        return datetime.fromtimestamp(raw_ts, tz=dt_timezone.utc)
    if isinstance(raw_ts, str):
        parsed = parse_datetime(raw_ts)
        if parsed is not None:
            if timezone.is_naive(parsed):
                return timezone.make_aware(parsed, dt_timezone.utc)
            return parsed
    raise ValueError("Invalid timestamp format.")


@csrf_exempt
@require_POST
def dispatch_campaign_view(request, campaign_id: int) -> JsonResponse:
    """Trigger dispatch for a single campaign and return the execution summary."""
    campaign = Campaign.objects.filter(pk=campaign_id).first()
    if campaign is None:
        return JsonResponse({"detail": "Campaign not found."}, status=404)

    report = dispatch_campaign(campaign)
    return JsonResponse(report.to_dict(), status=200)


@csrf_exempt
@require_POST
def inbound_webhook_view(request) -> JsonResponse:
    """Receive inbound WhatsApp messages idempotently and classify them."""
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"detail": "Invalid JSON payload."}, status=400)

    required = ("message_id", "line", "from", "body")
    missing = [field for field in required if not payload.get(field)]
    if missing:
        return JsonResponse(
            {"detail": f"Missing required fields: {', '.join(missing)}"},
            status=400,
        )

    try:
        received_at = _parse_timestamp(payload.get("timestamp"))
        result = process_inbound_webhook(
            message_id=str(payload["message_id"]),
            line_name=str(payload["line"]),
            from_phone=str(payload["from"]),
            body=str(payload["body"]),
            received_at=received_at,
        )
    except ValueError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)

    return JsonResponse(result.to_dict(), status=200)


@require_GET
def campaign_metrics_view(request, campaign_id: int) -> JsonResponse:
    """Return JSON metrics for a campaign and current WhatsApp line statuses."""
    campaign = Campaign.objects.filter(pk=campaign_id).first()
    if campaign is None:
        return JsonResponse({"detail": "Campaign not found."}, status=404)

    return JsonResponse(build_campaign_metrics(campaign), status=200)


@require_GET
def dashboard_view(request):
    """Render live MTV dashboard showing WhatsApp lines and campaign metrics."""
    campaigns = Campaign.objects.order_by("-created_at", "id")
    context = {
        "lines": get_lines_status(),
        "campaign_metrics": [build_campaign_metrics(c) for c in campaigns],
    }
    return render(request, "messaging/dashboard.html", context)
