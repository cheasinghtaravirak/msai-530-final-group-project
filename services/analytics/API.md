# Analytics API

Reports, forecasts, sales alerts, reorder suggestions, LLM briefings and the AI analyst (design doc §4.5, §6.2 S5, §9). The web app reaches these through the gateway at `/api/analytics/...`; the paths below are what the service sees after the prefix is stripped.

**Phase** says when an endpoint was built. Every endpoint is live except the ones marked Deferred.

| Phase | Meaning |
|---|---|
| 1 | Skeleton (Nov 23–24) |
| 3 | Selling and stock (Nov 26–27) |
| 4 | Reporting and AI (Nov 28–30) |
| Deferred | Design doc §13.2: in the design, not built |

## Conventions

- Every request carries `Authorization: Bearer <JWT>`. `HQ_ADMIN` sees every branch. `BRANCH_MANAGER` sees only the branches in its token. Asking for another branch returns 403. `CASHIER` has no Analytics access.
- JSON fields are `snake_case`. Money is a 2-decimal string (`"3.40"`). Forecast units are decimal strings too (`"12.40"`), because a forecast is not a whole number.
- Dates are `YYYY-MM-DD` (the branch-local day). Months are `YYYY-MM`. Timestamps are ISO 8601 with the `+07:00` offset.
- Lists return `{"results": [...], "count": n}`. `GET /anomalies` takes `?page=&page_size=` (default 50, max 500); the other lists are not paginated.
- Errors return `{"error": {"code": "...", "message": "...", "details": {}}}`. Common codes: `VALIDATION_ERROR` (400), `NOT_AUTHENTICATED` (401), `PERMISSION_DENIED` (403), `NOT_FOUND` (404), `ALREADY_DECIDED` (409).
- No trailing slashes.
- `status` on report rows is `PROVISIONAL` or `FINAL`. A day becomes `FINAL` 3 days after it ends. A month becomes `FINAL` when all its days are. Today is always `PROVISIONAL` and is read live from the facts.
- `branch_id` `ALL` means the whole company.

## Summary

| Method and path | Who | Phase |
|---|---|---|
| `GET /health` | anyone | 1 |
| `GET /dims/branches` | HQ, manager | 1 |
| `POST /jobs/{job}/run` | HQ | 1 |
| `GET /jobs/runs?job=&limit=` | HQ | 1 |
| `GET /jobs/runs/{run_id}` | HQ | 1 |
| `GET /reports/sales?scope=&branch_id=&grain=&from=&to=` | HQ, manager (company: HQ) | 3 (day, branch), 4 (month, company) |
| `GET /reports/branches/compare?month=` | HQ | 4 |
| `GET /reports/top-skus?branch_id=&from=&to=&limit=` | HQ, manager | 4 |
| `GET /forecasts?branch_id=&sku=` | HQ, manager | 4 |
| `GET /recommendations?branch_id=&status=` | HQ, manager | 4 |
| `POST /recommendations/{id}/decision` | HQ, manager | 4 |
| `POST /recommendations/{id}/explain` | HQ, manager | 4 (Nov 30, LLM) |
| `GET /briefings?branch_id=&date=` | HQ, manager | 4 (Nov 30, LLM) |
| `POST /analyst/ask` | HQ, manager | 4 (Nov 30, LLM) |
| `GET /stock-policies?branch_id=` | HQ | Deferred |
| `PUT /stock-policies` | HQ | Deferred |
| `GET /anomalies?branch_id=&status=` | HQ, manager | 4 |
| `PATCH /anomalies/{id}` | HQ, manager | 4 |

## Phase 1: branches and jobs

### `GET /dims/branches`

Branches as Analytics knows them, copied from `branch.upserted`. A debugging view.

```json
{"results": [{"branch_id": "BR-01", "name": "Riverside", "region": "PHNOM_PENH", "status": "OPEN"}], "count": 1}
```

### `POST /jobs/{job}/run`

Queues a job. `job` is one of `reconcile`, `day_close`, `month_close`, `forecast`, `anomaly_check`, `replenishment`, `briefing` or `nightly`. `nightly` runs `day_close`, `forecast`, `anomaly_check`, `replenishment` and `briefing` in that order and stops at the first failure. The scheduler picks it up within a few seconds. Returns 202 with the run. An unknown job returns 404 `UNKNOWN_JOB` with `details.jobs`.

