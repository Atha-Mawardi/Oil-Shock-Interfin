# Invezgo API limits (Advance plan)

## Rate limit (HTTP 429)

**Message:** `ThrottlerException: Too Many Requests`

**API description:** Exceeded request quota — wait for reset or upgrade plan.

### What the scraper does

- **Minimum gap** between calls (`INVEZGO_PAUSE_SECONDS`, default **1.0s**; CLI `--pause`)
- **Retries** on 429 with exponential backoff + `Retry-After` header (default **8** retries; `--max-retries`)
- **Fewer calls:** monthly mode uses **one request per index** for the full date range (`chunk-years=0`), not one per calendar year

### If you still hit 429

```bash
python scripts/scrape_invezgo_sectoral.py --frequency monthly --all-research-sectors --pause 2.0 --max-retries 12
```

Run sectors one at a time:

```bash
for code in IDXENERGY IDXBASIC IDXINDUST IDXTRANS IDXCYCLIC IDXNONCYC IDXFINANCE; do
  python scripts/scrape_invezgo_sectoral.py --frequency monthly --index "$code" --pause 2
done
```

Cached responses live under `data/cache/invezgo/` — re-runs skip completed windows.

## History limits (not rate limit)

Official API intro (`api-1.yaml` `info.description`):

> Invezgo membatasi data **maksimal 3 tahun kebelakang** untuk **seluruh endpoint**. Untuk kebutuhan data lebih dalam … berlangganan **Enterprise**.

Per-endpoint docs still say **Data Awal: 2010-01-01** on chart endpoints — that is catalog availability, not what Advance can always query.

| Endpoint | Advance behavior (tested) |
|----------|---------------------------|
| Daily `/analysis/chart/index/{code}` | `from` before **~2024-01-01** → HTTP **422** (`Data historis hanya tersedia untuk 3 tahun terakhir… Enterprise`) |
| Daily `/analysis/chart/multi-time/{code}?timeframe=D` | **No 422** for old `from`; returns all bars that exist (**sector indices from ~2021-01-25**) |
| Monthly `/analysis/chart/multi-time/{code}?timeframe=M` | **2010+** accepted; same sector start **~2021** |

**Implication:** For daily sector OHLC back to 2021, use **multi-time `D`**, not `chart/index`. The scraper (`--frequency daily`) uses **multi-time `D`**; cache lives under `data/cache/invezgo/daily_d/`.

**Research panel 2000–2026:** Invezgo has **no oil** series; IDX **sector indices did not exist before ~2021**, so pre-2021 sector columns cannot come from these endpoints regardless of Enterprise.

## Other status codes

| Code | Meaning |
|------|---------|
| 401 | Invalid / missing API key |
| 402 | Feature not on plan (e.g. Enterprise-only) |
| 422 | Bad params or daily history too old |
| 429 | Rate limit |
| 204 | No data for period (empty array) |
