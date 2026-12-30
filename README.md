# Charaka Samhita

Food when consumed without thought can be poisonous. The same when eaten with
discrimination is the nectar of life.

## Local mandi-price tracker

This repository includes a Python web app for collecting and viewing observed
mandi prices. SQLite is the system of record; Redis is an optional short-lived
query cache. A deployed SQLite database must live on a persistent mounted
volume. Live ingestion requires a configured resource identifier and API key.

### Run locally

Python 3.11 or newer is recommended.

```sh
python -m pip install -r requirements-dev.txt
python -m unittest discover -v
uvicorn main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000/>. FastAPI Cloud should load `main:app`; runtime
dependencies include `fastapi[standard]` because its runner invokes the FastAPI
CLI. The
database defaults to `data/mandi.sqlite3`; set `MANDI_DB_PATH` to a persistent
volume path in a deployed environment. The dashboard and JSON query endpoint
are read-only:

- `/` — accessible server-rendered table with district/crop filters and
  explicit no-data/current/stale/future-dated states.
- `/api/prices?district=...&crop=...` — matching observations and freshness.
- `/api/crops?district=...` — all distinct commodities with stored observations
  for that district. Leave `crop` blank in the dashboard to show all its price
  observations.
- `/api/coverage` — source-to-baseline district coverage, or a configuration
  blocker response.

Prices are stored and displayed as INR per quintal. The displayed INR/kg figure
is derived by dividing the modal INR/quintal amount by 100, not an independent
market quote. Freshness uses the Asia/Kolkata calendar date. Observations are
stale when their arrival date is over three days old; future-dated observations
are labeled separately and are not treated as current.

### Configure a source

Configure the resource ID and API key in the server environment, never in
source code. The supplied resource documentation lists `filters[State]`,
`filters[District]`, `filters[Commodity]`, and `filters[Arrival_Date]`.
Ingestion defaults to `filters[State]=Karnataka`; optional CLI filters can
narrow the request:

```sh
export DATA_GOV_RESOURCE_ID='verified-resource-id'
export DATA_GOV_API_KEY='your-api-key'
python -m mandi.cli smoke --state Karnataka --district Mysuru --commodity Ragi
python -m mandi.cli ingest --state Karnataka
```

`smoke` makes one request with `limit=10` and does not persist the response.
`ingest` reads pages, defaults to `limit=1000`, and resumes from the SQLite
checkpoint. See [the adapter and storage contract](docs/CONTRACT.md) for the
request shape and operational limits. The API key is sent to data.gov.in over
HTTPS and is not included in application output or error messages.

### Redis cache

Redis is optional. Set `REDIS_URL` to a TLS URL (`rediss://`) in the app's
secret environment to enable a five-minute query cache. SQLite remains the
source of truth; Redis failures fall back to SQLite and emit sanitized
warnings. Rotate any Redis credential that has been exposed and configure the
replacement as a FastAPI Cloud secret. Never commit or paste secret values.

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
manual dispatch. Configure the app with `DATA_GOV_RESOURCE_ID`,
`DATA_GOV_API_KEY`, `MANDI_INGEST_TOKEN`, `REDIS_URL`, and a persistent
`MANDI_DB_PATH`. Configure repository variable `MANDI_API_BASE_URL` and secret
`MANDI_INGEST_TOKEN` with the same generated ingest token. The workflow calls
the protected `/internal/ingest` endpoint one page at a time. The API key stays
in the app environment, and SQLite checkpoints persist on the app volume.

## Scope and limitations

- This implementation follows the resource ID and filter names supplied from
  data.gov.in documentation. Live authorization and response shape still need
  validation with the account's provisioned API key; no live fetch is claimed.
- Pagination checkpoints and observations commit in one SQLite transaction
  per page; interruption resumes at the next offset. Replayed records upsert
  using a stable hash of market/day identity fields. Upstream offset ordering
  and same-day correction semantics remain source-contract assumptions. A
  subsequent completed run starts a fresh full pass; this is intentionally
  simple but may reread a large dataset and is not an incremental cursor.
- SQLite persistence, single-instance deployment, backup, and retention depend
  on the selected hosting plan and mounted volume. Redis is only a cache and
  may serve a query result for up to five minutes after ingestion.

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
