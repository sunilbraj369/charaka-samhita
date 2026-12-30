from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from .normalize import district_variants


SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    record_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    district TEXT NOT NULL,
    market TEXT NOT NULL,
    commodity TEXT NOT NULL,
    variety TEXT NOT NULL,
    grade TEXT NOT NULL,
    arrival_date TEXT NOT NULL,
    min_price TEXT,
    max_price TEXT,
    modal_price TEXT NOT NULL,
    source_resource_id TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS observations_lookup
    ON observations(state COLLATE NOCASE, district COLLATE NOCASE,
                    commodity COLLATE NOCASE, arrival_date DESC);
CREATE TABLE IF NOT EXISTS ingestion_checkpoints (
    resource_id TEXT PRIMARY KEY,
    next_offset INTEGER NOT NULL DEFAULT 0,
    total_count INTEGER,
    complete INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""

OBSERVATION_FIELDS = (
    "record_id", "state", "district", "market", "commodity", "variety", "grade",
    "arrival_date", "min_price", "max_price", "modal_price",
)


class Database:
    """SQLite local system of record. This is not an approved cloud production store."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def checkpoint(self, resource_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM ingestion_checkpoints WHERE resource_id = ?",
                (resource_id,),
            ).fetchone()
        return dict(row) if row else {
            "resource_id": resource_id, "next_offset": 0, "total_count": None,
            "complete": 0,
        }

    def commit_page(
        self,
        resource_id: str,
        rows: Iterable[dict[str, Any]],
        next_offset: int,
        total_count: int | None,
        complete: bool,
        ingested_at: str,
    ) -> None:
        columns = (*OBSERVATION_FIELDS, "source_resource_id", "ingested_at")
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(
            f"{field}=excluded.{field}"
            for field in (*OBSERVATION_FIELDS[1:], "source_resource_id", "ingested_at")
        )
        statement = (
            f"INSERT INTO observations ({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT(record_id) DO UPDATE SET {updates}"
        )
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.executemany(
                statement,
                [
                    tuple(row[field] for field in OBSERVATION_FIELDS)
                    + (resource_id, ingested_at)
                    for row in rows
                ],
            )
            connection.execute(
                """
                INSERT INTO ingestion_checkpoints
                    (resource_id, next_offset, total_count, complete, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(resource_id) DO UPDATE SET
                    next_offset=excluded.next_offset,
                    total_count=excluded.total_count,
                    complete=excluded.complete,
                    updated_at=excluded.updated_at
                """,
                (resource_id, next_offset, total_count, int(complete), ingested_at),
            )

    def prices(
        self, district: str = "", crop: str = "", limit: int = 500
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM observations WHERE 1=1"
        parameters: list[Any] = []
        if district:
            variants = district_variants(district)
            placeholders = ", ".join("?" for _ in variants)
            query += f" AND district COLLATE NOCASE IN ({placeholders})"
            parameters.extend(variants)
        if crop:
            query += " AND commodity = ? COLLATE NOCASE"
            parameters.append(crop)
        query += " ORDER BY arrival_date DESC, district COLLATE NOCASE, commodity COLLATE NOCASE LIMIT ?"
        parameters.append(limit)
        with self.connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def commodities(self, district: str = "") -> list[str]:
        query = "SELECT DISTINCT commodity FROM observations WHERE trim(commodity) != ''"
        parameters: list[Any] = []
        if district:
            variants = district_variants(district)
            placeholders = ", ".join("?" for _ in variants)
            query += f" AND district COLLATE NOCASE IN ({placeholders})"
            parameters.extend(variants)
        query += " ORDER BY commodity COLLATE NOCASE"
        with self.connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [str(row["commodity"]) for row in rows]

    def districts(self, state: str = "Karnataka") -> list[str]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT district FROM observations
                WHERE state = ? COLLATE NOCASE AND trim(district) != ''
                ORDER BY district COLLATE NOCASE
                """,
                (state,),
            ).fetchall()
        return [row["district"] for row in rows]
