from __future__ import annotations

import html
import hmac
import os
from collections.abc import Awaitable, Callable
from decimal import Decimal
from threading import Lock

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from mandi.adapter import AdapterError, DataGovInAdapter, configured_credentials
from mandi.cache import create_price_cache
from mandi.normalize import current_date, modal_price_per_kg
from mandi.service import coverage_report, ingest, price_status
from mandi.storage import Database
from mandi.web import query_prices


def create_app() -> FastAPI:
    database = Database(os.environ.get("MANDI_DB_PATH", "data/mandi.sqlite3"))
    cache = create_price_cache()
    baseline_path = os.environ.get("KARNATAKA_DISTRICTS_FILE")
    app = FastAPI(title="Karnataka Mandi Prices", docs_url=None, redoc_url=None)
    app.state.ingest_adapter = DataGovInAdapter()
    ingest_lock = Lock()

    @app.middleware("http")
    async def security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/", response_class=HTMLResponse)
    def dashboard(
        district: str = Query(default="", max_length=100),
        crop: str = Query(default="", max_length=100),
    ) -> str:
        rows = query_prices(database, district, crop, cache=cache)
        available_crops = database.commodities(district)
        crop_options = "".join(
            f'<option value="{html.escape(name, quote=True)}">'
            for name in available_crops
        )
        crop_items = "".join(
            f"<li>{html.escape(name)}</li>" for name in available_crops
        ) or "<li>No crop observations stored for this selection yet.</li>"
        crop_heading = (
            f"Crops recorded for {html.escape(district)}"
            if district
            else "Crops in stored Karnataka observations"
        )
        today = current_date()
        current_rows = [
            row for row in rows
            if price_status(str(row["arrival_date"]), today) == "current"
        ]
        max_price = max(
            (Decimal(str(row["modal_price"])) for row in current_rows),
            default=Decimal(0),
        )
        chart = "".join(
            (
                '<div class="bar-row"><span>'
                + html.escape(str(row["arrival_date"]))
                + "</span><span class=\"bar\" style=\"width:"
                + str(int(Decimal(str(row["modal_price"])) * 100 / max_price))
                + '%"></span><span>'
                + html.escape(f"₹{Decimal(str(row['modal_price'])):,.2f}/quintal")
                + "</span></div>"
            )
            for row in reversed(current_rows[:30])
        ) if max_price else '<p role="status">No current observations to chart.</p>'

        table_rows = "".join(
            "<tr><td>"
            + html.escape(str(row["arrival_date"]))
            + "</td><td>"
            + html.escape(str(row["district"] or "Not reported"))
            + "</td><td>"
            + html.escape(str(row["market"]))
            + "</td><td>"
            + html.escape(str(row["commodity"]))
            + "</td><td>"
            + html.escape(f"₹{Decimal(str(row['modal_price'])):,.2f}/quintal")
            + "</td><td>"
            + html.escape(f"₹{modal_price_per_kg(str(row['modal_price'])):,.2f}/kg")
            + "</td><td>"
            + html.escape(price_status(str(row["arrival_date"]), today))
            + "</td></tr>"
            for row in rows
        ) or '<tr><td colspan="7">No observations match these filters.</td></tr>'

        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Karnataka mandi prices</title>
<style>
body{{font:1rem/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#17202a}}
input,button{{font:inherit;padding:.4rem}}label{{margin:.5rem}}table{{border-collapse:collapse;width:100%;margin-top:1rem}}
th,td{{border:1px solid #aab7b8;padding:.5rem;text-align:left}}.bar-row{{display:grid;grid-template-columns:8rem 1fr 12rem;gap:.5rem;align-items:center}}
.bar{{height:1rem;background:#247a55;min-width:2px}}
</style></head><body><main><h1>Karnataka mandi prices</h1>
<p>Observed market prices only. ₹/kg is derived from the modal ₹/quintal price.</p>
<form method="get"><label for="district">District</label><input id="district" name="district" value="{html.escape(district, quote=True)}">
<label for="crop">Crop</label><input id="crop" name="crop" list="crop-options" value="{html.escape(crop, quote=True)}"><datalist id="crop-options">{crop_options}</datalist><button>Filter</button></form>
<section aria-labelledby="crops"><h2 id="crops">{crop_heading}</h2><ul>{crop_items}</ul></section>
<section aria-labelledby="trend"><h2 id="trend">Current price observations</h2>{chart}</section>
<section aria-labelledby="prices"><h2 id="prices">Prices and freshness</h2>
<table><caption>Mandi observations</caption><thead><tr><th>Date</th><th>District</th><th>Market</th><th>Crop</th><th>₹/quintal</th><th>Derived ₹/kg</th><th>Freshness</th></tr></thead>
<tbody>{table_rows}</tbody></table></section></main></body></html>"""

    @app.get("/api/prices")
    def prices(
        district: str = Query(default="", max_length=100),
        crop: str = Query(default="", max_length=100),
        limit: int = Query(default=500, ge=1, le=5000),
    ) -> dict[str, object]:
        rows = query_prices(database, district, crop, limit, cache)
        today = current_date()
        return {
            "status": "no_data" if not rows else "ok",
            "units": {"modal_price": "INR/quintal", "derived_price": "INR/kg"},
            "records": [
                {
                    **row,
                    "modal_price_per_kg": str(modal_price_per_kg(str(row["modal_price"]))),
                    "freshness": price_status(str(row["arrival_date"]), today),
                }
                for row in rows
            ],
        }

    @app.get("/api/crops")
    def crops(district: str = Query(default="", max_length=100)) -> dict[str, object]:
        available_crops = database.commodities(district)
        return {
            "status": "ok" if available_crops else "no_data",
            "district": district or None,
            "crops": available_crops,
        }

    @app.get("/api/coverage")
    def coverage() -> JSONResponse:
        report = coverage_report(database, baseline_path)
        status_code = 503 if report["status"] == "configuration_blocker" else 200
        return JSONResponse(report, status_code=status_code)

    @app.post("/internal/ingest")
    def ingest_page(authorization: str | None = Header(default=None)) -> dict[str, object]:
        expected_token = os.environ.get("MANDI_INGEST_TOKEN", "")
        if len(expected_token) < 32:
            raise HTTPException(status_code=503, detail="Ingestion is not configured")
        scheme, separator, supplied_token = (authorization or "").partition(" ")
        if not separator or scheme.casefold() != "bearer":
            supplied_token = ""
        supplied_token = supplied_token.strip()
        if not hmac.compare_digest(supplied_token, expected_token):
            raise HTTPException(status_code=401, detail="Unauthorized")
        if not ingest_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="Ingestion is already running")
        try:
            try:
                resource_id, api_key = configured_credentials()
            except AdapterError:
                raise HTTPException(
                    status_code=503, detail="Data source is not configured"
                ) from None
            return ingest(
                database,
                app.state.ingest_adapter,
                resource_id,
                api_key,
                limit=1000,
                filters={"State": "Karnataka"},
                max_pages=1,
            )
        except AdapterError:
            raise HTTPException(status_code=502, detail="Upstream data request failed") from None
        finally:
            ingest_lock.release()

    return app


app = create_app()
