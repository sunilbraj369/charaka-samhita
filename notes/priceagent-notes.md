# Price Agent: workflow notes

## Goal
Build a workflow agent that retrieves variety-wise daily market prices from [data.gov.in](https://www.data.gov.in/resource/variety-wise-daily-market-prices-data-commodity#api), processes records in batches, and produces useful commodity-market reports and cautious forecasts for Indian farmers.

## Data source and pagination
- **Primary Endpoints:**
  - Variety-wise daily/historical dataset (`35985678-0d79-46b4-9ed6-6f13308a1d24`, Title-Case keys: `State`, `District`, `Market`, `Commodity`, `Variety`, `Grade`, `Arrival_Date`, `Min_Price`, `Max_Price`, `Modal_Price`).
  - Current daily rolling snapshot (`9ef84268-d588-465a-a308-a864a43d0070`, lowercase keys).
  - The documented resource API accepts `filters[State]`, `filters[District]`, `filters[Commodity]`, and `filters[Arrival_Date]`, in addition to `api-key`, `format`, `offset`, and `limit`. The test API key displayed in public documentation is not an application credential; configure an account key as a secret.
  - Verify active resource IDs and filter names on the data.gov.in API tab before execution; normalize all incoming keys to lowercase `snake_case` immediately on ingestion.
- **Auth & Pagination:**
  - Read `DATA_GOV_API_KEY` from environment variables and pass as `api-key` with `format=json`.
  - Smoke-test with `limit=10`, then scale to `limit=1000` with increasing `offset` (`0, 1000, 2000, ...`) for production runs to minimize HTTP round-trips.
  - Stop when `records` is empty or `offset >= total`. Handle HTTP 429/5xx and malformed JSON with bounded exponential backoff retries.
- **Validation & Deduplication:**
  - Validate required fields (`state`, `market`, `commodity`, `arrival_date`, `modal_price`), parse `DD/MM/YYYY` dates to ISO-8601 (`YYYY-MM-DD`), and confirm units (`INR/quintal`). Do not silently impute missing prices.
  - Compute deterministic record ID: `sha256(lower(trim(state|district|market|commodity|variety|grade|iso_date)))`.
  - Persist raw/normalized batches to durable cold storage (Parquet/SQL) as the system of record alongside Redis.

## Cache and Redis data model
Use Redis Cloud as a fast cache, time-series index, and processing store—not as the permanent source of truth. Load Redis URL/credentials from environment variables and enforce TLS.

- **Redis Hashes / RedisJSON (`mandi:record:{record_id}`):** Store normalized records with `source_resource_id`, `arrival_date`, and `ingested_at` UTC timestamp. Apply TTLs aligned to Redis Cloud memory limits.
- **RedisTimeSeries (`mandi:ts:{state}:{market}:{commodity}:{variety}:{price_type}`):** Store numeric series (`min_price`, `max_price`, `modal_price`) using `arrival_date` (midnight IST epoch ms) as timestamp. Set `DUPLICATE_POLICY LAST` to handle same-day mandi revisions cleanly.
- **Sorted Sets (`mandi:idx:date:{YYYY-MM-DD}`):** Index `record_id` values by date for fast daily report slicing.
- **Checkpoints (`mandi:checkpoint:{resource_id}:{YYYY-MM-DD}`):** Track `last_offset`, `total_count`, and completion state so interrupted batches resume idempotently and support safe backfills.
- **Redis Vector Search:** Reserve strictly for fuzzy/semantic matching of commodity or mandi names (e.g., mapping local farmer crop names to Agmarknet master strings)—never for time-series forecasting.

## Reporting and analysis
Generate reports with explicit date ranges, units (`₹/quintal` and derived `₹/kg`), mandi coverage counts, and data-quality/missing-arrival notes:
- Price changes (1d, 7d, 30d) and trends by commodity, variety, and market.
- Cross-market and cross-state modal price comparisons (highlighting transport/arbitrage spreads).
- Intra-day min/max/modal price spreads and observed volatility.
- Current vs. historical seasonal baselines, flagging sparse or delayed APMC reporting.

## Forecasting guardrails
- Label all projections explicitly as **statistical estimates**, stating the forecast horizon, model/method, and backtest error metrics (e.g., MAE/MAPE on held-out historical windows).
- Never present forecasts as guarantees or personalized financial/selling advice.
- Account for crop seasonality and sparse/revised observations; report confidence intervals and refuse extrapolation when historical density is insufficient.
