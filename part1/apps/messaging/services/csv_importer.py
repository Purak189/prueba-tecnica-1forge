import csv
import io
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from django.db import IntegrityError, transaction

from apps.messaging.models import Contact

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiscardedRow:
    """Details of a CSV row rejected during import."""

    row_number: int
    ruc: str
    raw_phone: str
    reason: str


@dataclass(slots=True)
class ImportReport:
    """Summary returned by the CSV contact importer."""

    total_rows: int = 0
    created: int = 0
    discarded: int = 0
    errors: list[DiscardedRow] = field(default_factory=list)
    created_phones: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "total_rows": self.total_rows,
            "created": self.created,
            "discarded": self.discarded,
            "errors": [
                {
                    "row_number": e.row_number,
                    "ruc": e.ruc,
                    "reason": e.reason,
                }
                for e in self.errors
            ],
        }


def normalize_peruvian_phone(raw_phone: str) -> str | None:
    """Normalize Peruvian mobile numbers to `51XXXXXXXXX` (11 digits).

    Accepts formats such as `987654321`, `+51 987654321`, `51-987-654-321`,
    `(51) 987 654 321`, or `0051987654321`. Returns None if invalid.
    """
    if not raw_phone:
        return None

    digits = re.sub(r"\D", "", raw_phone.strip())

    if digits.startswith("0051") and len(digits) == 13:
        digits = digits[2:]

    if len(digits) == 9 and digits.startswith("9"):
        return f"51{digits}"

    if len(digits) == 11 and digits.startswith("519"):
        return digits

    return None


def _open_csv_stream(source: str | Path | IO[str] | IO[bytes]) -> io.StringIO:
    if isinstance(source, Path):
        return io.StringIO(source.read_text(encoding="utf-8-sig"))
    if isinstance(source, str):
        return io.StringIO(source)
    content = source.read()
    if isinstance(content, bytes):
        content = content.decode("utf-8-sig")
    return io.StringIO(content)


def import_contacts_from_csv(source: str | Path | IO[str] | IO[bytes]) -> ImportReport:
    """Import contacts from a CSV with columns `ruc, phone, company_name`.

    Normalizes Peruvian mobile phones to `51XXXXXXXXX` and returns an ImportReport
    detailing created and discarded rows.
    """
    stream = _open_csv_stream(source)
    reader = csv.DictReader(stream)

    if not reader.fieldnames:
        return ImportReport()

    normalized_headers = {h.strip().lower(): h for h in reader.fieldnames if h}
    required = {"ruc", "phone", "company_name"}
    if not required.issubset(normalized_headers):
        missing = sorted(required - set(normalized_headers))
        raise ValueError(f"Faltan columnas requeridas en el CSV: {', '.join(missing)}")

    ruc_col = normalized_headers["ruc"]
    phone_col = normalized_headers["phone"]
    company_col = normalized_headers["company_name"]

    report = ImportReport()
    existing_phones = set(Contact.objects.values_list("phone", flat=True))
    seen_in_csv: set[str] = set()
    to_create: list[Contact] = []

    for row_idx, row in enumerate(reader, start=2):
        report.total_rows += 1
        ruc = (row.get(ruc_col) or "").strip()
        raw_phone = (row.get(phone_col) or "").strip()
        company_name = (row.get(company_col) or "").strip()

        if not ruc or len(ruc) > 11:
            report.discarded += 1
            report.errors.append(
                DiscardedRow(row_idx, ruc, raw_phone, "RUC vacío o inválido")
            )
            continue

        if not company_name:
            report.discarded += 1
            report.errors.append(
                DiscardedRow(row_idx, ruc, raw_phone, "Razón social vacía")
            )
            continue

        normalized_phone = normalize_peruvian_phone(raw_phone)
        if not normalized_phone:
            report.discarded += 1
            report.errors.append(
                DiscardedRow(row_idx, ruc, raw_phone, "Teléfono peruano inválido")
            )
            continue

        if normalized_phone in existing_phones or normalized_phone in seen_in_csv:
            report.discarded += 1
            report.errors.append(
                DiscardedRow(row_idx, ruc, raw_phone, "Teléfono duplicado")
            )
            continue

        seen_in_csv.add(normalized_phone)
        to_create.append(
            Contact(
                ruc=ruc,
                phone=normalized_phone,
                company_name=company_name,
                status=Contact.Status.VALID,
            )
        )

    if to_create:
        try:
            with transaction.atomic():
                Contact.objects.bulk_create(to_create)
            report.created = len(to_create)
            report.created_phones = [c.phone for c in to_create]
        except IntegrityError:
            # Fallback per-row if concurrent insert occurred
            for contact in to_create:
                try:
                    with transaction.atomic():
                        contact.save()
                    report.created += 1
                    report.created_phones.append(contact.phone)
                except IntegrityError:
                    report.discarded += 1
                    report.errors.append(
                        DiscardedRow(0, contact.ruc, contact.phone, "Teléfono duplicado")
                    )

    logger.info(
        "CSV import finished: total=%d created=%d discarded=%d",
        report.total_rows,
        report.created,
        report.discarded,
    )
    return report
