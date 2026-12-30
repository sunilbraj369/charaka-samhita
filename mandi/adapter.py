from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol


DEFAULT_API_BASE = "https://api.data.gov.in/resource"
DEFAULT_RESOURCE_ID = "35985678-0d79-46b4-9ed6-6f13308a1d24"


class AdapterError(RuntimeError):
    """An upstream request failed without exposing request credentials."""


@dataclass(frozen=True)
class Page:
    records: list[dict[str, Any]]
    total: int | None


class ResourceAdapter(Protocol):
    def fetch_page(
        self,
        resource_id: str,
        api_key: str,
        offset: int,
        limit: int,
        filters: Mapping[str, str] | None = None,
    ) -> Page:
        """Fetch one page from a configured resource."""


class DataGovInAdapter:
    """Generic data.gov.in resource adapter; resource IDs are configuration only."""

    def __init__(
        self,
        base_url: str = DEFAULT_API_BASE,
        attempts: int = 3,
        base_delay: float = 0.25,
        timeout: float = 20,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.attempts = attempts
        self.base_delay = base_delay
        self.timeout = timeout
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep

    def fetch_page(
        self,
        resource_id: str,
        api_key: str,
        offset: int,
        limit: int,
        filters: Mapping[str, str] | None = None,
    ) -> Page:
        if not resource_id.strip():
            raise AdapterError("DATA_GOV_RESOURCE_ID is required")
        if not api_key:
            raise AdapterError("DATA_GOV_API_KEY is required")
        if offset < 0 or limit < 1:
            raise AdapterError("offset must be non-negative and limit must be positive")

        query_params: dict[str, str | int] = {
            "api-key": api_key,
            "format": "json",
            "offset": offset,
            "limit": limit,
        }
        allowed_filters = {"State", "District", "Commodity", "Arrival_Date"}
        for name, value in (filters or {}).items():
            if name not in allowed_filters:
                raise AdapterError(f"unsupported data.gov.in filter: {name}")
            if not value.strip():
                raise AdapterError(f"filter {name} must not be empty")
            query_params[f"filters[{name}]"] = value.strip()
        query = urllib.parse.urlencode(query_params)
        request = urllib.request.Request(f"{self.base_url}/{resource_id}?{query}")
        last_error = "upstream request failed"
        for attempt in range(self.attempts):
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    payload = response.read()
                decoded = json.loads(payload)
                return self._parse_page(decoded)
            except urllib.error.HTTPError as exc:
                status = exc.code
                exc.close()
                if status != 429 and not 500 <= status <= 599:
                    raise AdapterError(f"upstream returned HTTP {status}") from None
                last_error = f"upstream returned retryable HTTP {status}"
            except (urllib.error.URLError, TimeoutError, OSError):
                last_error = "upstream connection failed"
            except (json.JSONDecodeError, UnicodeDecodeError):
                last_error = "upstream returned malformed JSON"
            except AdapterError:
                raise
            except (TypeError, ValueError, KeyError):
                last_error = "upstream response has an invalid structure"

            if attempt + 1 < self.attempts:
                self.sleep(self.base_delay * (2**attempt))
        raise AdapterError(f"{last_error} after {self.attempts} attempts")

    @staticmethod
    def _parse_page(payload: Any) -> Page:
        if not isinstance(payload, dict):
            raise AdapterError("upstream response has an invalid structure")
        records = payload.get("records")
        if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
            raise AdapterError("upstream response has an invalid records list")
        total_value = payload.get("total")
        try:
            total = int(total_value) if total_value is not None else None
        except (TypeError, ValueError):
            total = None
        return Page(records=records, total=total)


def configured_credentials() -> tuple[str, str]:
    resource_id = os.environ.get("DATA_GOV_RESOURCE_ID", "").strip() or DEFAULT_RESOURCE_ID
    api_key = os.environ.get("DATA_GOV_API_KEY", "")
    if not resource_id:
        raise AdapterError("Set DATA_GOV_RESOURCE_ID to the verified resource identifier")
    if not api_key:
        raise AdapterError("Set DATA_GOV_API_KEY in the environment")
    return resource_id, api_key
