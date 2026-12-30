from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from mandi.adapter import AdapterError, DataGovInAdapter, Page
from mandi.normalize import (
    NormalizationError,
    modal_price_per_kg,
    normalize_record,
)
from mandi.service import coverage_report, ingest, load_district_baseline, price_status, smoke_test
from mandi.storage import Database
from mandi.web import create_handler


def record(day: str = "30/12/2026", price: str = "2500") -> dict[str, str]:
    return {
        "State": "Karnataka",
        "District": "Mysuru",
        "Market": "Mysuru",
        "Commodity": "Ragi",
        "Variety": "Local",
        "Grade": "FAQ",
        "Arrival_Date": day,
        "Min_Price": "2000",
        "Max_Price": "3000",
        "Modal_Price": price,
    }


class FakeAdapter:
    def __init__(self, pages: list[Page | Exception]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, str, int, int]] = []

    def fetch_page(self, resource_id: str, api_key: str, offset: int, limit: int) -> Page:
        self.calls.append((resource_id, api_key, offset, limit))
        result = self.pages.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class Response:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


class NormalizationTests(unittest.TestCase):
    def test_normalizes_source_keys_dates_and_stable_identity(self) -> None:
        normalized = normalize_record(record())
        self.assertEqual(normalized["arrival_date"], "2026-12-30")
        self.assertEqual(normalized["modal_price"], "2500")
        self.assertEqual(normalized["record_id"], normalize_record(record())["record_id"])
        changed = record()
        changed["District"] = " mysuru "
        self.assertEqual(normalized["record_id"], normalize_record(changed)["record_id"])

    def test_missing_or_invalid_required_data_is_rejected(self) -> None:
        missing = record()
        missing["Modal_Price"] = ""
        with self.assertRaisesRegex(NormalizationError, "modal_price"):
            normalize_record(missing)
        invalid_date = record()
        invalid_date["Arrival_Date"] = "yesterday"
        with self.assertRaisesRegex(NormalizationError, "arrival_date"):
            normalize_record(invalid_date)

    def test_unit_conversion_is_exact(self) -> None:
        self.assertEqual(str(modal_price_per_kg("2500")), "25")
        self.assertEqual(str(modal_price_per_kg("2501.25")), "25.0125")


class AdapterTests(unittest.TestCase):
    def test_retries_rate_limit_and_malformed_json_without_logging_secret(self) -> None:
        secret = "never-print-this-key"
        responses: list[object] = [
            urllib.error.HTTPError(
                "https://example.invalid/?api-key=" + secret, 429, "limited", {}, None
            ),
            Response(b"not-json"),
            Response(b'{"total": 1, "records": [{"District": "Mysuru"}]}'),
        ]
        sleeps: list[float] = []

        def opener(request: urllib.request.Request, timeout: float) -> Response:
            result = responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result  # type: ignore[return-value]

        adapter = DataGovInAdapter(
            base_url="https://example.invalid/resource",
            base_delay=0.1,
            opener=opener,
            sleep=sleeps.append,
        )
        page = adapter.fetch_page("configured-resource", secret, 0, 10)
        self.assertEqual(len(page.records), 1)
        self.assertEqual(page.total, 1)
        self.assertEqual(sleeps, [0.1, 0.2])
        self.assertNotIn(secret, repr(page))

    def test_failure_message_redacts_api_key(self) -> None:
        secret = "secret-value"

        def opener(request: urllib.request.Request, timeout: float) -> Response:
            raise urllib.error.HTTPError(request.full_url, 403, "denied", {}, None)

        adapter = DataGovInAdapter(opener=opener, sleep=lambda _: None)
        with self.assertRaises(AdapterError) as caught:
            adapter.fetch_page("resource", secret, 0, 10)
        self.assertNotIn(secret, str(caught.exception))


class IngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.tempdir.name) / "prices.sqlite3")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_resumes_pages_atomically_and_deduplicates(self) -> None:
        first_page = Page([record("01/12/2026") , record("02/12/2026")], total=4)
        interrupted = FakeAdapter([first_page, RuntimeError("network interrupted")])
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            ingest(self.database, interrupted, "resource", "test-key", limit=2)
        checkpoint = self.database.checkpoint("resource")
        self.assertEqual(checkpoint["next_offset"], 2)
        self.assertFalse(checkpoint["complete"])

        remaining = FakeAdapter(
            [
                Page([record("03/12/2026"), record("04/12/2026")], total=4),
            ]
        )
        result = ingest(self.database, remaining, "resource", "test-key", limit=2)
        self.assertTrue(result["complete"])
        self.assertEqual(remaining.calls[0][2:], (2, 2))
        self.assertEqual(len(self.database.prices()), 4)
        self.assertEqual(self.database.checkpoint("resource")["next_offset"], 4)

        repeated = FakeAdapter([Page([record("01/12/2026")], total=1)])
        self.assertTrue(ingest(self.database, repeated, "resource", "test-key")["complete"])
        self.assertEqual(repeated.calls[0][2:], (0, 1000))
        self.database.commit_page(
            "resource", [normalize_record(record("01/12/2026", "2600"))],
            4, 4, True, "2026-12-30T00:00:00+00:00",
        )
        self.assertEqual(len(self.database.prices()), 4)
        changed = next(row for row in self.database.prices() if row["arrival_date"] == "2026-12-01")
        self.assertEqual(changed["modal_price"], "2600")

    def test_bad_upstream_row_is_rejected_without_stalling_checkpoint(self) -> None:
        bad_record = record()
        bad_record["Modal_Price"] = "sensitive-upstream-value"
        adapter = FakeAdapter(
            [
                Page([record("01/12/2026"), bad_record], total=3),
                Page([record("03/12/2026")], total=3),
            ]
        )

        result = ingest(self.database, adapter, "resource", "test-key", limit=2)

        self.assertTrue(result["complete"])
        self.assertEqual(result["rejected_count"], 1)
        self.assertEqual(result["rejected_reason"], "modal_price must be a valid number")
        self.assertNotIn("sensitive-upstream-value", repr(result))
        self.assertEqual([call[2] for call in adapter.calls], [0, 2])
        self.assertEqual(self.database.checkpoint("resource")["next_offset"], 3)
        self.assertEqual(
            [row["arrival_date"] for row in self.database.prices()],
            ["2026-12-03", "2026-12-01"],
        )

    def test_smoke_mode_makes_one_limit_ten_request(self) -> None:
        adapter = FakeAdapter([Page([record()], total=1)])
        result = smoke_test(adapter, "resource", "private")
        self.assertEqual(result["records_returned"], 1)
        self.assertEqual(adapter.calls, [("resource", "private", 0, 10)])

    def test_observation_and_checkpoint_roll_back_together(self) -> None:
        invalid = normalize_record(record())
        invalid["state"] = None
        with self.assertRaises(sqlite3.IntegrityError):
            self.database.commit_page(
                "resource", [invalid], 1, 1, True, "2026-12-30T00:00:00+00:00"
            )
        self.assertEqual(self.database.checkpoint("resource")["next_offset"], 0)
        self.assertEqual(self.database.prices(), [])


class CoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.directory = Path(self.tempdir.name)
        self.database = Database(self.directory / "prices.sqlite3")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_missing_baseline_is_an_explicit_blocker(self) -> None:
        report = coverage_report(self.database, None)
        self.assertEqual(report["status"], "configuration_blocker")
        self.assertIn("KARNATAKA_DISTRICTS_FILE", report["blocker"])

    def test_matches_configured_baseline_dynamically(self) -> None:
        baseline = [f"District {index:02}" for index in range(1, 29)]
        config = self.directory / "baseline.json"
        config.write_text(json.dumps({"districts": baseline}), encoding="utf-8")
        observed = normalize_record(record())
        observed["district"] = " district-01 "
        self.database.commit_page("source", [observed], 1, 1, True, "now")
        report = coverage_report(self.database, config)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["matched_count"], 1)
        self.assertEqual(report["matched"], ["District 01"])
        self.assertEqual(report["missing"][0], "District 02")
        self.assertEqual(report["unexpected"], [])

    def test_baseline_must_contain_28_unique_entries(self) -> None:
        config = self.directory / "short.json"
        config.write_text(json.dumps({"districts": ["One"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "exactly 28"):
            load_district_baseline(config)


class FreshnessAndUiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.tempdir.name) / "prices.sqlite3")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_stale_and_current_observations(self) -> None:
        self.assertEqual(price_status("2026-12-27", date(2026, 12, 30)), "current")
        self.assertEqual(price_status("2026-12-26", date(2026, 12, 30)), "stale")
        self.assertEqual(price_status("2026-12-31", date(2026, 12, 30)), "future")

    def test_server_rendered_ui_has_no_data_stale_and_units(self) -> None:
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            create_handler(self.database, None, lambda: date(2026, 12, 30)),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/"
        try:
            with urllib.request.urlopen(url) as response:
                empty_html = response.read().decode()
            self.assertIn("No price observations", empty_html)
            self.assertIn("Coverage unavailable", empty_html)

            self.database.commit_page(
                "source", [normalize_record(record("20/12/2026"))], 1, 1, True, "now"
            )
            with urllib.request.urlopen(url) as response:
                html = response.read().decode()
            self.assertIn("Stale", html)
            self.assertIn("₹2,500.00 / quintal", html)
            self.assertIn("₹25.00 / kg", html)
            with urllib.request.urlopen(url + "api/prices?district=Mysuru&crop=Ragi") as response:
                api_response = json.loads(response.read())
            self.assertEqual(api_response["status"], "ok")
            self.assertEqual(api_response["records"][0]["freshness"], "stale")
            self.database.commit_page(
                "source", [normalize_record(record("31/12/2026"))], 2, 2, True, "now"
            )
            with urllib.request.urlopen(url) as response:
                future_html = response.read().decode()
            self.assertIn('class="status future"', future_html)
            self.assertIn("Future-dated", future_html)
            with urllib.request.urlopen(url + "api/prices?district=Mysuru&crop=Ragi") as response:
                future_response = json.loads(response.read())
            self.assertEqual(future_response["records"][0]["freshness"], "future")
            with urllib.request.urlopen(url + "api/prices?district=Unknown") as response:
                empty_response = json.loads(response.read())
            self.assertEqual(empty_response["status"], "no_data")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
