import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.messaging.models import (
    CampaignDelivery,
    Contact,
    InboundMessage,
    WhatsAppLine,
)
from apps.messaging.services.csv_importer import normalize_peruvian_phone

logger = logging.getLogger(__name__)

AUTO_REPLY_WINDOW_SECONDS = 10

_OPT_OUT_PATTERNS = (
    r"\bbaja\b",
    r"\bstop\b",
    r"\bno me escriban\b",
    r"\bcancelar\b",
    r"\bno contactar\b",
)

_AUTO_REPLY_PATTERNS = (
    r"\bhorario de atencion\b",
    r"\bgracias por escribir\b",
    r"\ben breve te atenderemos\b",
    r"\bmensaje automatico\b",
    r"\brespu?esta automatica\b",
    r"\bfuera de horario\b",
)

_INTERESADO_PATTERNS = (
    r"\bsi\b",
    r"\binfo\b",
    r"\binformacion\b",
    r"\bprecio\b",
    r"\bcotizacion\b",
    r"\bme interesa\b",
    r"\bllamame\b",
)


def _normalize_text(text: str) -> str:
    """Lowercase and strip diacritics for accent-insensitive keyword matching."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped.lower()).strip()


def _matches_any(normalized_text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, normalized_text) for pattern in patterns)


def classify_inbound_message(
    body: str,
    contact: Contact | None,
    received_at: datetime,
) -> str:
    """Classify an inbound message into OPT_OUT, AUTO_REPLY, INTERESADO, or OTRO."""
    normalized = _normalize_text(body)

    if _matches_any(normalized, _OPT_OUT_PATTERNS):
        return InboundMessage.Classification.OPT_OUT

    if _matches_any(normalized, _AUTO_REPLY_PATTERNS):
        return InboundMessage.Classification.AUTO_REPLY

    if contact is not None:
        last_delivery = (
            CampaignDelivery.objects.filter(
                contact=contact,
                status=CampaignDelivery.Status.SENT,
                sent_at__isnull=False,
            )
            .order_by("-sent_at")
            .first()
        )
        if last_delivery is not None and last_delivery.sent_at is not None:
            delta_seconds = (received_at - last_delivery.sent_at).total_seconds()
            if 0 <= delta_seconds < AUTO_REPLY_WINDOW_SECONDS:
                return InboundMessage.Classification.AUTO_REPLY

    if _matches_any(normalized, _INTERESADO_PATTERNS):
        return InboundMessage.Classification.INTERESADO

    return InboundMessage.Classification.OTRO


@dataclass(frozen=True, slots=True)
class InboundProcessResult:
    """Outcome of processing an inbound webhook event."""

    message_id: str
    classification: str
    duplicate: bool = False

    def to_dict(self) -> dict:
        return {
            "message_id": self.message_id,
            "classification": self.classification,
            "duplicate": self.duplicate,
        }


def process_inbound_webhook(
    message_id: str,
    line_name: str,
    from_phone: str,
    body: str,
    received_at: datetime | None = None,
) -> InboundProcessResult:
    """Store and classify an inbound message idempotently.

    If `message_id` already exists, returns immediately without side effects.
    On `OPT_OUT`, permanently marks the contact as `OPTED_OUT` and cancels pending
    deliveries. On `AUTO_REPLY`, records the message without triggering any reply.
    """
    existing = InboundMessage.objects.filter(message_id=message_id).first()
    if existing is not None:
        logger.info("Duplicate inbound webhook ignored: message_id=%s", message_id)
        return InboundProcessResult(
            message_id=existing.message_id,
            classification=existing.classification,
            duplicate=True,
        )

    event_time = received_at or timezone.now()
    normalized_phone = normalize_peruvian_phone(from_phone) or re.sub(
        r"\D", "", from_phone
    )
    line = WhatsAppLine.objects.filter(name=line_name).first()
    if line is None:
        raise ValueError(f"Línea desconocida: {line_name}")

    contact = Contact.objects.filter(phone=normalized_phone).first()
    classification = classify_inbound_message(
        body=body,
        contact=contact,
        received_at=event_time,
    )

    try:
        with transaction.atomic():
            inbound = InboundMessage.objects.create(
                message_id=message_id,
                line=line,
                from_phone=normalized_phone,
                body=body,
                classification=classification,
                received_at=event_time,
            )

            if (
                classification == InboundMessage.Classification.OPT_OUT
                and contact is not None
            ):
                contact.status = Contact.Status.OPTED_OUT
                contact.save(update_fields=["status"])
                CampaignDelivery.objects.filter(
                    contact=contact,
                    status=CampaignDelivery.Status.PENDING,
                ).update(
                    status=CampaignDelivery.Status.FAILED,
                    failure_reason="Contact opted out",
                )
    except IntegrityError:
        existing = InboundMessage.objects.get(message_id=message_id)
        return InboundProcessResult(
            message_id=existing.message_id,
            classification=existing.classification,
            duplicate=True,
        )

    logger.info(
        "Inbound processed: message_id=%s from=%s classification=%s",
        inbound.message_id,
        normalized_phone,
        classification,
    )
    return InboundProcessResult(
        message_id=inbound.message_id,
        classification=inbound.classification,
        duplicate=False,
    )
