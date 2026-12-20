"""Despacho simplificado de una campaña de WhatsApp.
Versión corregida quirúrgicamente (Parte 2 de la prueba técnica).
"""
import logging
import re
import unicodedata
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger("dispatch")
DAILY_MAX = 20
MIN_INTERVAL_SECONDS = 900
AUTO_REPLY_WINDOW_SECONDS = 10
LIMA_TZ = ZoneInfo("America/Lima")
MESSAGE = "Hola, soy Sofía de Telecom Empresas. Tenemos una promo de líneas para tu empresa. ¿Te interesa?"

_DEFAULT_SEEN_IDS = set()
_DEFAULT_OPTED_OUT = set()


def _to_lima(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=LIMA_TZ)
    return dt.astimezone(LIMA_TZ)


def _lima_today(now=None):
    ref = _to_lima(now) if now is not None else datetime.now(LIMA_TZ)
    return ref.date()


def _lima_midnight_after(now):
    now_lima = _to_lima(now)
    return datetime.combine(now_lima.date() + timedelta(days=1), time.min, tzinfo=LIMA_TZ)


def _mask_phone(phone):
    digits = re.sub(r"\D", "", str(phone or ""))
    if digits.startswith("51") and len(digits) == 11:
        return f"{digits[:5]}***{digits[-3:]}"
    if len(digits) >= 6:
        return f"{digits[:3]}***{digits[-3:]}"
    return "***"


class Line:
    def __init__(self, name, state="ACTIVE", budget_day=None):
        self.name = name
        self.state = state  # ACTIVE | RESTRICTED | RETIRED
        self.sent_today = 0
        self.last_sent_at = None
        self.budget_day = budget_day or _lima_today()
        self.restricted_until = None


class SendResult:
    def __init__(self, status, message_id=None, error=None):
        self.status = status
        self.message_id = message_id
        self.error = error


def _refresh_line(line, now):
    if line.state == "RESTRICTED" and line.restricted_until is not None:
        if _to_lima(line.restricted_until) <= _to_lima(now):
            line.state = "ACTIVE"
            line.restricted_until = None

    today_lima = _lima_today(now)
    if line.budget_day != today_lima:
        line.sent_today = 0
        line.budget_day = today_lima


def can_send(line, now):
    _refresh_line(line, now)
    if line.state != "ACTIVE":
        return False
    if line.sent_today >= DAILY_MAX:
        return False
    if line.last_sent_at is not None:
        elapsed = (_to_lima(now) - _to_lima(line.last_sent_at)).total_seconds()
        if elapsed < MIN_INTERVAL_SECONDS:
            return False
    return True


def pick_line(lines, now=None):
    """Elige la línea elegible con menos envíos en el día, o None si no hay."""
    now = now or datetime.now(LIMA_TZ)
    eligible = [line for line in lines if can_send(line, now)]
    if not eligible:
        return None
    return min(eligible, key=lambda line: line.sent_today)


def normalize(phone):
    if not phone:
        return None
    digits = re.sub(r"\D", "", str(phone).strip())
    if digits.startswith("0051") and len(digits) == 13:
        digits = digits[2:]
    if len(digits) == 9 and digits.startswith("9"):
        return f"51{digits}"
    if len(digits) == 11 and digits.startswith("519"):
        return digits
    return None


def _get_status(result):
    return getattr(result, "status", getattr(result, "status_code", None))


def run_campaign(
    contacts,
    lines,
    provider,
    already_sent,
    now=None,
    invalid_contacts=None,
    opted_out=None,
):
    """Envía el mensaje a cada contacto que todavía no lo recibió."""
    now = _to_lima(now) if now is not None else datetime.now(LIMA_TZ)
    invalid = invalid_contacts if invalid_contacts is not None else set()
    suppressed = opted_out if opted_out is not None else _DEFAULT_OPTED_OUT
    skipped_lines = set()

    for raw_phone in contacts:
        phone = normalize(raw_phone)
        if not phone or phone in already_sent or phone in invalid or phone in suppressed:
            continue

        while True:
            available_lines = [l for l in lines if l.name not in skipped_lines]
            line = pick_line(available_lines, now)
            if line is None:
                return

            log.info("enviando a %s desde %s", _mask_phone(phone), line.name)
            try:
                result = provider.send_text(line.name, phone, MESSAGE)
            except Exception as exc:
                log.warning("error de conexión en línea %s: %s", line.name, exc)
                skipped_lines.add(line.name)
                continue

            status = _get_status(result)
            if status == 200:
                line.sent_today += 1
                line.last_sent_at = now
                already_sent.add(phone)
                break
            if status == 463:
                line.state = "RESTRICTED"
                line.restricted_until = now + timedelta(hours=6)
                continue
            if status == 475:
                line.state = "RESTRICTED"
                line.restricted_until = _lima_midnight_after(now)
                continue
            if status == 500:
                invalid.add(phone)
                break
            break


def _normalize_text(text):
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped.lower()).strip()


def handle_inbound(
    msg,
    provider,
    seen_ids=None,
    opted_out=None,
    last_sent_by_phone=None,
):
    """Procesa una respuesta entrante de forma idempotente y sin bucles."""
    seen = seen_ids if seen_ids is not None else _DEFAULT_SEEN_IDS
    suppressed = opted_out if opted_out is not None else _DEFAULT_OPTED_OUT

    message_id = msg.get("message_id")
    if message_id and message_id in seen:
        return "DUPLICATE"
    if message_id:
        seen.add(message_id)

    text = _normalize_text(msg.get("body", ""))
    from_phone = normalize(msg.get("from", "")) or str(msg.get("from", "")).strip()

    opt_out_patterns = (r"\bbaja\b", r"\bstop\b", r"\bno me escriban\b", r"\bcancelar\b")
    if any(re.search(p, text) for p in opt_out_patterns):
        suppressed.add(from_phone)
        return "OPT_OUT"

    auto_reply_patterns = (
        r"\bhorario de atencion\b",
        r"\bgracias por escribir\b",
        r"\ben breve te atenderemos\b",
        r"\bmensaje automatico\b",
    )
    if any(re.search(p, text) for p in auto_reply_patterns):
        return "AUTO_REPLY"

    if last_sent_by_phone and from_phone in last_sent_by_phone and msg.get("timestamp"):
        ts = _to_lima(msg["timestamp"])
        sent_at = _to_lima(last_sent_by_phone[from_phone])
        if 0 <= (ts - sent_at).total_seconds() < AUTO_REPLY_WINDOW_SECONDS:
            return "AUTO_REPLY"

    interested_patterns = (
        r"\bsi\b",
        r"\binfo\b",
        r"\binformacion\b",
        r"\bprecio\b",
        r"\bcotizacion\b",
        r"\bme interesa\b",
        r"\bllamame\b",
    )
    if any(re.search(p, text) for p in interested_patterns):
        return "INTERESADO"

    return "OTRO"