```json
{
  "run_id": "0b6f…", "job": "nightly", "trigger": "MANUAL", "status": "QUEUED",
  "requested_by": "4c1e…", "message": "",
  "created_at": "2026-11-28T09:12:03+07:00", "started_at": null, "finished_at": null
}
```

`status` is `QUEUED`, `RUNNING`, `DONE` or `FAILED`.

### `GET /jobs/runs?job=&limit=`

The most recent runs first, `limit` defaults to 50 and is capped at 200. This endpoint does not paginate. It also returns the list of job names for the "Run now" buttons.

```json
{"results": [{"run_id": "0b6f…", "job": "nightly", "status": "DONE", "message": "day_close: …", "...": "..."}],
 "jobs": ["anomaly_check", "briefing", "day_close", "forecast", "month_close", "nightly", "reconcile", "replenishment"]}
```

### `GET /jobs/runs/{run_id}`

One run, same shape as above. 404 `NOT_FOUND` if it doesn't exist. The Jobs page polls this after "Run now".

## Reports

### `GET /reports/sales`

| Param | Values |
|---|---|
| `scope` | `branch` (default) or `company` |
| `branch_id` | required when `scope=branch` |
| `grain` | required: `day` or `month` |
| `from`, `to` | inclusive. `YYYY-MM-DD` for `grain=day`, `YYYY-MM` for `grain=month` |

```json
{
  "results": [
    {"period": "2026-11-26", "branch_id": "BR-04", "revenue": "1240.50", "units": 412, "orders": 131, "avg_basket": "9.47", "status": "PROVISIONAL"},
    {"period": "2026-11-25", "branch_id": "BR-04", "revenue": "1188.10", "units": 397, "orders": 126, "avg_basket": "9.43", "status": "PROVISIONAL"}
  ],
  "count": 2
}
```

Revenue and units are net of refunds, counted on the refund day. `orders` counts the distinct orders sold in the period, refunded or not, so a refund lowers revenue and leaves `orders` alone. It is always counted from `fact_sales_line`, never summed from `agg_sales_daily.order_count`, which counts orders per SKU. `avg_basket` is `revenue / orders`, or `"0.00"` with no orders. With `scope=company`, `branch_id` is `ALL` and the numbers are the sum of every branch, so they always match the branch reports.

- `scope=company` is for HQ only (403 for a branch manager) and ignores `branch_id`.
- Rows come newest first and are not paginated. A malformed `from`/`to`, `from` after `to`, or a range that is too long returns 400 `VALIDATION_ERROR`.
- `grain=day`: `from` and `to` default to today, at most 366 days. Today is read live from the facts and always has a row when it is in the range, with zeros before the first sale. A past day has a row once `day_close` (J2) has written its `agg_sales_daily` rows.
- `grain=month`: `from` and `to` default to the current month, at most 24 months. Months come from `agg_sales_monthly`, which holds closed days only, so the current month runs up to yesterday and has no row until its first day is closed. `status` is `FINAL` when every branch's month is final.

### `GET /reports/branches/compare?month=YYYY-MM|all`

One row per branch for the month (design doc §9.1). `month=all` adds up every month: `growth_vs_last_year` is then `null`, and `status` is `PROVISIONAL` while any month is.

```json
{
  "results": [
    {"branch_id": "BR-01", "name": "Riverside", "revenue": "41230.80", "units": 13890, "orders": 4410, "avg_basket": "9.35",
     "growth_vs_last_year": null, "stockout_days": 3, "status": "FINAL"}
  ],
  "count": 5
}
```

`growth_vs_last_year` is a decimal string such as `"0.082"` (8.2%), or `null` when there is no data for the same month last year. The seeded history has only 6 months, so it is `null` in the demo. `stockout_days` counts branch, SKU and day rows with a stockout. HQ only. `month` defaults to the current month, which is `PROVISIONAL` and runs up to yesterday (the last `day_close`). The response also carries the `month` it covers. Rows come biggest revenue first; a branch with no sales that month has no row.

### `GET /reports/top-skus?branch_id=&from=&to=&all=&limit=10`

