import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.messaging.models import Campaign, CampaignDelivery, Contact, WhatsAppLine
from apps.messaging.providers import (
    MockProvider,
    ProviderConnectionError,
    WhatsAppProvider,
)

logger = logging.getLogger(__name__)

LIMA_TZ = ZoneInfo("America/Lima")


@dataclass(slots=True)
class DispatchReport:
    """Summary of a campaign dispatch cycle."""

    campaign_id: int
    sent: int = 0
    failed: int = 0
    pending: int = 0
    restricted_lines: int = 0
    connection_errors: int = 0
    message: str = ""

    def to_dict(self) -> dict:
        return {
            "campaign_id": self.campaign_id,
            "sent": self.sent,
            "failed": self.failed,
            "pending": self.pending,
            "restricted_lines": self.restricted_lines,
            "connection_errors": self.connection_errors,
            "message": self.message,
        }


def _lima_midnight_after(now_utc: datetime) -> datetime:
    """Return the next midnight in America/Lima as a timezone-aware datetime."""
    now_lima = now_utc.astimezone(LIMA_TZ)
    next_day = now_lima.date() + timedelta(days=1)
    return datetime.combine(next_day, time.min, tzinfo=LIMA_TZ)


def refresh_line_budgets_and_restrictions(now_utc: datetime) -> None:
    """Release expired RESTRICTED lines and reset daily budgets on Lima day change."""
    today_lima = now_utc.astimezone(LIMA_TZ).date()

    # Release RESTRICTED lines whose timelock/capping window has expired
    WhatsAppLine.objects.filter(
        state=WhatsAppLine.State.RESTRICTED,
        restricted_until__isnull=False,
        restricted_until__lte=now_utc,
    ).update(
        state=WhatsAppLine.State.ACTIVE,
        restricted_until=None,
    )

    # Reset daily counter whenever the Lima calendar day has rolled over
    WhatsAppLine.objects.exclude(budget_day=today_lima).update(
        sent_today=0,
        budget_day=today_lima,
    )


def select_eligible_line(
    now_utc: datetime,
    daily_max: int,
    min_interval_seconds: int,
    excluded_line_ids: set[int] | None = None,
) -> WhatsAppLine | None:
    """Pick the ACTIVE line with lowest sent_today meeting quota and interval rules."""
    excluded = excluded_line_ids or set()
    candidates = (
        WhatsAppLine.objects.filter(
            state=WhatsAppLine.State.ACTIVE,
            sent_today__lt=daily_max,
        )
        .exclude(id__in=excluded)
        .order_by("sent_today", "last_sent_at", "id")
    )

    for line in candidates:
        if line.last_sent_at is None:
            return line
        elapsed = (now_utc - line.last_sent_at).total_seconds()
        if elapsed >= min_interval_seconds:
            return line

    return None


def ensure_campaign_deliveries(campaign: Campaign) -> None:
    """Create PENDING delivery records for all VALID contacts not yet queued."""
    valid_contact_ids = Contact.objects.filter(
        status=Contact.Status.VALID
    ).values_list("id", flat=True)
    existing_contact_ids = set(
        CampaignDelivery.objects.filter(campaign=campaign).values_list(
            "contact_id", flat=True
        )
    )
    deliveries = [
        CampaignDelivery(
            campaign=campaign,
            contact_id=contact_id,
            status=CampaignDelivery.Status.PENDING,
        )
        for contact_id in valid_contact_ids
        if contact_id not in existing_contact_ids
    ]
    if deliveries:
        CampaignDelivery.objects.bulk_create(deliveries, ignore_conflicts=True)


