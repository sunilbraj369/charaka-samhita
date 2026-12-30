# Charaka Samhita

Food when consumed without thought can be poisonous. The same when eaten with
discrimination is the nectar of life.

## Local mandi-price tracker

This repository includes a small Python-standard-library demonstration for
collecting and viewing observed mandi prices. SQLite is the durable **local**
system of record. It has not been reviewed or approved as a cloud production
database. There is no live data fetch unless the caller explicitly configures
the resource identifier and API key; no resource ID is assumed current or
verified by this project.

### Run locally

Python 3.11 or newer is recommended. No third-party packages are needed.

```sh
python -m unittest discover -v
python -m mandi.cli serve
```

Open <http://127.0.0.1:8000/>. The database defaults to
`data/mandi.sqlite3`; set `MANDI_DB_PATH` or pass `--db` before a subcommand to
choose another path. The dashboard and JSON query endpoint are read-only:

- `/` — accessible server-rendered table with district/crop filters and
  explicit no-data/current/stale/future-dated states.
- `/api/prices?district=...&crop=...` — matching observations and freshness.
- `/api/coverage` — source-to-baseline district coverage, or a configuration
  blocker response.

Prices are stored and displayed as INR per quintal. The displayed INR/kg figure
is derived by dividing the modal INR/quintal amount by 100, not an independent
market quote. Stale means the reported arrival date is over three days old;
future-dated observations are labeled separately and are not treated as current.

### Configure a source

Verify the active dataset and its API contract on data.gov.in before use, then
set both values in the process environment (never in source code):

```sh
export DATA_GOV_RESOURCE_ID='verified-resource-id'
export DATA_GOV_API_KEY='your-api-key'
python -m mandi.cli smoke
python -m mandi.cli ingest
```

`smoke` makes one request with `limit=10` and does not persist the response.
`ingest` reads pages, defaults to `limit=1000`, and resumes from the SQLite
checkpoint. See [the adapter and storage contract](docs/CONTRACT.md) for the
expected response shape and operational limits. Do not paste credentials into
issue comments, logs, or command history. The application does not print the
key, but the upstream API necessarily receives it over HTTPS.

### District coverage

Coverage requires a separately maintained, authoritative baseline. Set
`KARNATAKA_DISTRICTS_FILE` to a JSON file shaped as
`{"districts": ["...", "..."]}` containing exactly 28 unique district names.
This project deliberately does not supply or invent that list. Until configured,
coverage displays a configuration blocker rather than implying complete
coverage. Comparison is deterministic case-insensitive alphanumeric-name
matching, not fuzzy geographic entity resolution.

### Scheduled ingestion

`.github/workflows/mandi-ingestion.yml` runs at 13:30 UTC daily and supports
manual dispatch. Configure repository variable `DATA_GOV_RESOURCE_ID` only
after verifying the active resource; configure secret `DATA_GOV_API_KEY`.
The workflow runs the unit suite and smoke request before ingestion. It does
not configure a district baseline or deploy a web server. GitHub-hosted runners
are ephemeral, so the workflow's local SQLite database/checkpoint does not
survive between scheduled runs; durable recurring collection requires a
persistent local runner/volume or an explicitly approved persistent store.

## Scope and limitations

- Source fields and current resource IDs have not been verified against a live
  data.gov.in resource here. The adapter accepts the generic `records` plus
  optional `total` JSON shape and does not claim a candidate ID is correct.
- Pagination checkpoints and observations commit in one SQLite transaction
  per page; interruption resumes at the next offset. Replayed records upsert
  using a stable hash of market/day identity fields. Upstream offset ordering
  and same-day correction semantics remain source-contract assumptions. A
  subsequent completed run starts a fresh full pass; this is intentionally
  simple but may reread a large dataset and is not an incremental cursor.
- No forecasts, price recommendations, Redis, cloud database, or data export
  are implemented. Do not use this local prototype as a production service.

## Pull request quality gates

Pull requests targeting `main` must complete the phase evidence in
`.github/pull_request_template.md`. The `PR quality gates` workflow reports
stable required-check names for Plan, Implementation, Verification, Security,
and Deployment.

- Plan and Implementation evidence is checked from the PR body.
- Verification runs the Python unit suite and byte-compilation.
- Security reviews PR evidence and scans source text for likely embedded credentials.
- Deployment starts the local server and uploads a PR preview artifact containing
  the dashboard HTML, price JSON, and coverage JSON.
- Repository administrators should require these five checks in the `main`
  branch protection/ruleset settings.
