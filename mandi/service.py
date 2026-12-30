from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from .adapter import ResourceAdapter
from .normalize import (
    NormalizationError,
    current_date,
    district_key,
    normalize_record,
    utc_now,
)
from .storage import Database


def ingest(
    database: Database,
    adapter: ResourceAdapter,
    resource_id: str,
    api_key: str,
    *,
    limit: int = 1000,
    filters: Mapping[str, str] | None = None,
    max_pages: int | None = None,
) -> dict[str, Any]:
    if limit < 1:
        raise ValueError("limit must be positive")
    if max_pages is not None and max_pages < 1:
        raise ValueError("max_pages must be positive")
    checkpoint = database.checkpoint(resource_id)
    offset = checkpoint["next_offset"]
    total = checkpoint["total_count"]
    rejected_count = 0
    rejected_reason: str | None = None
    pages_processed = 0
    if checkpoint["complete"]:
        # A new invocation starts a fresh full pass. An incomplete checkpoint,
        # by contrast, is an interrupted pass and resumes where it left off.
        offset = 0
        total = None

    while True:
        page = adapter.fetch_page(resource_id, api_key, offset, limit, filters)
        normalized: list[dict[str, Any]] = []
        for record in page.records:
            try:
                normalized.append(normalize_record(record))
            except NormalizationError as exc:
                rejected_count += 1
                if rejected_reason is None:
                    # Normalization errors contain only fixed field-level
                    # diagnostics; never include the upstream row itself.
                    rejected_reason = str(exc)
        total = page.total if page.total is not None else total
        next_offset = offset + len(page.records)
        complete = not page.records or (total is not None and next_offset >= total)
        database.commit_page(
            resource_id, normalized, next_offset, total, complete, utc_now()
        )
        pages_processed += 1
        offset = next_offset
        if complete:
            return {
                "resource_id": resource_id,
                "next_offset": offset,
                "complete": True,
                "pages_processed": pages_processed,
                "rejected_count": rejected_count,
                "rejected_reason": rejected_reason,
            }
        if max_pages is not None and pages_processed >= max_pages:
            return {
                "resource_id": resource_id,
                "next_offset": offset,
                "complete": False,
                "pages_processed": pages_processed,
                "rejected_count": rejected_count,
                "rejected_reason": rejected_reason,
            }


def smoke_test(
    adapter: ResourceAdapter,
    resource_id: str,
    api_key: str,
    filters: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Make precisely one upstream request with limit=10; do not persist data."""
    page = adapter.fetch_page(resource_id, api_key, offset=0, limit=10, filters=filters)
    return {
        "resource_id": resource_id,
        "records_returned": len(page.records),
        "reported_total": page.total,
    }


def load_district_baseline(path: str | Path | None) -> list[str]:
    if not path:
        raise FileNotFoundError("Set KARNATAKA_DISTRICTS_FILE to a configured 28-district baseline")
    baseline_path = Path(path)
    if not baseline_path.is_file():
        raise FileNotFoundError(f"District baseline file does not exist: {baseline_path}")
    payload = json.loads(baseline_path.read_text(encoding="utf-8"))
    districts = payload.get("districts") if isinstance(payload, dict) else None
    if (
        not isinstance(districts, list)
        or any(not isinstance(item, str) or not item.strip() for item in districts)
    ):
        raise ValueError("District baseline must be JSON with a non-empty string 'districts' list")
    keys = [district_key(item.strip()) for item in districts]
    if len(districts) != 28 or len(set(keys)) != 28:
        raise ValueError("District baseline must contain exactly 28 unique districts")
    return [item.strip() for item in districts]


def coverage_report(database: Database, baseline_path: str | Path | None) -> dict[str, Any]:
    try:
        baseline = load_district_baseline(baseline_path)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        return {"status": "configuration_blocker", "blocker": str(exc)}

    baseline_keys = {district_key(name): name for name in baseline}
    sources = database.districts()
    source_keys = {district_key(name): name for name in sources}
    matched_keys = baseline_keys.keys() & source_keys.keys()
    missing_keys = baseline_keys.keys() - source_keys.keys()
    unexpected_keys = source_keys.keys() - baseline_keys.keys()
    return {
        "status": "ok",
        "baseline_count": len(baseline),
        "source_district_count": len(sources),
        "matched_count": len(matched_keys),
        "coverage_percent": round(len(matched_keys) * 100 / len(baseline), 1),
        "matched": sorted(baseline_keys[key] for key in matched_keys),
        "missing": sorted(baseline_keys[key] for key in missing_keys),
        "unexpected": sorted(source_keys[key] for key in unexpected_keys),
    }


def price_status(arrival_date: str, today: date | None = None, stale_after_days: int = 3) -> str:
    reference = today or current_date()
    age_days = (reference - date.fromisoformat(arrival_date)).days
    if age_days < 0:
        return "future"
    return "stale" if age_days > stale_after_days else "current"
