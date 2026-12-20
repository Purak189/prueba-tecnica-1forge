import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
PART1_DIR = ROOT_DIR / "part1"
PART2_DIR = ROOT_DIR / "part2"
for p in (str(PART1_DIR), str(PART2_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from apps.messaging.providers.mock import MockProvider  # noqa: E402

TARGET = os.getenv("TARGET_MODULE", "fixed").strip().lower()
if TARGET == "buggy":
    import dispatch_buggy as mod
else:
    import dispatch_fixed as mod

LIMA_TZ = ZoneInfo("America/Lima")


class FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current


class ScriptedProvider:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls = []

    def send_text(self, line, phone, text):
        self.calls.append((line, phone, text))
        return self.handler(line, phone, text)


def test_pick_line_filters_states_and_returns_none_when_empty() -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=LIMA_TZ)
    restricted = mod.Line("L_RES", state="RESTRICTED")
    restricted.restricted_until = now + timedelta(hours=2)
    retired = mod.Line("L_RET", state="RETIRED")

    assert mod.pick_line([restricted, retired]) is None


def test_pick_line_reactivates_expired_restricted_and_resets_yesterday() -> None:
    yesterday = date(2026, 12, 19)

    l1 = mod.Line("L1", state="RESTRICTED")
    l1.restricted_until = datetime(2026, 12, 20, 6, 0, tzinfo=LIMA_TZ)
    l1.sent_today = 20
    l1.budget_day = yesterday

    l2 = mod.Line("L2", state="ACTIVE")
    l2.sent_today = 5
    l2.budget_day = date(2026, 12, 20)

    chosen = mod.pick_line([l1, l2])
    assert chosen is l1
    assert l1.state == "ACTIVE"
    assert l1.sent_today == 0


def test_can_send_updates_budget_day_enforces_20_limit_and_total_seconds() -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=LIMA_TZ)
    line = mod.Line("L1")
    line.budget_day = date(2026, 12, 19)
    line.sent_today = 20
    # 1 day and 5 minutes ago -> .seconds would be 300 (< 900), .total_seconds() is 86700
    line.last_sent_at = now - timedelta(days=1, minutes=5)

    assert mod.can_send(line, now) is True
    assert line.budget_day == date(2026, 12, 20)
    assert line.sent_today == 0

    # At exact DAILY_MAX (20), must return False (cannot send 21st)
    line.sent_today = mod.DAILY_MAX
    line.last_sent_at = now - timedelta(minutes=30)
    assert mod.can_send(line, now) is False


def test_normalize_peruvian_formats_and_invalid() -> None:
    assert mod.normalize("987654321") == "51987654321"
    assert mod.normalize("+51 987 654 321") == "51987654321"
    assert mod.normalize("51-987-654-321") == "51987654321"
    assert mod.normalize("12345") is None


def test_run_campaign_dedup_pii_logs_and_already_sent(caplog) -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=LIMA_TZ)
    clock = FakeClock(now)
    provider = MockProvider(now_fn=clock)
    line = mod.Line("L1")
    already_sent = set()

    with caplog.at_level(logging.INFO, logger="dispatch"):
        mod.run_campaign(
            ["987654321", "+51 987 654 321"],
            [line],
            provider,
            already_sent,
            now=now,
        )

    assert "51987654321" in already_sent
    assert line.sent_today == 1
    assert "51987654321" not in caplog.text
    assert mod.MESSAGE not in caplog.text
    assert "51987***321" in caplog.text


def test_run_campaign_circuit_breakers_with_mock_and_scripted_provider() -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=LIMA_TZ)

    def handler(line_name, phone, text):
        if line_name == "L_463":
            return mod.SendResult(463, error="Timelock")
        if line_name == "L_475":
            return mod.SendResult(475, error="Capping")
        if line_name == "L_DOWN":
            raise ConnectionError("network timeout")
        if phone.endswith("000"):
            return mod.SendResult(500, error="No LID for user")
        return mod.SendResult(200, message_id="ok-1")

    l_down = mod.Line("L_DOWN")
    l_463 = mod.Line("L_463")
    l_475 = mod.Line("L_475")
    l_ok = mod.Line("L_OK")

    already_sent = set()
    mod.run_campaign(
        ["51911111000", "51922222222"],
        [l_down, l_463, l_475, l_ok],
        ScriptedProvider(handler),
        already_sent,
        now=now,
    )

    assert l_down.state == "ACTIVE"
    assert l_463.state == "RESTRICTED"
    assert l_463.restricted_until == now + timedelta(hours=6)
    assert l_475.state == "RESTRICTED"
    assert l_475.restricted_until == datetime(2026, 12, 21, 0, 0, tzinfo=LIMA_TZ)
    # Only the 200 send increments sent_today (500 No LID does not penalize l_ok)
    assert l_ok.sent_today == 1
    assert "51922222222" in already_sent
    assert "51911111000" not in already_sent


def test_handle_inbound_no_bot_loop_idempotent_and_opt_out() -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=LIMA_TZ)
    provider = ScriptedProvider(lambda *a: mod.SendResult(200, "reply-1"))
    seen_ids = set()
    opted_out = set()
    last_sent = {"51987654321": now - timedelta(seconds=4)}

    # 1. AUTO_REPLY (<10s or pattern) must NEVER trigger outbound reply
    kwargs = (
        {}
        if TARGET == "buggy"
        else {
            "seen_ids": seen_ids,
            "opted_out": opted_out,
            "last_sent_by_phone": last_sent,
        }
    )
    res_auto = mod.handle_inbound(
        {
            "message_id": "m-auto-1",
            "line": "L1",
            "from": "51987654321",
            "body": "Gracias por escribir, horario de atención",
            "timestamp": now,
        },
        provider,
        **kwargs,
    )
    assert res_auto == "AUTO_REPLY"
    assert len(provider.calls) == 0

    # 2. Idempotency: same message_id does not reprocess
    res_dup = mod.handle_inbound(
        {
            "message_id": "m-auto-1",
            "line": "L1",
            "from": "51987654321",
            "body": "Gracias por escribir, horario de atención",
            "timestamp": now,
        },
        provider,
        **kwargs,
    )
    assert res_dup == "DUPLICATE"

    # 3. OPT_OUT persists normalized phone
    res_opt = mod.handle_inbound(
        {
            "message_id": "m-opt-1",
            "line": "L1",
            "from": "+51 987 654 321",
            "body": "Por favor no me escriban más",
            "timestamp": now + timedelta(minutes=2),
        },
        provider,
        **kwargs,
    )
    assert res_opt == "OPT_OUT"
    assert "51987654321" in opted_out

    # 4. INTERESADO & OTRO classification
    res_int = mod.handle_inbound(
        {
            "message_id": "m-int-1",
            "line": "L1",
            "from": "51911111111",
            "body": "Sí, me interesa cotización",
            "timestamp": now + timedelta(minutes=3),
        },
        provider,
        **kwargs,
    )
    assert res_int == "INTERESADO"

    res_other = mod.handle_inbound(
        {
            "message_id": "m-oth-1",
            "line": "L1",
            "from": "51911111111",
            "body": "Ok",
            "timestamp": now + timedelta(minutes=4),
        },
        provider,
        **kwargs,
    )
    assert res_other == "OTRO"
