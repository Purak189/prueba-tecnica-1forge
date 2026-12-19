import io
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from apps.messaging.models import (
    Campaign,
    CampaignDelivery,
    Contact,
    InboundMessage,
    WhatsAppLine,
)
from apps.messaging.providers import (
    MockProvider,
    ProviderConnectionError,
    SendResult,
    WhatsAppProvider,
)
from apps.messaging.services.csv_importer import (
    import_contacts_from_csv,
    normalize_peruvian_phone,
)
from apps.messaging.services.dispatcher import dispatch_campaign
from config.logging_filters import SensitiveDataFilter

LIMA_TZ = ZoneInfo("America/Lima")


class FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> None:
        self.current += timedelta(**kwargs)


class LoggingFilterTests(TestCase):
    def test_masks_phones_and_redacts_message_body(self) -> None:
        log_filter = SensitiveDataFilter()
        record = logging.LogRecord(
            name="apps.messaging",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Sending to %s and +51 912 345 678 with message_text='Hola secreto'",
            args=("51987654321",),
            exc_info=None,
        )
        record.body = "Contenido confidencial"

        self.assertTrue(log_filter.filter(record))
        self.assertIn("51987***321", record.msg)
        self.assertIn("51912***678", record.msg)
        self.assertNotIn("51987654321", record.msg)
        self.assertNotIn("912 345 678", record.msg)
        self.assertNotIn("Hola secreto", record.msg)
        self.assertIn("message_text=[REDACTED]", record.msg)
        self.assertEqual(record.body, "[REDACTED]")


class ModelConstraintTests(TestCase):
    def test_campaign_message_text_max_180_chars(self) -> None:
        campaign = Campaign(name="Promo", message_text="x" * 181)
        with self.assertRaises(ValidationError):
            campaign.full_clean()

    def test_delivery_unique_constraint_prevents_duplicates(self) -> None:
        campaign = Campaign.objects.create(name="Promo", message_text="Hola")
        contact = Contact.objects.create(
            ruc="20123456789",
            phone="51987654321",
            company_name="Acme SAC",
        )
        CampaignDelivery.objects.create(campaign=campaign, contact=contact)
        with self.assertRaises(IntegrityError):
            CampaignDelivery.objects.create(campaign=campaign, contact=contact)

    def test_inbound_message_id_is_unique(self) -> None:
        line = WhatsAppLine.objects.create(name="L1")
        InboundMessage.objects.create(
            message_id="wamid.1",
            line=line,
            from_phone="51987654321",
            body="Info",
            classification=InboundMessage.Classification.INTERESADO,
        )
        with self.assertRaises(IntegrityError):
            InboundMessage.objects.create(
                message_id="wamid.1",
                line=line,
                from_phone="51987654321",
                body="Info",
            )


class MockProviderTests(TestCase):
    def test_normal_send_returns_200_with_unique_id(self) -> None:
        clock = FakeClock(datetime(2026, 12, 19, 10, 0, tzinfo=LIMA_TZ))
        provider = MockProvider(now_fn=clock)

        r1 = provider.send_text("L1", "51987654321", "Hola")
        r2 = provider.send_text("L1", "51987654322", "Hola")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertNotEqual(r1.message_id, r2.message_id)

    def test_timelock_463_after_8_new_chats_in_10_minutes(self) -> None:
        clock = FakeClock(datetime(2026, 12, 19, 10, 0, tzinfo=LIMA_TZ))
        provider = MockProvider(now_fn=clock)

        for i in range(8):
            res = provider.send_text("L1", f"5198765432{i}", "Hola")
            self.assertEqual(res.status_code, 200)

        res_9 = provider.send_text("L1", "51987654399", "Hola")
        self.assertEqual(res_9.status_code, 463)
        self.assertEqual(res_9.retry_after, timedelta(hours=6))

    def test_capping_475_after_25_sends_in_lima_day(self) -> None:
        clock = FakeClock(datetime(2026, 12, 19, 8, 0, tzinfo=LIMA_TZ))
        provider = MockProvider(now_fn=clock)

        for i in range(25):
            # Advance 15 minutes every 8 chats to avoid 463 timelock
            if i > 0 and i % 8 == 0:
                clock.advance(minutes=15)
            res = provider.send_text("L1", f"519876541{i:02d}", "Hola")
            self.assertEqual(res.status_code, 200)

        res_26 = provider.send_text("L1", "51987654999", "Hola")
        self.assertEqual(res_26.status_code, 475)
        expected_midnight = datetime(2026, 12, 20, 0, 0, tzinfo=LIMA_TZ)
        self.assertEqual(res_26.retry_at, expected_midnight)

    def test_no_lid_500_when_phone_ends_with_000(self) -> None:
        provider = MockProvider()
        res = provider.send_text("L1", "51987654000", "Hola")
        self.assertEqual(res.status_code, 500)
        self.assertEqual(res.error, "No LID for user")

    def test_down_line_raises_provider_connection_error(self) -> None:
        provider = MockProvider(down_lines=["L1"])
        with self.assertRaises(ProviderConnectionError):
            provider.send_text("L1", "51987654321", "Hola")


