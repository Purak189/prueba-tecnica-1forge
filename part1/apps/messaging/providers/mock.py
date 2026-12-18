from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.utils import timezone

from .base import ProviderConnectionError, SendResult, WhatsAppProvider

LIMA_TZ = ZoneInfo("America/Lima")


class MockProvider(WhatsAppProvider):
    """In-memory WhatsApp provider simulator for testing resilience & circuit breakers."""

    TIMELOCK_MAX_NEW_CHATS = 8
    TIMELOCK_WINDOW = timedelta(minutes=10)
    TIMELOCK_RETRY_AFTER = timedelta(hours=6)
    DAILY_CAPPING_MAX = 25

    def __init__(
        self,
        down_lines: Iterable[str] = (),
        now_fn: Callable[[], datetime] = timezone.now,
    ) -> None:
        self.down_lines: set[str] = set(down_lines)
        self._now_fn = now_fn
        # Tracks (timestamp, phone) for recent sends per line
        self._recent_sends: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
        # Tracks total successful sends per (line, lima_date)
        self._daily_counts: dict[tuple[str, date], int] = defaultdict(int)

    def mark_line_down(self, line: str) -> None:
        self.down_lines.add(line)

    def mark_line_up(self, line: str) -> None:
        self.down_lines.discard(line)

    def send_text(self, line: str, phone: str, text: str) -> SendResult:
        if line in self.down_lines:
            raise ProviderConnectionError(f"Line '{line}' is currently unreachable.")

        if phone.endswith("000"):
            return SendResult(status_code=500, error="No LID for user")

        now_utc = self._now_fn()
        now_lima = now_utc.astimezone(LIMA_TZ)
        today_lima = now_lima.date()

        # 475: more than 25 sends in the current Lima day -> capping until Lima midnight
        if self._daily_counts[(line, today_lima)] >= self.DAILY_CAPPING_MAX:
            midnight_lima = datetime.combine(
                today_lima + timedelta(days=1),
                time.min,
                tzinfo=LIMA_TZ,
            )
            return SendResult(
                status_code=475,
                error="Daily capping limit exceeded",
                retry_after=midnight_lima - now_lima,
                retry_at=midnight_lima,
            )

        # 463: more than 8 new chats in the last 10 minutes -> timelock for 6 hours
        window_start = now_utc - self.TIMELOCK_WINDOW
        recent = [
            (ts, p) for ts, p in self._recent_sends[line] if ts >= window_start
        ]
        self._recent_sends[line] = recent
        recent_phones = {p for _, p in recent}
        if phone not in recent_phones and len(recent_phones) >= self.TIMELOCK_MAX_NEW_CHATS:
            return SendResult(
                status_code=463,
                error="Timelock: too many new chats in 10 minutes",
                retry_after=self.TIMELOCK_RETRY_AFTER,
                retry_at=now_utc + self.TIMELOCK_RETRY_AFTER,
            )

        self._daily_counts[(line, today_lima)] += 1
        self._recent_sends[line].append((now_utc, phone))

        return SendResult(
            status_code=200,
            message_id=f"mock-{uuid4().hex}",
        )
