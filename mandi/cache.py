from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Protocol
from urllib.parse import urlsplit

from redis import Redis
from redis.exceptions import RedisError


class PriceCache(Protocol):
    def get(self, district: str, crop: str, limit: int) -> list[dict[str, Any]] | None:
        """Return cached query results, if present."""

    def set(self, district: str, crop: str, limit: int, rows: list[dict[str, Any]]) -> None:
        """Cache query results for a short period."""


class RedisClient(Protocol):
    def get(self, key: str) -> str | None: ...

    def setex(self, key: str, ttl: int, value: str) -> Any: ...


class CacheError(RuntimeError):
    """Redis could not serve a cache request."""


class RedisPriceCache:
    def __init__(
        self,
        url: str,
        ttl_seconds: int = 300,
        client: RedisClient | None = None,
    ) -> None:
        try:
            parsed = urlsplit(url)
            parsed.port
        except ValueError:
            raise ValueError("REDIS_URL is invalid") from None
        if parsed.scheme != "rediss" or not parsed.hostname:
            raise ValueError("REDIS_URL must be a TLS rediss:// URL")
        if ttl_seconds < 1:
            raise ValueError("cache TTL must be positive")
        try:
            self.client: RedisClient = client or Redis.from_url(
                url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2
            )
        except (RedisError, ValueError):
            raise ValueError("REDIS_URL is invalid") from None
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def _key(district: str, crop: str, limit: int) -> str:
        value = json.dumps(
            [district.casefold().strip(), crop.casefold().strip(), limit],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        return f"mandi:query:{digest}"

    def get(self, district: str, crop: str, limit: int) -> list[dict[str, Any]] | None:
        try:
            value = self.client.get(self._key(district, crop, limit))
        except RedisError:
            raise CacheError("Redis cache read failed") from None
        if value is None:
            return None
        try:
            rows = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            raise CacheError("Redis cache returned malformed data") from None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise CacheError("Redis cache returned malformed data")
        return rows

    def set(self, district: str, crop: str, limit: int, rows: list[dict[str, Any]]) -> None:
        try:
            self.client.setex(
                self._key(district, crop, limit),
                self.ttl_seconds,
                json.dumps(rows, ensure_ascii=False, separators=(",", ":")),
            )
        except (RedisError, TypeError, ValueError):
            raise CacheError("Redis cache write failed") from None


def create_price_cache(url: str | None = None) -> PriceCache | None:
    configured_url = url if url is not None else os.environ.get("REDIS_URL", "")
    if not configured_url.strip():
        return None
    return RedisPriceCache(configured_url.strip())