def dispatch_campaign(
    campaign: Campaign,
    provider: WhatsAppProvider | None = None,
    now_fn: Callable[[], datetime] = timezone.now,
    daily_max: int | None = None,
    min_interval_seconds: int | None = None,
) -> DispatchReport:
    """Dispatch pending deliveries for a campaign using circuit-breaker line rotation."""
    active_provider = provider or MockProvider(now_fn=now_fn)
    max_per_line = (
        daily_max if daily_max is not None else settings.DAILY_MAX_PER_LINE
    )
    min_interval = (
        min_interval_seconds
        if min_interval_seconds is not None
        else settings.MIN_INTERVAL_SECONDS
    )

    ensure_campaign_deliveries(campaign)

    report = DispatchReport(campaign_id=campaign.id)
    skipped_line_ids: set[int] = set()

    pending_deliveries = list(
        CampaignDelivery.objects.select_related("contact")
        .filter(
            campaign=campaign,
            status=CampaignDelivery.Status.PENDING,
            contact__status=Contact.Status.VALID,
        )
        .order_by("id")
    )

    for delivery in pending_deliveries:
        dispatched_or_terminal = False

        while not dispatched_or_terminal:
            now_utc = now_fn()
            refresh_line_budgets_and_restrictions(now_utc)

            line = select_eligible_line(
                now_utc=now_utc,
                daily_max=max_per_line,
                min_interval_seconds=min_interval,
                excluded_line_ids=skipped_line_ids,
            )
            if line is None:
                break

            try:
                result = active_provider.send_text(
                    line=line.name,
                    phone=delivery.contact.phone,
                    text=campaign.message_text,
                )
            except ProviderConnectionError as exc:
                logger.warning(
                    "Provider connection error on line %s: %s",
                    line.name,
                    exc,
                )
                skipped_line_ids.add(line.id)
                report.connection_errors += 1
                continue

            if result.status_code == 200:
                with transaction.atomic():
                    delivery.status = CampaignDelivery.Status.SENT
                    delivery.line = line
                    delivery.provider_message_id = result.message_id or ""
                    delivery.failure_reason = ""
                    delivery.sent_at = now_utc
                    delivery.save(
                        update_fields=[
                            "status",
                            "line",
                            "provider_message_id",
                            "failure_reason",
                            "sent_at",
                        ]
                    )
                    line.sent_today += 1
                    line.last_sent_at = now_utc
                    line.save(update_fields=["sent_today", "last_sent_at"])

                logger.info(
                    "Dispatched campaign=%d delivery=%d to=%s via line=%s",
                    campaign.id,
                    delivery.id,
                    delivery.contact.phone,
                    line.name,
                )
                report.sent += 1
                dispatched_or_terminal = True

            elif result.status_code == 463:
                line.state = WhatsAppLine.State.RESTRICTED
                line.restricted_until = now_utc + timedelta(hours=6)
                line.save(update_fields=["state", "restricted_until"])
                logger.warning(
                    "Line %s restricted (463 timelock) until %s",
                    line.name,
                    line.restricted_until.isoformat(),
                )
                report.restricted_lines += 1

            elif result.status_code == 475:
                line.state = WhatsAppLine.State.RESTRICTED
                line.restricted_until = _lima_midnight_after(now_utc)
                line.save(update_fields=["state", "restricted_until"])
                logger.warning(
                    "Line %s restricted (475 capping) until %s",
                    line.name,
                    line.restricted_until.isoformat(),
                )
                report.restricted_lines += 1

            elif result.status_code == 500:
                with transaction.atomic():
                    delivery.contact.status = Contact.Status.INVALID_NO_LID
                    delivery.contact.save(update_fields=["status"])

                    delivery.status = CampaignDelivery.Status.FAILED
                    delivery.line = line
                    delivery.failure_reason = result.error or "No LID for user"
                    delivery.save(
                        update_fields=["status", "line", "failure_reason"]
                    )

                logger.info(
                    "Marked contact=%s as INVALID_NO_LID on delivery=%d",
                    delivery.contact.phone,
                    delivery.id,
                )
                report.failed += 1
                dispatched_or_terminal = True

            else:
                delivery.status = CampaignDelivery.Status.FAILED
                delivery.line = line
                delivery.failure_reason = (
                    result.error or f"Provider error {result.status_code}"
                )
                delivery.save(update_fields=["status", "line", "failure_reason"])
                report.failed += 1
                dispatched_or_terminal = True

        if not dispatched_or_terminal:
            # No eligible line remained for this and subsequent deliveries
            break

    report.pending = CampaignDelivery.objects.filter(
        campaign=campaign,
        status=CampaignDelivery.Status.PENDING,
    ).count()

    if report.pending > 0 and report.sent == 0 and report.failed == 0:
        report.message = _explain_no_eligible_line(
            now_fn(), max_per_line, min_interval, skipped_line_ids
        )
    elif report.pending > 0:
        report.message = (
            f"Ciclo completado parcialmente ({report.pending} pendientes por cupo o intervalo mínimo)."
        )
    else:
        report.message = "Todos los contactos elegibles fueron procesados."

    return report


def _explain_no_eligible_line(
    now_utc: datetime,
    daily_max: int,
    min_interval_seconds: int,
    skipped_line_ids: set[int],
) -> str:
    active_lines = list(
        WhatsAppLine.objects.filter(state=WhatsAppLine.State.ACTIVE).exclude(
            id__in=skipped_line_ids
        )
    )
    if not active_lines:
        return "No hay líneas ACTIVE disponibles. Inicializa líneas o espera a que expire una restricción."

    under_quota = [line for line in active_lines if line.sent_today < daily_max]
    if not under_quota:
        return f"Todas las líneas activas alcanzaron el cupo diario ({daily_max} envíos)."

    waits = [
        max(0, int(min_interval_seconds - (now_utc - line.last_sent_at).total_seconds()))
        for line in under_quota
        if line.last_sent_at is not None
    ]
    min_wait = min(waits) if waits else min_interval_seconds
    return f"Líneas en cooldown (MIN_INTERVAL={min_interval_seconds}s). Próxima línea disponible en ~{min_wait}s."
