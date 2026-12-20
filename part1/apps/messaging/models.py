from datetime import date
from zoneinfo import ZoneInfo

from django.core.validators import MaxLengthValidator, RegexValidator
from django.db import models
from django.utils import timezone

LIMA_TZ = ZoneInfo("America/Lima")


def lima_today() -> date:
    """Return the current calendar date in America/Lima timezone."""
    return timezone.now().astimezone(LIMA_TZ).date()


class WhatsAppLine(models.Model):
    """Represents a WhatsApp sender line with daily budget and circuit-breaker state."""

    class State(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        RESTRICTED = "RESTRICTED", "Restricted"
        RETIRED = "RETIRED", "Retired"

    name = models.CharField(max_length=100, unique=True)
    state = models.CharField(
        max_length=16,
        choices=State.choices,
        default=State.ACTIVE,
        db_index=True,
    )
    sent_today = models.PositiveIntegerField(default=0)
    budget_day = models.DateField(default=lima_today)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    restricted_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["sent_today", "id"]
        indexes = [
            models.Index(fields=["state", "sent_today"], name="idx_line_state_sent"),
            models.Index(fields=["state", "restricted_until"], name="idx_line_restricted"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.state})"


class Contact(models.Model):
    """Recipient company contact with normalized Peruvian mobile phone."""

    class Status(models.TextChoices):
        VALID = "VALID", "Valid"
        INVALID_NO_LID = "INVALID_NO_LID", "Invalid (No LID)"
        OPTED_OUT = "OPTED_OUT", "Opted Out"

    ruc = models.CharField(max_length=11, db_index=True)
    phone = models.CharField(
        max_length=15,
        unique=True,
        validators=[
            RegexValidator(
                regex=r"^519\d{8}$",
                message="El teléfono debe estar normalizado en formato 51XXXXXXXXX.",
            )
        ],
    )
    company_name = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.VALID,
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["status", "created_at"], name="idx_contact_status_created"),
        ]

    def __str__(self) -> str:
        return f"{self.company_name} ({self.ruc})"


class Campaign(models.Model):
    """WhatsApp outreach campaign with strict 180-character message limit."""

    name = models.CharField(max_length=255)
    message_text = models.CharField(
        max_length=180,
        validators=[MaxLengthValidator(180)],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]

    def __str__(self) -> str:
        return self.name


class CampaignDelivery(models.Model):
    """Tracks per-contact delivery state for a campaign with idempotency guarantee."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"

    campaign = models.ForeignKey(
        Campaign,
        on_delete=models.CASCADE,
        related_name="deliveries",
    )
    contact = models.ForeignKey(
        Contact,
        on_delete=models.CASCADE,
        related_name="deliveries",
    )
    line = models.ForeignKey(
        WhatsAppLine,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="deliveries",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    failure_reason = models.CharField(max_length=255, blank=True, default="")
    provider_message_id = models.CharField(max_length=128, blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "contact"],
                name="uq_delivery_campaign_contact",
            ),
        ]
        indexes = [
            models.Index(fields=["campaign", "status"], name="idx_delivery_campaign_status"),
        ]

    def __str__(self) -> str:
        return f"Campaign {self.campaign_id} -> Contact {self.contact_id} ({self.status})"


class InboundMessage(models.Model):
    """Inbound WhatsApp message stored idempotently by provider message_id."""

    class Classification(models.TextChoices):
        AUTO_REPLY = "AUTO_REPLY", "Auto Reply"
        OPT_OUT = "OPT_OUT", "Opt Out"
        INTERESADO = "INTERESADO", "Interesado"
        OTRO = "OTRO", "Otro"

    message_id = models.CharField(max_length=128, unique=True)
    line = models.ForeignKey(
        WhatsAppLine,
        on_delete=models.PROTECT,
        related_name="inbound_messages",
    )
    from_phone = models.CharField(max_length=15, db_index=True)
    body = models.TextField()
    classification = models.CharField(
        max_length=20,
        choices=Classification.choices,
        default=Classification.OTRO,
        db_index=True,
    )
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-received_at"]
        indexes = [
            models.Index(fields=["line", "received_at"], name="idx_inbound_line_received"),
        ]

    def __str__(self) -> str:
        return f"Inbound {self.message_id} ({self.classification})"
