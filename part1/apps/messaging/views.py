import json
from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import connection
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.messaging.models import Campaign, CampaignDelivery, Contact, WhatsAppLine
from apps.messaging.services.csv_importer import import_contacts_from_csv
from apps.messaging.services.dispatcher import dispatch_campaign
from apps.messaging.services.inbound_classifier import process_inbound_webhook
from apps.messaging.services.metrics import (
    build_campaign_metrics,
    get_line_messages,
    get_lines_status,
)

LIMA_TZ = ZoneInfo("America/Lima")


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


@require_GET
def health_check_view(request) -> JsonResponse:
    """Verify service and database health, returning current Lima server time."""
    server_time_lima = timezone.now().astimezone(LIMA_TZ).isoformat()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse(
            {
                "status": "error",
                "service": "whatsapp-dispatcher-api",
                "database": "disconnected",
                "timezone": "America/Lima",
                "server_time_lima": server_time_lima,
            },
            status=503,
        )

    return JsonResponse(
        {
            "status": "ok",
            "service": "whatsapp-dispatcher-api",
            "database": "connected",
            "timezone": "America/Lima",
            "server_time_lima": server_time_lima,
        },
        status=200,
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def campaigns_view(request) -> JsonResponse:
    """List campaigns or create a new campaign with 180-char validation."""
    if request.method == "GET":
        campaigns = [
            {
                "id": c.id,
                "name": c.name,
                "message_text": c.message_text,
                "created_at": c.created_at.isoformat(),
            }
            for c in Campaign.objects.order_by("-created_at", "id")
        ]
        return JsonResponse({"campaigns": campaigns}, status=200)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"detail": "Invalid JSON payload."}, status=400)

    name = str(payload.get("name") or "").strip()
    message_text = str(payload.get("message_text") or "").strip()
    if not name or not message_text:
        return JsonResponse(
            {"detail": "Fields 'name' and 'message_text' are required."},
            status=400,
        )

    campaign = Campaign(name=name, message_text=message_text)
    try:
        campaign.full_clean()
    except ValidationError as exc:
        return JsonResponse({"detail": exc.message_dict}, status=400)

    campaign.save()
    return JsonResponse(
        {
            "id": campaign.id,
            "name": campaign.name,
            "message_text": campaign.message_text,
            "created_at": campaign.created_at.isoformat(),
        },
        status=201,
    )


@csrf_exempt
@require_POST
def contacts_import_view(request) -> JsonResponse:
    """Import contacts from CSV and optionally enroll them in a campaign."""
    uploaded_file = request.FILES.get("file")
    if uploaded_file is None:
        return JsonResponse({"detail": "CSV file ('file') is required."}, status=400)

    campaign = None
    raw_campaign_id = request.POST.get("campaign_id")
    if raw_campaign_id:
        try:
            campaign_id = int(raw_campaign_id)
        except ValueError:
            return JsonResponse({"detail": "Invalid 'campaign_id'."}, status=400)
        campaign = Campaign.objects.filter(pk=campaign_id).first()
        if campaign is None:
            return JsonResponse({"detail": "Campaign not found."}, status=404)

    try:
        report = import_contacts_from_csv(uploaded_file)
    except ValueError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)

    enrolled = 0
    if campaign is not None and report.created_phones:
        contact_ids = list(
            Contact.objects.filter(
                phone__in=report.created_phones,
                status=Contact.Status.VALID,
            ).values_list("id", flat=True)
        )
        before_count = CampaignDelivery.objects.filter(campaign=campaign).count()
        CampaignDelivery.objects.bulk_create(
            [
                CampaignDelivery(
                    campaign=campaign,
                    contact_id=cid,
                    status=CampaignDelivery.Status.PENDING,
                )
                for cid in contact_ids
            ],
            ignore_conflicts=True,
        )
        enrolled = CampaignDelivery.objects.filter(campaign=campaign).count() - before_count

    return JsonResponse(
        {
            "imported": report.created,
            "enrolled": enrolled,
            "total_rows": report.total_rows,
            "discarded": [
                {
                    "row_number": err.row_number,
                    "ruc": err.ruc,
                    "reason": err.reason,
                }
                for err in report.errors
            ],
        },
        status=200,
    )


@csrf_exempt
@require_POST
def dispatch_campaign_view(request, campaign_id: int) -> JsonResponse:
    """Trigger dispatch for a single campaign and return the execution summary."""
    campaign = Campaign.objects.filter(pk=campaign_id).first()
    if campaign is None:
        return JsonResponse({"detail": "Campaign not found."}, status=404)

    report = dispatch_campaign(campaign)
    return JsonResponse(report.to_dict(), status=200)


@require_GET
def campaign_metrics_view(request, campaign_id: int) -> JsonResponse:
    """Return JSON metrics for a campaign and current WhatsApp line statuses."""
    campaign = Campaign.objects.filter(pk=campaign_id).first()
    if campaign is None:
        return JsonResponse({"detail": "Campaign not found."}, status=404)

    return JsonResponse(build_campaign_metrics(campaign), status=200)


@require_GET
def lines_list_view(request) -> JsonResponse:
    """List all WhatsApp lines and their current operational state."""
    return JsonResponse({"lines": get_lines_status()}, status=200)


@require_GET
def line_messages_view(request, line_name: str) -> JsonResponse:
    """Return recent outbound and inbound messages for a given WhatsApp line."""
    line = WhatsAppLine.objects.filter(name=line_name).first()
    if line is None:
        return JsonResponse({"detail": "Line not found."}, status=404)
    return JsonResponse(get_line_messages(line), status=200)


@csrf_exempt
@require_POST
def lines_seed_view(request) -> JsonResponse:
    """Seed an initial pool of 4 active demo lines if none exist."""
    if WhatsAppLine.objects.exists():
        return JsonResponse(
            {"seeded": False, "created": 0, "lines": get_lines_status()},
            status=200,
        )

    demo_names = ["Linea-01", "Linea-02", "Linea-03", "Linea-04"]
    WhatsAppLine.objects.bulk_create(
        [WhatsAppLine(name=name, state=WhatsAppLine.State.ACTIVE) for name in demo_names]
    )
    return JsonResponse(
        {"seeded": True, "created": len(demo_names), "lines": get_lines_status()},
        status=201,
    )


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
