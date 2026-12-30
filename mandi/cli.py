from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .adapter import AdapterError, DataGovInAdapter, configured_credentials
from .cache import create_price_cache
from .service import coverage_report, ingest, smoke_test
from .storage import Database
from .web import serve


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local, resumable mandi-price collector")
    parser.add_argument(
        "--db", default=os.environ.get("MANDI_DB_PATH", "data/mandi.sqlite3"),
        help="SQLite system-of-record path (default: data/mandi.sqlite3)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    smoke_parser = commands.add_parser("smoke", help="make exactly one upstream request with limit=10")
    _add_filters(smoke_parser)
    ingest_parser = commands.add_parser("ingest", help="resume paginated ingestion")
    ingest_parser.add_argument("--limit", type=int, default=1000)
    _add_filters(ingest_parser)
    serve_parser = commands.add_parser("serve", help="run the server-rendered dashboard")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8000)
    commands.add_parser("coverage", help="report coverage against the configured baseline")
    return parser


def _add_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state", default="Karnataka")
    parser.add_argument("--district")
    parser.add_argument("--commodity")
    parser.add_argument("--arrival-date")


def _request_filters(args: argparse.Namespace) -> dict[str, str]:
    values = {
        "State": args.state,
        "District": args.district,
        "Commodity": args.commodity,
        "Arrival_Date": args.arrival_date,
    }
    return {key: value for key, value in values.items() if value}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    database = Database(Path(args.db))
    if args.command == "serve":
        try:
            cache = create_price_cache()
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        serve(
            database,
            args.host,
            args.port,
            os.environ.get("KARNATAKA_DISTRICTS_FILE"),
            cache,
        )
        return 0
    if args.command == "coverage":
        result = coverage_report(database, os.environ.get("KARNATAKA_DISTRICTS_FILE"))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "ok" else 2

    try:
        resource_id, api_key = configured_credentials()
        adapter = DataGovInAdapter()
        filters = _request_filters(args)
        if args.command == "smoke":
            result = smoke_test(adapter, resource_id, api_key, filters)
        else:
            result = ingest(
                database, adapter, resource_id, api_key, limit=args.limit, filters=filters
            )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (AdapterError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
