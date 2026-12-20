from django.conf import settings
from django.db.models import Count
from django.utils import timezone

from apps.messaging.models import (
    Campaign,
    CampaignDelivery,
    InboundMessage,
    WhatsAppLine,
)
from config.logging_filters import mask_phone


def get_lines_status() -> list[dict]:
    """Return current status, cooldown, and per-line inbound/outbound metrics."""
    now = timezone.now()
    min_interval = settings.MIN_INTERVAL_SECONDS

    sent_counts = dict(
        CampaignDelivery.objects.filter(
            status=CampaignDelivery.Status.SENT,
            line__isnull=False,
        )
        .values("line_id")
        .annotate(total=Count("id"))
        .values_list("line_id", "total")
    )

    inbound_rows = (
        InboundMessage.objects.values("line_id", "classification")
        .annotate(total=Count("id"))
    )
    inbound_map: dict[int, dict[str, int]] = {}
    for row in inbound_rows:
        lid = row["line_id"]
        if lid not in inbound_map:
            inbound_map[lid] = {
                choice: 0 for choice, _ in InboundMessage.Classification.choices
            }
        inbound_map[lid][row["classification"]] = row["total"]

    result = []
    for line in WhatsAppLine.objects.order_by("id"):
        cooldown_remaining = 0
        if line.last_sent_at is not None and line.state == WhatsAppLine.State.ACTIVE:
            elapsed = (now - line.last_sent_at).total_seconds()
            cooldown_remaining = max(0, int(min_interval - elapsed))

        total_sent = sent_counts.get(line.id, 0)
        by_type = inbound_map.get(
            line.id,
            {choice: 0 for choice, _ in InboundMessage.Classification.choices},
        )
        total_inbound = sum(by_type.values())
        auto_reply_rate = (
            round((by_type["AUTO_REPLY"] / total_sent) * 100, 1)
            if total_sent > 0
            else 0.0
        )

        result.append(
            {
                "id": line.id,
                "name": line.name,
                "state": line.state,
                "sent_today": line.sent_today,
                "daily_max": settings.DAILY_MAX_PER_LINE,
                "min_interval_seconds": min_interval,
                "cooldown_remaining_seconds": cooldown_remaining,
                "total_sent": total_sent,
                "total_inbound": total_inbound,
                "inbound_by_type": by_type,
                "auto_reply_rate": auto_reply_rate,
                "last_sent_at": (
                    line.last_sent_at.isoformat() if line.last_sent_at else None
                ),
                "restricted_until": (
                    line.restricted_until.isoformat() if line.restricted_until else None
                ),
            }
        )
    return result


def get_line_messages(line: WhatsAppLine, limit: int = 25) -> dict:
    """Return recent outbound deliveries and inbound messages for a WhatsApp line."""
    outbound = [
        {
            "id": d.id,
            "campaign_name": d.campaign.name,
            "to": mask_phone(d.contact.phone),
            "status": d.status,
            "failure_reason": d.failure_reason,
            "sent_at": d.sent_at.isoformat() if d.sent_at else None,
        }
        for d in CampaignDelivery.objects.select_related("campaign", "contact")
        .filter(line=line)
        .order_by("-sent_at", "-id")[:limit]
    ]

    inbound = [
        {
            "id": m.id,
            "message_id": m.message_id,
            "from": mask_phone(m.from_phone),
            "body": m.body,
            "classification": m.classification,
            "received_at": m.received_at.isoformat(),
        }
        for m in InboundMessage.objects.filter(line=line).order_by("-received_at", "-id")[:limit]
    ]

    return {
        "line": line.name,
        "outbound": outbound,
        "inbound": inbound,
    }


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
