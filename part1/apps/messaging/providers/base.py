from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta


class ProviderConnectionError(Exception):
    """Raised when the WhatsApp provider cannot reach the requested line."""


@dataclass(frozen=True, slots=True)
class SendResult:
    """Normalized outcome of a provider send_text call."""

    status_code: int
    message_id: str | None = None
    error: str | None = None
    retry_after: timedelta | None = None
    retry_at: datetime | None = None

    @property
    def is_success(self) -> bool:
        return self.status_code == 200


class WhatsAppProvider(ABC):
    """Abstract interface for WhatsApp messaging providers."""

    @abstractmethod
    def send_text(self, line: str, phone: str, text: str) -> SendResult:
        """Send a plain text message from `line` to `phone`."""
