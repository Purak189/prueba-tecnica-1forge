"""Despacho simplificado de una campaña de WhatsApp.
Versión corregida con cambios mínimos y quirúrgicos (Parte 2).
"""
import logging
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger("dispatch")
DAILY_MAX = 20
MIN_INTERVAL_SECONDS = 900
LIMA_TZ = ZoneInfo("America/Lima")
MESSAGE = "Hola, soy Sofía de Telecom Empresas. Tenemos una promo de líneas para tu empresa. ¿Te interesa?"
_SEEN_IDS, _OPTED_OUT = set(), set()


def _lima(dt):
    return dt.replace(tzinfo=LIMA_TZ) if dt.tzinfo is None else dt.astimezone(LIMA_TZ)


class Line:
    def __init__(self, name, state="ACTIVE"):
        self.name = name
        self.state = state  # ACTIVE | RESTRICTED | RETIRED
        self.sent_today = 0
        self.last_sent_at = None
        self.budget_day = datetime.now(LIMA_TZ).date()
        self.restricted_until = None


class SendResult:
    def __init__(self, status, message_id=None, error=None):
        self.status = status
        self.message_id = message_id
        self.error = error


def pick_line(lines, now=None):
    """Elige la línea elegible con menos envíos en el día, o None si no hay."""
    now = now or datetime.now(LIMA_TZ)
    eligible = [line for line in lines if can_send(line, now)]
    return min(eligible, key=lambda line: line.sent_today) if eligible else None


def can_send(line, now):
    now_lima = _lima(now)
    if line.state == "RESTRICTED" and line.restricted_until and _lima(line.restricted_until) <= now_lima:
        line.state, line.restricted_until = "ACTIVE", None
    if line.state != "ACTIVE":
        return False
    if line.budget_day != now_lima.date():
        line.sent_today, line.budget_day = 0, now_lima.date()
    if line.sent_today >= DAILY_MAX:
        return False
    if line.last_sent_at and (now_lima - _lima(line.last_sent_at)).total_seconds() < MIN_INTERVAL_SECONDS:
        return False
    return True


def normalize(phone):
    digits = re.sub(r"\D", "", str(phone or ""))
    if digits.startswith("0051") and len(digits) == 13:
        digits = digits[2:]
    if len(digits) == 9 and digits.startswith("9"):
        return f"51{digits}"
    return digits if len(digits) == 11 and digits.startswith("519") else None


def run_campaign(contacts, lines, provider, already_sent, now=None, invalid_contacts=None, opted_out=None):
    """Envía el mensaje a cada contacto que todavía no lo recibió."""
    now = _lima(now) if now else datetime.now(LIMA_TZ)
    invalid = invalid_contacts if invalid_contacts is not None else set()
    suppressed = opted_out if opted_out is not None else _OPTED_OUT
    skipped = set()

    for raw_phone in contacts:
        phone = normalize(raw_phone)
        if not phone or phone in already_sent or phone in invalid or phone in suppressed:
            continue
        while True:
            line = pick_line([l for l in lines if l.name not in skipped], now)
            if line is None:
                return
            log.info("enviando a %s***%s desde %s", phone[:5], phone[-3:], line.name)
            try:
                result = provider.send_text(line.name, phone, MESSAGE)
            except Exception as exc:
                log.warning("error de conexión en %s: %s", line.name, exc)
                skipped.add(line.name)
                continue
            status = getattr(result, "status", getattr(result, "status_code", None))
            if status == 200:
                line.sent_today += 1
                line.last_sent_at = now
                already_sent.add(phone)
                break
            if status in (463, 475):
                line.state = "RESTRICTED"
                line.restricted_until = (
                    now + timedelta(hours=6) if status == 463
                    else datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=LIMA_TZ)
                )
                continue
            if status == 500:
                invalid.add(phone)
            break


def handle_inbound(msg, provider, seen_ids=None, opted_out=None, last_sent_by_phone=None):
    """Procesa una respuesta entrante de forma idempotente y sin bucles."""
    seen = seen_ids if seen_ids is not None else _SEEN_IDS
    suppressed = opted_out if opted_out is not None else _OPTED_OUT
    mid = msg.get("message_id")
    if mid and mid in seen:
        return "DUPLICATE"
    if mid:
        seen.add(mid)

    text = msg.get("body", "").lower().translate(str.maketrans("áéíóú", "aeiou"))
    phone = normalize(msg.get("from", "")) or str(msg.get("from", "")).strip()

    if any(k in text for k in ("baja", "stop", "no me escriban", "cancelar")):
        suppressed.add(phone)
        return "OPT_OUT"
    if any(k in text for k in ("horario de atencion", "gracias por escribir", "en breve te atenderemos", "mensaje automatico")):
        return "AUTO_REPLY"
    if last_sent_by_phone and phone in last_sent_by_phone and msg.get("timestamp"):
        if 0 <= (_lima(msg["timestamp"]) - _lima(last_sent_by_phone[phone])).total_seconds() < 10:
            return "AUTO_REPLY"
    if any(re.search(p, text) for p in (r"\bsi\b", r"\binfo\b", r"\binformacion\b", r"\bprecio\b", r"\bcotizacion\b", r"\bme interesa\b", r"\bllamame\b")):
        return "INTERESADO"
    return "OTRO"
