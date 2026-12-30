# Data and runtime contract

## Upstream adapter boundary

`ResourceAdapter.fetch_page(resource_id, api_key, offset, limit, filters)`
returns a `Page(records, total)`. `DataGovInAdapter` sends an HTTPS GET to the
configured data.gov.in resource endpoint with `api-key`, `format=json`,
`offset`, and `limit`. It accepts only the documented filters and encodes them
as `filters[State]`, `filters[District]`, `filters[Commodity]`, and
`filters[Arrival_Date]`. Ingestion defaults to `filters[State]=Karnataka`.
The response is expected to be a JSON object with a list-valued `records`
array containing objects and an optional integer-like `total`.

The resource identifier can be overridden through `DATA_GOV_RESOURCE_ID`; the
default documented resource is
`35985678-0d79-46b4-9ed6-6f13308a1d24`.
`DATA_GOV_API_KEY` is read as a process environment secret and is never included
in application output or error messages. The public documentation's sample test
key is not configured or embedded. The live response shape and unit convention
still need validation with the account's API key. Only HTTPS is used for the
real upstream.

The adapter retries HTTP 429 and 5xx responses, connection errors, and malformed
JSON with bounded exponential delay (three attempts by default). Other HTTP
errors fail immediately with a sanitized message. The CLI smoke command issues
exactly one offset-zero request with `limit=10`, reports only its count/total,
and does not write observations. Filters use the documented case-sensitive
field labels.

## Normalized records and durable local state

Required incoming fields, normalized to lowercase snake case, are `state`,
`market`, `commodity`, `arrival_date`, and `modal_price`. `district`, `variety`,
`grade`, `min_price`, and `max_price` are optional. Arrival dates accept
`DD/MM/YYYY`, `DD-MM-YYYY`, or ISO `YYYY-MM-DD` and are stored as ISO dates.
Prices are finite, non-negative decimal strings; missing modal prices are
rejected, never imputed. The source must be verified to express prices in
INR/quintal before interpreting them as such.

Observation identity is SHA-256 over lowercased, trimmed
`state|district|market|commodity|variety|grade|arrival_date`. Each page's
observation upserts and its next-offset/total/completion checkpoint are written
in the same SQLite transaction. An interrupted run resumes at that offset;
replaying a page is idempotent by identity. Empty pages or a reached reported
total finish a run. A later invocation after completion starts a new full pass
so daily runs can see updates; only an incomplete run resumes an existing
checkpoint. This can reread the complete resource every day. The offset scheme
depends on stable upstream ordering and is not a substitute for a
source-supported cursor. Records that fail normalization are skipped
individually while valid rows and the page checkpoint commit together. The
ingest result reports the rejected-row count and first field-level rejection
reason; it does not include rejected payloads.

SQLite is the source of truth. Deployed instances must point `MANDI_DB_PATH` at
a persistent mounted volume and run as a single writer. The scheduled GitHub
workflow calls a protected app endpoint one page at a time so observations and
checkpoints are committed to the app's database rather than an ephemeral
runner filesystem.

## Query/UI and freshness

The dashboard and `/api/prices` support case-insensitive district and commodity
filters. `Tumkur`, `Tumakur`, and `Tumakuru` are recognized as spellings of the
same district for searches and coverage matching; source spellings are retained
in returned records. Other district names are matched exactly, without fuzzy
resolution. `/api/crops?district=...` returns all distinct commodities stored
for the district, independent of the paginated price-record limit; the
dashboard exposes those names as crop suggestions and a list. Leaving the crop
filter blank returns price observations for all crops in the selected district.
Results show the source modal amount as ₹/quintal and derive ₹/kg by dividing
by 100. Freshness uses the Asia/Kolkata calendar date. A record is
marked stale when its reported arrival date is more than three calendar days
before that date and future-dated when the reported arrival date is later.
Future-dated records are not labeled current. Empty filters return an explicit
no-data state. This is a freshness heuristic, not a claim that a market has
reported on time.

## Redis cache and deployment

Set `REDIS_URL` only in the deployment's secret environment. The cache accepts
TLS `rediss://` URLs only, uses a five-minute TTL, and stores query results;
SQLite remains authoritative. Redis errors are sanitized and queries fall
back to SQLite. The app exposes `main:app` for ASGI deployment. Its runtime
dependencies include `fastapi[standard]`, which supplies the FastAPI CLI used
by the Cloud runner. Configure
`MANDI_INGEST_TOKEN` as an app secret and the same secret in GitHub Actions;
`POST /internal/ingest` requires its bearer token and processes one
Karnataka-filtered page per request.

## District coverage configuration

`KARNATAKA_DISTRICTS_FILE` points to UTF-8 JSON containing a `districts` array
of exactly 28 unique non-empty strings. No baseline is bundled because the
authoritative district membership and spelling were not supplied or verified.
Missing/invalid configuration produces `configuration_blocker`, including from
the coverage endpoint, rather than fabricated names or zero-coverage claims.
Observed Karnataka districts are compared using case-insensitive
alphanumeric-only keys. The report lists matched, missing, and unexpected
source names. This is name matching, not fuzzy matching or legal boundary
validation.
