from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .adapter import AdapterError, DataGovInAdapter, configured_credentials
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
    commands.add_parser("smoke", help="make exactly one upstream request with limit=10")
    ingest_parser = commands.add_parser("ingest", help="resume paginated ingestion")
    ingest_parser.add_argument("--limit", type=int, default=1000)
    serve_parser = commands.add_parser("serve", help="run the server-rendered dashboard")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8000)
    commands.add_parser("coverage", help="report coverage against the configured baseline")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    database = Database(Path(args.db))
    if args.command == "serve":
        serve(database, args.host, args.port, os.environ.get("KARNATAKA_DISTRICTS_FILE"))
        return 0
    if args.command == "coverage":
        result = coverage_report(database, os.environ.get("KARNATAKA_DISTRICTS_FILE"))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "ok" else 2

    try:
        resource_id, api_key = configured_credentials()
        adapter = DataGovInAdapter()
        if args.command == "smoke":
            result = smoke_test(adapter, resource_id, api_key)
        else:
            result = ingest(database, adapter, resource_id, api_key, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (AdapterError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