The best sellers by revenue in the date range. Omit `branch_id` for the company (HQ only). `from` and `to` default to the 30 days ending yesterday. `all=true` ignores `from` and counts every closed day up to `to`. It reads closed days (`agg_sales_daily`), so today is not counted. `limit` is 1–50. `name` and `category_name` are empty for a SKU Analytics hasn't seen in `product.upserted`.

```json
{"results": [{"sku": "COKE-330", "name": "Coca-Cola 330 ml", "category_name": "Beverages", "units": 820, "revenue": "574.00"}], "count": 10}
```

## Forecasts

### `GET /forecasts?branch_id=&sku=`

The latest successful forecast run for one branch and SKU, with the last 56 days of actuals for the chart.

```json
{
  "branch_id": "BR-04", "sku": "COKE-330",
  "run": {"run_id": "7a2d…", "method": "HOLT_WINTERS", "data_cutoff": "2026-11-27", "wape": "0.1840", "baseline_wape": "0.2610"},
  "actuals": [{"date": "2026-11-27", "units": 14}],
  "forecast": [{"target_date": "2026-11-28", "units_low": "9.10", "units_mid": "13.40", "units_high": "17.70"}]
}
```

`method` is the method used for this SKU: `HOLT_WINTERS` (8+ weeks of history), `WEEKDAY_AVG` (2–8 weeks) or `FALLBACK` (region and category average). `wape` is a backtest inside the run: the model is refit with the last 14 days held out and scored on them as weekly totals per SKU (the grain reorders use), over all series. `baseline_wape` scores the "same weekday last week" baseline on the same days (design doc §9.2). The band is 80%. Days without sales are returned as `units: 0`. 404 `NOT_FOUND` when no finished run covers this branch and SKU.

## Recommendations

### `GET /recommendations?branch_id=&status=PENDING`

