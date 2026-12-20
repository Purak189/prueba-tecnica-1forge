"""Logging filters for masking PII and preventing message body leaks."""

import logging
import re

# Matches Peruvian mobile numbers with optional +51/51 prefix and separators
_PERU_51_RE = re.compile(
    r"(?<!\d)(\+?51[\s\-]?9\d{2}[\s\-]?\d{3}[\s\-]?\d{3})(?!\d)"
)
_PERU_LOCAL_RE = re.compile(r"(?<!\d)(9\d{2}[\s\-]?\d{3}[\s\-]?\d{3})(?!\d)")

# Matches explicit message body key-value pairs in log strings
_BODY_KV_RE = re.compile(
    r"(?i)\b(message_text|message_body|body|text)\b(\s*[:=]\s*)(['\"]).*?\3"
)
_BODY_UNQUOTED_RE = re.compile(
    r"(?i)\b(message_text|message_body|body|text)\b(\s*[:=]\s*)([^\s,}\]]+)"
)

_SENSITIVE_ATTRS = ("message_text", "message_body", "body", "text", "payload")


def mask_phone(phone: str) -> str:
    """Mask a phone number keeping prefix and last 3 digits (e.g. 51987***321)."""
    digits = re.sub(r"\D", "", phone)
    if digits.startswith("51") and len(digits) == 11:
        return f"{digits[:5]}***{digits[-3:]}"
    if len(digits) == 9 and digits.startswith("9"):
        return f"{digits[:3]}***{digits[-3:]}"
    if len(digits) >= 6:
        return f"{digits[:3]}***{digits[-3:]}"
    return "***"


def sanitize_log_text(text: str) -> str:
    """Mask phone numbers and redact message body fields from a log string."""
    text = _BODY_KV_RE.sub(r"\1\2[REDACTED]", text)
    text = _BODY_UNQUOTED_RE.sub(r"\1\2[REDACTED]", text)
    text = _PERU_51_RE.sub(lambda m: mask_phone(m.group(1)), text)
    text = _PERU_LOCAL_RE.sub(lambda m: mask_phone(m.group(1)), text)
    return text


class SensitiveDataFilter(logging.Filter):
    """Logging filter that masks phone numbers and redacts message bodies."""

    def filter(self, record: logging.LogRecord) -> bool:
        for attr in _SENSITIVE_ATTRS:
            if hasattr(record, attr):
                setattr(record, attr, "[REDACTED]")

        if hasattr(record, "phone") and isinstance(record.phone, str):
            record.phone = mask_phone(record.phone)

        try:
            formatted = record.getMessage()
        except Exception:
            formatted = str(record.msg)

        record.msg = sanitize_log_text(formatted)
        record.args = ()
        return True