class CsvImporterTests(TestCase):
    def test_normalize_peruvian_phone_variants(self) -> None:
        self.assertEqual(normalize_peruvian_phone("987654321"), "51987654321")
        self.assertEqual(normalize_peruvian_phone("+51 987654321"), "51987654321")
        self.assertEqual(normalize_peruvian_phone("51-987-654-321"), "51987654321")
        self.assertEqual(normalize_peruvian_phone("(51) 987 654 321"), "51987654321")
        self.assertEqual(normalize_peruvian_phone("0051987654321"), "51987654321")
        self.assertIsNone(normalize_peruvian_phone("12345"))
        self.assertIsNone(normalize_peruvian_phone("51887654321"))

    def test_import_contacts_creates_valid_and_reports_discarded(self) -> None:
        csv_data = (
            "ruc,phone,company_name\n"
            "20123456789,987654321,Empresa Uno SAC\n"
            "20123456780,+51 987 654 322,Empresa Dos EIRL\n"
            "20123456781,51-987-654-321,Duplicado SAC\n"
            "20123456782,12345,Telefono Malo SRL\n"
            ",987654323,Sin RUC SA\n"
        )
        report = import_contacts_from_csv(csv_data)
        self.assertEqual(report.total_rows, 5)
        self.assertEqual(report.created, 2)
        self.assertEqual(report.discarded, 3)
        self.assertEqual(Contact.objects.count(), 2)
        self.assertTrue(Contact.objects.filter(phone="51987654321").exists())
        self.assertTrue(Contact.objects.filter(phone="51987654322").exists())


