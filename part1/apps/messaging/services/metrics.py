from django.conf import settings
from django.db.models import Count

from apps.messaging.models import (
    Campaign,
    CampaignDelivery,
    InboundMessage,
    WhatsAppLine,
)


def get_lines_status() -> list[dict]:
    """Return current status summary for all configured WhatsApp lines."""
    return [
        {
            "name": line.name,
            "state": line.state,
            "sent_today": line.sent_today,
            "daily_max": settings.DAILY_MAX_PER_LINE,
            "last_sent_at": (
                line.last_sent_at.isoformat() if line.last_sent_at else None
            ),
            "restricted_until": (
                line.restricted_until.isoformat() if line.restricted_until else None
            ),
        }
        for line in WhatsAppLine.objects.order_by("id")
    ]


def build_campaign_metrics(campaign: Campaign) -> dict:
    """Aggregate sent count, failures by reason, inbound classifications, and line states."""
    deliveries = CampaignDelivery.objects.filter(campaign=campaign)

    sent_count = deliveries.filter(status=CampaignDelivery.Status.SENT).count()
    pending_count = deliveries.filter(status=CampaignDelivery.Status.PENDING).count()

    failed_rows = (
        deliveries.filter(status=CampaignDelivery.Status.FAILED)
        .values("failure_reason")
        .annotate(total=Count("id"))
        .order_by("-total", "failure_reason")
    )
    failed_by_reason = {
        (row["failure_reason"] or "Unknown"): row["total"] for row in failed_rows
    }

    campaign_phones = deliveries.values_list("contact__phone", flat=True)
    inbound_counts = {
        choice: 0 for choice, _ in InboundMessage.Classification.choices
    }
    inbound_rows = (
        InboundMessage.objects.filter(from_phone__in=campaign_phones)
        .values("classification")
        .annotate(total=Count("id"))
    )
    for row in inbound_rows:
        inbound_counts[row["classification"]] = row["total"]

    return {
        "campaign_id": campaign.id,
        "campaign_name": campaign.name,
        "sent": sent_count,
        "pending": pending_count,
        "failed_by_reason": failed_by_reason,
        "responses_by_type": inbound_counts,
        "lines": get_lines_status(),
    }
