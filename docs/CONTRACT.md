# Data and runtime contract

## Upstream adapter boundary

`ResourceAdapter.fetch_page(resource_id, api_key, offset, limit)` returns a
`Page(records, total)`. `DataGovInAdapter` currently sends an HTTPS GET to the
configured data.gov.in resource endpoint with `api-key`, `format=json`,
`offset`, and `limit`. It expects a JSON object with a list-valued `records`
array containing objects and an optional integer-like `total`.

The resource identifier is supplied only through `DATA_GOV_RESOURCE_ID`.
`DATA_GOV_API_KEY` is read as a process environment secret and is never included
in application output or error messages. A production deployment must verify
the currently active resource ID, field labels, API response shape, API terms,
and unit convention before connecting this seam to live data. No candidate
resource ID, field filter, or remote contract is asserted as verified here.
Only HTTPS should be used for the real upstream.

The adapter retries HTTP 429 and 5xx responses, connection errors, and malformed
JSON with bounded exponential delay (three attempts by default). Other HTTP
errors fail immediately with a sanitized message. The CLI smoke command issues
exactly one offset-zero request with `limit=10`, reports only its count/total,
and does not write observations.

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

SQLite is the local source of truth in this implementation. It is not an
approved cloud production store and has no multi-host coordination, backup,
retention, access-control, or deployment hardening.
In particular, the scheduled GitHub-hosted runner is ephemeral and does not
retain its SQLite database between runs. That workflow is a smoke/ingestion
demonstration, not a durable daily collection deployment.

## Query/UI and freshness

The dashboard and `/api/prices` support exact case-insensitive district and
commodity filters. Results show the source modal amount as ₹/quintal and derive
₹/kg by dividing by 100. A record is marked stale when its reported arrival
date is more than three calendar days before the current date and future-dated
when the reported arrival date is after the current date. Future-dated records
are not labeled current. Empty filters return an explicit no-data state. This
is a freshness heuristic, not a claim that a market has reported on time.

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
