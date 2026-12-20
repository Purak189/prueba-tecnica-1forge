import io
import logging
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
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


class InboundWebhookAndMetricsTests(TestCase):
    def setUp(self) -> None:
        self.line = WhatsAppLine.objects.create(name="L1")
        self.contact = Contact.objects.create(
            ruc="20123456789",
            phone="51987654321",
            company_name="Acme SAC",
        )
        self.campaign = Campaign.objects.create(name="Campaña Q4", message_text="Hola")
        self.sent_at = datetime(2026, 12, 19, 14, 0, 0, tzinfo=LIMA_TZ)
        CampaignDelivery.objects.create(
            campaign=self.campaign,
            contact=self.contact,
            line=self.line,
            status=CampaignDelivery.Status.SENT,
            provider_message_id="wamid.sent.1",
            sent_at=self.sent_at,
        )

    def test_webhook_idempotency_and_opt_out_suppression(self) -> None:
        url = reverse("messaging:inbound-webhook")
        payload = {
            "message_id": "inb-001",
            "line": "L1",
            "from": "+51 987 654 321",
            "body": "Por favor dar de baja, no me escriban",
            "timestamp": (self.sent_at + timedelta(minutes=2)).isoformat(),
        }
        r1 = self.client.post(url, data=payload, content_type="application/json")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["classification"], InboundMessage.Classification.OPT_OUT)
        self.assertFalse(r1.json()["duplicate"])

        # Duplicate webhook with same message_id returns 200 without duplicating
        r2 = self.client.post(url, data=payload, content_type="application/json")
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["duplicate"])
        self.assertEqual(InboundMessage.objects.filter(message_id="inb-001").count(), 1)

        self.contact.refresh_from_db()
        self.assertEqual(self.contact.status, Contact.Status.OPTED_OUT)

        # Future campaign skips OPTED_OUT contacts permanently
        campaign2 = Campaign.objects.create(name="Campaña 2", message_text="Nueva")
        report = dispatch_campaign(campaign2, provider=MockProvider())
        self.assertEqual(report.sent, 0)
        self.assertEqual(CampaignDelivery.objects.filter(campaign=campaign2).count(), 0)

    def test_auto_reply_detection_by_time_and_pattern_without_reply_loop(self) -> None:
        url = reverse("messaging:inbound-webhook")

        # (a) Reply within < 10 seconds -> AUTO_REPLY
        fast_payload = {
            "message_id": "inb-fast",
            "line": "L1",
            "from": "51987654321",
            "body": "Hola",
            "timestamp": (self.sent_at + timedelta(seconds=5)).isoformat(),
        }
        r_fast = self.client.post(url, data=fast_payload, content_type="application/json")
        self.assertEqual(r_fast.status_code, 200)
        self.assertEqual(
            r_fast.json()["classification"], InboundMessage.Classification.AUTO_REPLY
        )

        # (b) Typical auto-reply pattern after > 10s -> AUTO_REPLY
        pattern_payload = {
            "message_id": "inb-pattern",
            "line": "L1",
            "from": "51987654321",
            "body": "Gracias por escribir, nuestro horario de atención es de 9 a 6.",
            "timestamp": (self.sent_at + timedelta(minutes=5)).isoformat(),
        }
        r_pattern = self.client.post(
            url, data=pattern_payload, content_type="application/json"
        )
        self.assertEqual(r_pattern.status_code, 200)
        self.assertEqual(
            r_pattern.json()["classification"], InboundMessage.Classification.AUTO_REPLY
        )
        # No outbound reply deliveries were created by inbound processing
        self.assertEqual(CampaignDelivery.objects.count(), 1)

    def test_interesado_otro_metrics_and_dashboard(self) -> None:
        url = reverse("messaging:inbound-webhook")
        r_int = self.client.post(
            url,
            data={
                "message_id": "inb-int",
                "line": "L1",
                "from": "51987654321",
                "body": "Sí, me interesa recibir cotización",
                "timestamp": (self.sent_at + timedelta(minutes=3)).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(
            r_int.json()["classification"], InboundMessage.Classification.INTERESADO
        )

        r_other = self.client.post(
            url,
            data={
                "message_id": "inb-other",
                "line": "L1",
                "from": "51987654321",
                "body": "Ok recibido",
                "timestamp": (self.sent_at + timedelta(minutes=4)).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(
            r_other.json()["classification"], InboundMessage.Classification.OTRO
        )

        # Failed delivery for metrics aggregation
        bad_contact = Contact.objects.create(
            ruc="20999999999",
            phone="51999999000",
            company_name="No LID SAC",
            status=Contact.Status.INVALID_NO_LID,
        )
        CampaignDelivery.objects.create(
            campaign=self.campaign,
            contact=bad_contact,
            line=self.line,
            status=CampaignDelivery.Status.FAILED,
            failure_reason="No LID for user",
        )

        metrics_resp = self.client.get(
            reverse("messaging:campaign-metrics", args=[self.campaign.id])
        )
        self.assertEqual(metrics_resp.status_code, 200)
        data = metrics_resp.json()
        self.assertEqual(data["sent"], 1)
        self.assertEqual(data["failed_by_reason"], {"No LID for user": 1})
        self.assertEqual(data["responses_by_type"]["INTERESADO"], 1)
        self.assertEqual(data["responses_by_type"]["OTRO"], 1)
        self.assertEqual(len(data["lines"]), 1)


class HealthAndMiniCrmApiTests(TestCase):
    def test_health_check_ok_and_db_failure_503(self) -> None:
        resp = self.client.get(
            reverse("messaging:health-check"),
            HTTP_ORIGIN="http://localhost:5173",
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["service"], "whatsapp-dispatcher-api")
        self.assertEqual(body["database"], "connected")
        self.assertEqual(body["timezone"], "America/Lima")
        self.assertIn("server_time_lima", body)
        self.assertEqual(
            resp.headers.get("Access-Control-Allow-Origin"),
            "http://localhost:5173",
        )

        with patch("apps.messaging.views.connection.cursor", side_effect=RuntimeError("db down")):
            err_resp = self.client.get(reverse("messaging:health-check"))
            self.assertEqual(err_resp.status_code, 503)
            self.assertEqual(err_resp.json()["database"], "disconnected")

    def test_campaigns_list_create_lines_seed_and_contacts_import(self) -> None:
        # Seed lines
        seed_url = reverse("messaging:lines-seed")
        r_seed = self.client.post(seed_url)
        self.assertEqual(r_seed.status_code, 201)
        self.assertTrue(r_seed.json()["seeded"])
        self.assertEqual(r_seed.json()["created"], 4)

        # Second seed call is idempotent
        r_seed_2 = self.client.post(seed_url)
        self.assertEqual(r_seed_2.status_code, 200)
        self.assertFalse(r_seed_2.json()["seeded"])

        r_lines = self.client.get(reverse("messaging:lines-list"))
        self.assertEqual(r_lines.status_code, 200)
        self.assertEqual(len(r_lines.json()["lines"]), 4)

        # Create campaign (valid & >180 invalid)
        camp_url = reverse("messaging:campaigns-list-create")
        bad_camp = self.client.post(
            camp_url,
            data={"name": "Too long", "message_text": "x" * 181},
            content_type="application/json",
        )
        self.assertEqual(bad_camp.status_code, 400)

        r_camp = self.client.post(
            camp_url,
            data={"name": "Mini-CRM", "message_text": "Hola desde API"},
            content_type="application/json",
        )
        self.assertEqual(r_camp.status_code, 201)
        campaign_id = r_camp.json()["id"]

        r_list = self.client.get(camp_url)
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.json()["campaigns"]), 1)

        # Import contacts CSV and enroll into campaign
        csv_bytes = (
            b"ruc,phone,company_name\n"
            b"20123456789,987654321,Empresa A\n"
            b"20123456780,123,Mala\n"
        )
        csv_file = SimpleUploadedFile("contacts.csv", csv_bytes, content_type="text/csv")
        r_imp = self.client.post(
            reverse("messaging:contacts-import"),
            data={"file": csv_file, "campaign_id": str(campaign_id)},
        )
        self.assertEqual(r_imp.status_code, 200)
        imp_data = r_imp.json()
        self.assertEqual(imp_data["imported"], 1)
        self.assertEqual(imp_data["enrolled"], 1)
        self.assertEqual(len(imp_data["discarded"]), 1)

        # Line messages endpoint and per-line auto_reply_rate
        line_msgs = self.client.get(
            reverse("messaging:line-messages", args=["Linea-01"])
        )
        self.assertEqual(line_msgs.status_code, 200)
        self.assertIn("outbound", line_msgs.json())
        self.assertIn("inbound", line_msgs.json())
