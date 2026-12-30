from __future__ import annotations

import json
import logging
from datetime import date
from decimal import Decimal
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .cache import CacheError, PriceCache
from .normalize import current_date, modal_price_per_kg
from .service import coverage_report, price_status
from .storage import Database


logger = logging.getLogger(__name__)


def _currency(value: Decimal | str) -> str:
    return f"₹{Decimal(str(value)):,.2f}"


def query_prices(
    database: Database,
    district: str = "",
    crop: str = "",
    limit: int = 500,
    cache: PriceCache | None = None,
) -> list[dict[str, object]]:
    if cache is not None:
        try:
            cached = cache.get(district, crop, limit)
            if cached is not None:
                return cached
        except CacheError:
            logger.warning("Redis cache read failed; querying SQLite")

    rows = database.prices(district, crop, limit)
    if cache is not None:
        try:
            cache.set(district, crop, limit, rows)
        except CacheError:
            logger.warning("Redis cache write failed; serving SQLite results")
    return rows


def create_handler(
    database: Database,
    baseline_path: str | None = None,
    today_provider: Callable[[], date] = current_date,
    cache: PriceCache | None = None,
) -> type[BaseHTTPRequestHandler]:
    class MandiHandler(BaseHTTPRequestHandler):
        def _send(self, status: int, content_type: str, body: str) -> None:
            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(encoded)

        def _json(self, status: int, payload: object) -> None:
            self._send(status, "application/json", json.dumps(payload, ensure_ascii=False))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path == "/api/prices":
                self._prices_json(query)
            elif parsed.path == "/api/coverage":
                report = coverage_report(database, baseline_path)
                self._json(503 if report["status"] == "configuration_blocker" else 200, report)
            elif parsed.path == "/":
                self._dashboard(query)
            else:
                self._send(404, "text/plain", "Not found")

        @staticmethod
        def _filters(query: dict[str, list[str]]) -> tuple[str, str]:
            return query.get("district", [""])[0].strip(), query.get("crop", [""])[0].strip()

        def _prices_json(self, query: dict[str, list[str]]) -> None:
            district, crop = self._filters(query)
            records = query_prices(database, district, crop, cache=cache)
            today = today_provider()
            self._json(
                200,
                {
                    "status": "no_data" if not records else "ok",
                    "units": {"modal_price": "INR/quintal", "derived_price": "INR/kg"},
                    "records": [
                        {
                            **record,
                            "modal_price_per_kg": str(modal_price_per_kg(record["modal_price"])),
                            "freshness": price_status(record["arrival_date"], today),
                        }
                        for record in records
                    ],
                },
            )

        def _dashboard(self, query: dict[str, list[str]]) -> None:
            district, crop = self._filters(query)
            records = query_prices(database, district, crop, cache=cache)
            today = today_provider()
            district_options = database.districts()
            crop_options = sorted(
                {
                    str(record["commodity"])
                    for record in query_prices(database, limit=5000, cache=cache)
                },
                key=str.casefold,
            )
            rows: list[str] = []
            for record in records:
                freshness = price_status(record["arrival_date"], today)
                label = {
                    "stale": "Stale",
                    "future": "Future-dated",
                    "current": "Current",
                }[freshness]
                rows.append(
                    "<tr>"
                    f"<td>{escape(record['arrival_date'])}</td>"
                    f"<td>{escape(record['district'] or 'Not reported')}</td>"
                    f"<td>{escape(record['market'])}</td>"
                    f"<td>{escape(record['commodity'])}</td>"
                    f"<td>{_currency(record['modal_price'])} / quintal</td>"
                    f"<td>{_currency(modal_price_per_kg(record['modal_price']))} / kg</td>"
                    f'<td><span class="status {freshness}" aria-label="{label} data">{label}</span></td>'
                    "</tr>"
                )
            table_content = (
                "<table><caption>Observed modal mandi prices</caption>"
                "<thead><tr><th scope=\"col\">Arrival date</th><th scope=\"col\">District</th>"
                "<th scope=\"col\">Market</th><th scope=\"col\">Crop</th>"
                "<th scope=\"col\">Modal price</th><th scope=\"col\">Derived price</th>"
                "<th scope=\"col\">Freshness</th></tr></thead><tbody>"
                + "".join(rows)
                + "</tbody></table>"
                if rows
                else '<p role="status">No price observations match these filters yet.</p>'
            )
            coverage = coverage_report(database, baseline_path)
            if coverage["status"] == "configuration_blocker":
                coverage_html = (
                    '<p role="status"><strong>Coverage unavailable:</strong> '
                    f"{escape(coverage['blocker'])}</p>"
                )
            else:
                coverage_html = (
                    f"<p>{coverage['matched_count']} of {coverage['baseline_count']} baseline "
                    f"districts matched ({coverage['coverage_percent']}%). "
                    f"Missing source matches: {escape(', '.join(coverage['missing']) or 'None')}.</p>"
                )

            def options(values: list[str], selected: str) -> str:
                parts = ['<option value="">All</option>']
                for value in values:
                    chosen = " selected" if value.casefold() == selected.casefold() else ""
                    safe = escape(value, quote=True)
                    parts.append(f'<option value="{safe}"{chosen}>{escape(value)}</option>')
                return "".join(parts)

            html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Karnataka mandi prices</title>
<style>
body{{font:1rem/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#17202a}}
table{{border-collapse:collapse;width:100%;margin-top:1rem}} th,td{{border:1px solid #aab7b8;padding:.55rem;text-align:left}}
.status{{font-weight:700}}.stale{{color:#8a3b00}}.current{{color:#176b38}}.future{{color:#5b4b8a}}
label{{margin-right:1rem}} select,button{{font:inherit;padding:.35rem}}
</style></head><body>
<header><h1>Karnataka mandi prices</h1>
<p>Observed data only. Prices are shown in ₹/quintal; ₹/kg is derived by dividing by 100.
This local SQLite demo is not an approved cloud production system.</p></header>
<main><form method="get" action="/">
<label for="district">District</label><select id="district" name="district">{options(district_options, district)}</select>
<label for="crop">Crop</label><select id="crop" name="crop">{options(crop_options, crop)}</select>
<button type="submit">Filter</button></form>
<section aria-labelledby="coverage-title"><h2 id="coverage-title">District coverage</h2>{coverage_html}</section>
<section aria-labelledby="prices-title"><h2 id="prices-title">Prices</h2>{table_content}</section>
<p>Freshness is based on reported arrival date; observations more than three days old are marked stale.</p>
</main></body></html>"""
            self._send(200, "text/html", html)

        def log_message(self, format: str, *args: object) -> None:
            # Request URLs may contain user-selected filters. Keep server logs minimal.
            return

    return MandiHandler


def serve(
    database: Database,
    host: str,
    port: int,
    baseline_path: str | None = None,
    cache: PriceCache | None = None,
) -> None:
    server = ThreadingHTTPServer((host, port), create_handler(database, baseline_path, cache=cache))
    print(f"Serving local dashboard at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
