"""Despacho simplificado de una campaña de WhatsApp.
Este archivo contiene bugs a propósito (Parte 2 de la prueba técnica).
"""
import logging
from datetime import date, datetime
log = logging.getLogger("dispatch")
DAILY_MAX = 20
MIN_INTERVAL_SECONDS = 900
MESSAGE = "Hola, soy Sofía de Telecom Empresas. Tenemos una promo de líneas para tu empresa. ¿Te interesa?"

class Line:
    def __init__(self, name, state="ACTIVE"):
        self.name = name
        self.state = state  # ACTIVE | RESTRICTED | RETIRED
        self.sent_today = 0
        self.last_sent_at = None
        self.budget_day = date.today()
        self.restricted_until = None

class SendResult:
    def __init__(self, status, message_id=None, error=None):
        self.status = status
        self.message_id = message_id
        self.error = error
        
def pick_line(lines):
    """Elige la línea con menos envíos en el día."""
    return min(lines, key=lambda line: line.sent_today)

def can_send(line, now):
    if line.budget_day != date.today():
        line.sent_today = 0
    if line.sent_today > DAILY_MAX:
        return False
    if line.last_sent_at and (now - line.last_sent_at).seconds < MIN_INTERVAL_SECONDS:
        return False
    return True

def normalize(phone):
    return phone.strip()

def run_campaign(contacts, lines, provider, already_sent, now=None):
    """Envía el mensaje a cada contacto que todavía no lo recibió."""
    now = now or datetime.now()
    for phone in contacts:
        phone = normalize(phone)
        if phone in already_sent:
            continue
        line = pick_line(lines)
        if not can_send(line, now):
            continue
        log.info("enviando a %s desde %s: %s", phone, line.name, MESSAGE)
        result = provider.send_text(line.name, phone, MESSAGE)
        if result.status in (463, 475):
            line.state = "RESTRICTED"
        line.sent_today += 1
        line.last_sent_at = now


def handle_inbound(msg, provider):
    """Procesa una respuesta entrante."""
    text = msg["body"].lower()
    if "baja" in text or "stop" in text:
        return "OPT_OUT"
    provider.send_text(
    msg["line"],
    msg["from"],
    "¡Gracias por responder! Un asesor te escribirá pronto.",
    )
    return "REPLIED"