`status` defaults to `PENDING`. Other values are `APPROVED`, `EDITED`, `REJECTED` and `EXPIRED`. Without `branch_id`, it lists every branch the caller can see (all of them for HQ, the token's branches for a manager). `name` is the product name.

```json
{
  "results": [
    {"recommendation_id": "c0a1…", "run_id": "7a2d…", "branch_id": "BR-04", "sku": "COKE-330", "name": "Coca-Cola 330 ml",
     "type": "REORDER", "suggested_qty": 48, "supplier_id": "5f3b…", "source_branch_id": null,
     "reason": "14d demand 42.0, safety 9.0, on hand 6, on order 0, pack 24", "status": "PENDING", "fallback": false}
  ],
  "count": 12
}
```

`type` is `REORDER` (with `supplier_id`) or `TRANSFER` (with `source_branch_id`). Transfers are deferred: J5 writes only `REORDER` suggestions. `fallback` is true when the forecast failed and the 28-day average was used instead (design doc §11.2). Those suggestions have `run_id: null`. J5 expires every `PENDING` suggestion before writing new ones, so the list always comes from the latest run. J5 makes no suggestions for a `CLOSED` branch.

### `POST /recommendations/{id}/decision`

```json
{"outcome": "EDITED", "final_qty": 36, "note": "Promo ends Friday"}
```

`outcome` is `APPROVED`, `EDITED` or `REJECTED`. `final_qty` is required for `EDITED` and defaults to `suggested_qty` for `APPROVED`; a different `final_qty` with `APPROVED` is a 400 (use `EDITED`). `REJECTED` stores `final_qty` 0 and publishes nothing. A `final_qty` sent in the body is from 1 to 100000, and `note` is at most 500 characters. For `EDITED`, when the SKU has supplier terms, `final_qty` must be a multiple of `pack_size` and at least `min_order_qty`, or the request is a 400 `VALIDATION_ERROR` naming the pack size or the minimum in the message and in `details.final_qty`. `APPROVED` and `EDITED` at a branch that is `CLOSED` return 409 `BRANCH_CLOSED`. `REJECTED` is still allowed there. A manager can only decide for their own branches (403). An unknown id returns 404 `NOT_FOUND`. Returns 201:

```json
{"recommendation_id": "c0a1…", "outcome": "EDITED", "final_qty": 36, "note": "Promo ends Friday",
 "decided_by": "4c1e…", "decided_at": "2026-11-28T08:41:10+07:00"}
```

`APPROVED` and `EDITED` publish `replenishment.approved` in the same transaction, and Inventory creates the purchase order. A recommendation that is no longer `PENDING` returns 409 `ALREADY_DECIDED`.

### `POST /recommendations/{id}/explain`

Returns the stored "Why?" explanation. J7 pre-generates them for the 20 largest pending suggestions per branch. If there isn't one yet, it calls the LLM first, which can take up to a minute per attempt. If the LLM fails twice, a sentence built in code from the same numbers is returned with `status` `FALLBACK` and `model` `TEMPLATE` (the plain `reason` for suggestions made before J5 stored its numbers). 403 for another branch's manager, 404 `NOT_FOUND` for an unknown id.

```json
{"recommendation_id": "c0a1…", "text": "BR-04 is expected to sell about 42 cans over the next 14 days…",
 "status": "OK", "model": "claude-opus-5-5", "created_at": "2026-11-28T00:41:55+07:00"}
```

## Briefings

### `GET /briefings?branch_id=&date=`

The morning briefing for a branch, or for the company with `branch_id=ALL` (HQ only). `date` defaults to today. Returns 404 `NOT_FOUND` if J7 has not run for that day.

```json
{
  "briefing_id": "e19c…", "branch_id": "BR-04", "briefing_date": "2026-11-28",
  "status": "OK", "model": "claude-opus-5-5", "prompt_version": "briefing-v1",
  "output": {"headline": "…", "highlights": ["…", "…", "…"], "risks": ["…"], "actions": ["…"]},
  "created_at": "2026-11-28T00:42:30+07:00"
}
```

With `status` `FALLBACK`, `model` is `TEMPLATE` and the card shows "Automatic summary". Every reply is checked: it must match the shape above, and every number in it must appear in `input_json` (rounding allowed). A failed check is retried once before the template is stored. With `LLM_PROVIDER=fake`, `model` is `fake` and the text is the template, checked the same way. J7 rerun on the same day replaces that day's briefing.

## AI analyst

### `POST /analyst/ask`

Answers a free-text question from the analytics tables the user may see (design doc §9.5). `question` is at most 500 characters. `history` is optional: up to 4 earlier turns, oldest first, so a follow-up question keeps its context. In a turn, `question` is at most 500 characters and `answer` at most 4000. A body that breaks these limits returns the usual 400 `VALIDATION_ERROR` as plain JSON, before any stream starts.

```json
{"question": "Which branch sold the most last week?",
 "history": [{"question": "How did BR-01 do yesterday?", "answer": "BR-01 made 1330.41 from 141 orders."}]}
```

The reply streams as NDJSON (`application/x-ndjson`), one JSON object per line: a `step` line as each tool starts, then one `answer` line, or an `error` line if the request fails.

```json
{"type": "step", "tool": "sales_history"}
{"type": "answer", "answer": "BR-01 sold the most last week: 9870.25 from 1012 orders.", "status": "OK",
 "model": "claude-opus-5-5", "latency_ms": 14200, "tools_used": ["sales_history"], "charts": []}
```

Claude can only call the read-only tools listed in the design doc, each limited to the user's branches. Every number in `answer` and `charts` must appear in a tool result, the question or today's date. A failed check is retried once; then `status` is `REFUSED` and `answer` is a fixed sentence asking for a narrower question. `charts` holds at most 2 chart specs (`kind`, `title`, `unit`, `x_label`, `y_label`, `categories`, `series`, `points`) that the web app draws under the answer. Each of the two attempts is cut off after 55 seconds; if both time out or fail, the reply is the same `REFUSED` answer. The analyst always uses Claude (`CLAUDE_MODEL`), whatever `LLM_PROVIDER` is set to.

## Stock policies (deferred)

Not built. J5 uses a 95% service level and a 1-day review period for every branch and category, unless a `stock_policy` row says otherwise.

### `GET /stock-policies?branch_id=`

```json
{"results": [{"branch_id": "BR-04", "category_id": "9d2e…", "category_name": "Beverages", "service_level": "0.950", "review_days": 1}], "count": 10}
```

### `PUT /stock-policies`

Creates or replaces the policy for one branch and category. Returns the saved row. `service_level` must be between 0 and 1.

```json
{"branch_id": "BR-04", "category_id": "9d2e…", "service_level": "0.975", "review_days": 2}
```

## Sales alerts

J4 `anomaly_check` runs in the nightly chain after the forecast. It flags a branch and SKU that sold below the forecast's `units_low` on both of the last two days (yesterday and the day before). Each day is judged against the latest finished forecast made before that day (`data_cutoff` earlier than the day). A day without sales counts as 0 units. A forecast with `units_low` 0 expects nothing and never raises an alert. Closed branches are skipped. One alert is written per pair for yesterday. `days_below` counts the days in a row below the band, back from yesterday, up to 7. A rerun for the same day updates an `OPEN` alert and leaves a `CHECKED` or `DISMISSED` one alone, so it never duplicates or reopens one.

### `GET /anomalies?branch_id=&status=OPEN`

`status` defaults to `OPEN`. Other values are `CHECKED` and `DISMISSED`. Without `branch_id`, it lists every branch the caller can see (all of them for HQ, the token's branches for a manager). Newest `sale_date` first, then the longest run of days below. Paginated with `?page=&page_size=`. `name` is the product name. `expected_low` is the forecast's `units_low` for that day.

```json
{
  "results": [
    {"anomaly_id": "3f8c…", "run_id": "7a2d…", "branch_id": "BR-04", "sku": "COKE-330", "name": "Coca-Cola 330 ml",
     "sale_date": "2026-11-29", "actual_units": 1, "expected_low": "6.40", "days_below": 3, "status": "OPEN"}
  ],
  "count": 4
}
```

### `PATCH /anomalies/{id}`

```json
{"status": "CHECKED"}
```

`status` is `CHECKED` (the manager looked and fixed or explained it) or `DISMISSED` (not a problem). Any other value is a 400. A manager can only close alerts for their own branches (403). Returns 200 with the alert in the shape above. An unknown id returns 404 `NOT_FOUND`.

## Events

| | Topics |
|---|---|
| Consumes | `branch.upserted`, `product.upserted`, `supplier_terms.changed`, `order.completed`, `order.refunded`, `stock.adjusted` |
| Publishes | `replenishment.approved` |

Handlers in Phase 2:

- `branch.upserted` upserts `dim_branch`, and `product.upserted` upserts `dim_product`.
- `supplier_terms.changed` keeps one `supplier_terms` row per SKU, for the preferred supplier only. An event with `is_preferred: false` deletes the row only if it still belongs to that supplier. An event with `is_preferred: true` is ignored if the row was written by a newer event. So a supplier swap ends with the new supplier, whatever order the two suppliers' events arrive in.

`calendar` holds every day from 2025-01-01 to 2027-12-31 (`weekday` is ISO, Monday = 1). `is_holiday` is false everywhere for now.

Handlers in Phase 3:

- `order.completed` inserts one `SALE` row per line into `fact_sales_line`, and `order.refunded` one `REFUND` row per line with negative `qty` and `net_amount`, dated `refund_date`. Both use `ON CONFLICT DO NOTHING` on `(order_id, line_no, entry_type)` and mark `(branch_id, sale_date)` in `dirty_day`.
- `stock.adjusted` upserts `stock_current` only when the event's `version` is newer than the stored one.

Jobs in Phase 3:

- `day_close` (J2) recomputes `agg_sales_daily` for every day in `dirty_day` and for yesterday, clears those markers in the same transaction, writes yesterday's `fact_stock_daily` from `stock_current`, and marks days more than 3 days old `FINAL`. It then recomputes `agg_sales_monthly` for the months those days fall in.
- `month_close` (J6) recomputes `agg_sales_monthly` for every month that has daily rows. A month is `FINAL` when it has ended and all its days are final.
- `reconcile` (J1, 00:15) compares yesterday's and today's order count and net total per branch in `fact_sales_line` with Order's `GET /internal/sales-summary` (S7). Refunds count on the refund day on both sides. On a mismatch it reads `order.completed` and `order.refunded` again from an hour before the earliest day that is off, with its own consumer (the main group's offsets are untouched), up to where each partition ended when it started, for at most 120 s. Every event goes through the normal handler, whose `ON CONFLICT DO NOTHING` skips stored lines, so a deleted fact row comes back too. The message lists each mismatch, how many sales lines were restored, and whether every branch now matches. The restored days are marked in `dirty_day` for the next `day_close`.

`scripts/fake_orders.py` publishes test `order.completed` events.
