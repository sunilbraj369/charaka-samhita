from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from typing import Any


class NormalizationError(ValueError):
    """A source record could not be represented as a normalized observation."""


def normalize_key(value: str) -> str:
    """Convert API field labels such as ``Arrival_Date`` to snake_case."""
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value.strip())
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _date(value: Any) -> str:
    text = str(value or "").strip()
    for pattern in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise NormalizationError("arrival_date must be DD/MM/YYYY or ISO YYYY-MM-DD")


def _price(value: Any, field: str, *, required: bool = False) -> str | None:
    text = str(value if value is not None else "").strip().replace(",", "")
    if not text:
        if required:
            raise NormalizationError(f"{field} is required")
        return None
    try:
        price = Decimal(text)
    except InvalidOperation as exc:
        raise NormalizationError(f"{field} must be a valid number") from exc
    if not price.is_finite() or price < 0:
        raise NormalizationError(f"{field} must be a finite, non-negative number")
    return format(price, "f")


def normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    fields = {normalize_key(str(key)): value for key, value in record.items()}
    required_fields = ("state", "market", "commodity")
    values: dict[str, Any] = {}
    for field in required_fields:
        value = str(fields.get(field) or "").strip()
        if not value:
            raise NormalizationError(f"{field} is required")
        values[field] = value

    values["district"] = str(fields.get("district") or "").strip()
    values["variety"] = str(fields.get("variety") or "").strip()
    values["grade"] = str(fields.get("grade") or "").strip()
    values["arrival_date"] = _date(fields.get("arrival_date"))
    for field in ("min_price", "max_price", "modal_price"):
        values[field] = _price(fields.get(field), field, required=field == "modal_price")
    values["record_id"] = hashlib.sha256(
        "|".join(
            str(values[field]).strip().casefold()
            for field in (
                "state", "district", "market", "commodity", "variety", "grade",
                "arrival_date",
            )
        ).encode("utf-8")
    ).hexdigest()
    return values


def modal_price_per_kg(modal_price_per_quintal: str | Decimal) -> Decimal:
    return Decimal(str(modal_price_per_quintal)) / Decimal(100)


def district_key(name: str) -> str:
    """Normalize district labels for deterministic baseline/source matching."""
    key = "".join(character for character in name.casefold() if character.isalnum())
    return "tumakuru" if key in {"tumkur", "tumakur", "tumakuru"} else key


def district_variants(name: str) -> tuple[str, ...]:
    """Return known source spellings for a district search."""
    if district_key(name) == "tumakuru":
        return ("Tumkur", "Tumakur", "Tumakuru")
    return (name.strip(),)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def current_date() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()