class DispatcherTests(TestCase):
    def test_lima_day_rollover_resets_budget_and_releases_restricted_line(self) -> None:
        clock = FakeClock(datetime(2026, 12, 19, 10, 0, tzinfo=LIMA_TZ))
        line = WhatsAppLine.objects.create(
            name="L1",
            state=WhatsAppLine.State.RESTRICTED,
            sent_today=20,
            budget_day=date(2026, 12, 18),
            restricted_until=datetime(2026, 12, 19, 9, 0, tzinfo=LIMA_TZ),
        )
        Contact.objects.create(
            ruc="20123456789", phone="51987654321", company_name="Acme"
        )
        campaign = Campaign.objects.create(name="C1", message_text="Hola")

        report = dispatch_campaign(
            campaign,
            provider=MockProvider(now_fn=clock),
            now_fn=clock,
            daily_max=20,
            min_interval_seconds=900,
        )
        line.refresh_from_db()
        self.assertEqual(report.sent, 1)
        self.assertEqual(line.state, WhatsAppLine.State.ACTIVE)
        self.assertIsNone(line.restricted_until)
        self.assertEqual(line.budget_day, date(2026, 12, 19))
        self.assertEqual(line.sent_today, 1)

    def test_selects_lowest_sent_today_and_respects_min_interval(self) -> None:
        clock = FakeClock(datetime(2026, 12, 19, 10, 0, tzinfo=LIMA_TZ))
        line_a = WhatsAppLine.objects.create(
            name="LA",
            sent_today=5,
            budget_day=date(2026, 12, 19),
            last_sent_at=clock() - timedelta(minutes=20),
        )
        line_b = WhatsAppLine.objects.create(
            name="LB",
            sent_today=2,
            budget_day=date(2026, 12, 19),
            last_sent_at=clock() - timedelta(minutes=20),
        )
        c1 = Contact.objects.create(
            ruc="20111111111", phone="51911111111", company_name="Uno"
        )
        c2 = Contact.objects.create(
            ruc="20222222222", phone="51922222222", company_name="Dos"
        )
        campaign = Campaign.objects.create(name="C1", message_text="Hola")

        report = dispatch_campaign(
            campaign,
            provider=MockProvider(now_fn=clock),
            now_fn=clock,
            daily_max=20,
            min_interval_seconds=900,
        )
        self.assertEqual(report.sent, 2)
        d1 = CampaignDelivery.objects.get(campaign=campaign, contact=c1)
        d2 = CampaignDelivery.objects.get(campaign=campaign, contact=c2)
        # First delivery uses LB (sent_today=2 < 5), second uses LA since LB is in cooldown
        self.assertEqual(d1.line_id, line_b.id)
        self.assertEqual(d2.line_id, line_a.id)

        # Idempotency: running again does not re-send
        report2 = dispatch_campaign(
            campaign,
            provider=MockProvider(now_fn=clock),
            now_fn=clock,
            daily_max=20,
            min_interval_seconds=900,
        )
        self.assertEqual(report2.sent, 0)
        self.assertEqual(report2.pending, 0)

    def test_circuit_breaker_handles_463_475_connection_error_and_500(self) -> None:
        class ScriptedProvider(WhatsAppProvider):
            def send_text(self, line: str, phone: str, text: str) -> SendResult:
                if line == "L_DOWN":
                    raise ProviderConnectionError("timeout")
                if line == "L_463":
                    return SendResult(status_code=463, error="Timelock")
                if line == "L_475":
                    return SendResult(status_code=475, error="Capping")
                if phone.endswith("000"):
                    return SendResult(status_code=500, error="No LID for user")
                return SendResult(status_code=200, message_id="wamid.ok")

        clock = FakeClock(datetime(2026, 12, 19, 10, 0, tzinfo=LIMA_TZ))
        l_down = WhatsAppLine.objects.create(
            name="L_DOWN", sent_today=0, budget_day=date(2026, 12, 19)
        )
        l_463 = WhatsAppLine.objects.create(
            name="L_463", sent_today=1, budget_day=date(2026, 12, 19)
        )
        l_475 = WhatsAppLine.objects.create(
            name="L_475", sent_today=2, budget_day=date(2026, 12, 19)
        )
        l_ok = WhatsAppLine.objects.create(
            name="L_OK", sent_today=3, budget_day=date(2026, 12, 19)
        )

        bad_contact = Contact.objects.create(
            ruc="20111111111", phone="51911111000", company_name="Bad LID"
        )
        good_contact = Contact.objects.create(
            ruc="20222222222", phone="51922222222", company_name="Good SAC"
        )
        campaign = Campaign.objects.create(name="CB", message_text="Test")

        report = dispatch_campaign(
            campaign,
            provider=ScriptedProvider(),
            now_fn=clock,
            daily_max=20,
            min_interval_seconds=0,
        )

        l_down.refresh_from_db()
        l_463.refresh_from_db()
        l_475.refresh_from_db()
        l_ok.refresh_from_db()
        bad_contact.refresh_from_db()

        # L_DOWN skipped without changing to RETIRED
        self.assertEqual(l_down.state, WhatsAppLine.State.ACTIVE)
        # L_463 restricted for 6 hours
        self.assertEqual(l_463.state, WhatsAppLine.State.RESTRICTED)
        self.assertEqual(l_463.restricted_until, clock() + timedelta(hours=6))
        # L_475 restricted until Lima midnight
        self.assertEqual(l_475.state, WhatsAppLine.State.RESTRICTED)
        self.assertEqual(
            l_475.restricted_until,
            datetime(2026, 12, 20, 0, 0, tzinfo=LIMA_TZ),
        )
        # 500 No LID marks contact INVALID_NO_LID and does not increment line sent_today
        self.assertEqual(bad_contact.status, Contact.Status.INVALID_NO_LID)
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.sent, 1)
        self.assertEqual(l_ok.sent_today, 4)
        self.assertTrue(
            CampaignDelivery.objects.filter(
                campaign=campaign,
                contact=good_contact,
                status=CampaignDelivery.Status.SENT,
            ).exists()
        )


class CommandAndEndpointTests(TestCase):
    def test_dispatch_endpoint_and_management_command(self) -> None:
        WhatsAppLine.objects.create(name="L1")
        Contact.objects.create(
            ruc="20123456789", phone="51987654321", company_name="Acme"
        )
        campaign = Campaign.objects.create(name="API Campaign", message_text="Hola")

        url = reverse("messaging:campaign-dispatch", args=[campaign.id])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["sent"], 1)

        not_found = self.client.post(
            reverse("messaging:campaign-dispatch", args=[99999])
        )
        self.assertEqual(not_found.status_code, 404)

        out = io.StringIO()
        call_command("dispatch_campaigns", campaign_id=campaign.id, stdout=out)
        self.assertIn(f"Campaign {campaign.id}: sent=0 failed=0 pending=0", out.getvalue())
