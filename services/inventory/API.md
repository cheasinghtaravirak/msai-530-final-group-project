# Inventory API

How many units of each SKU are in each branch, and why that number changed (design doc §4.3, §5.3, §6.2 S3, §6.3 E1/E2/E5/E6/E7/E8).

Conventions from `docs/implementation-plan.md` §3 apply to every endpoint:

- Through the gateway the prefix is `/api/inventory`. The service itself serves `/stock`, with no trailing slash.
- JSON is `snake_case`. Timestamps are ISO 8601 in `Asia/Phnom_Penh`. Quantities are integers.
- Lists are paginated with `?page=&page_size=` and return `{"results": [], "count": n}`.
- Errors are `{"error": {"code": "...", "message": "...", "details": {}}}`.
- Calls send `Authorization: Bearer <JWT>`. A manager can act only on branches in their token.

Every change to `on_hand` writes one `stock_movement` row in the same transaction, and publishes `stock.adjusted`. A purchase order changes only `on_order`: it publishes `stock.adjusted` too, but writes no movement. Order asks Inventory before it commits a sale (`POST /internal/sales`, S9), and a sale that asks for more than `on_hand` is refused. `on_hand` can still go negative in one case: a sale Inventory was not asked about because it could not be reached. The `order.completed` handler deducts that sale without a check, because the sale has already happened. An adjustment can never take `on_hand` below zero.

The **Phase** column says which phase of the implementation plan built the endpoint. Transfers are deferred (design doc §13.2). Their tables exist, but the endpoints are not built.

| Method and path | Phase | Roles |
|---|---|---|
| `GET /health` | 1 (built) | none |
| `GET /refs/branches` | 1 (built) | `HQ_ADMIN`, `BRANCH_MANAGER` |
| `GET /stock?branch_id=&sku=&q=&low_only=&out_of_stock_only=` | 3 (built) | `BRANCH_MANAGER`, `CASHIER` (the till reads the count to cap the quantity) |
| `GET /stock/{branch_id}/{sku}/movements` | 3 (built) | `BRANCH_MANAGER` |
| `POST /adjustments` | 3 (built) | `BRANCH_MANAGER` |
| `POST /receipts` | 3 ad hoc, 4 against a PO (built) | `BRANCH_MANAGER` |
| `GET /purchase-orders?branch_id=&status=` | 4 (built) | `BRANCH_MANAGER` |
| `POST /internal/sales` | built | service token (Order S9), not routed by the gateway |
| `GET /transfers`, `POST /transfers` | deferred | `BRANCH_MANAGER` |
| `POST /transfers/{transfer_id}/ship` | deferred | `BRANCH_MANAGER` |
| `POST /transfers/{transfer_id}/receive` | deferred | `BRANCH_MANAGER` |

## GET /refs/branches

Debug view of the `branch_ref` copy fed by `branch.upserted`: `{"results": [{"branch_id", "name", "status", "updated_at"}], "count": n}`. Not paginated.

## GET /stock

`?branch_id=BR-04` lists the branch's stock by SKU, paginated. `branch_id` is required.

| Param | Effect |
|---|---|
| `sku` | Only this SKU. |
| `q` | SKU code or name contains this text, case-insensitive. |
| `low_only=true` | Only rows with `on_hand <= LOW_STOCK_THRESHOLD`. The threshold is the shared `LOW_STOCK_THRESHOLD` setting (retail_common), read from the environment, 5 by default; the AI analyst counts "running low" with the same one. |
| `out_of_stock_only=true` | Only rows with `on_hand <= 0`: nothing left to sell. The branch dashboard's "Out of stock" count and the Stock page's filter use it. |

```json
{"results": [{"sku": "COKE-330", "name": "Coca-Cola 330 ml", "on_hand": 42, "on_order": 48, "low": false}], "count": 1}
```

`low` is true when the row is at or under the threshold, so a screen never hard-codes it. `name` is empty for a SKU Inventory has not received a `product.upserted` for.

## GET /stock/{branch_id}/{sku}/movements

The ledger for one SKU at one branch, newest first, paginated:

```json
{
  "results": [
    {
      "movement_id": "…",
      "qty_delta": -2,
      "reason": "SALE",
      "source_ref": "6f1c2a3e-…",
      "source_line": 1,
      "note": "",
      "created_by": null,
      "occurred_at": "2026-11-26T14:03:24+07:00"
    }
  ],
  "count": 1
}
```

`reason` is `SALE`, `REFUND`, `RECEIPT`, `ADJUST`, `TRANSFER_OUT` or `TRANSFER_IN`. `source_ref` is the order, receipt or transfer ID. `created_by` is the user for manual changes and `null` for changes made by an event.

`source_ref` and `source_line` name the cause of a movement, and `UNIQUE (source_ref, source_line, branch_id, reason)` lets each cause move stock once. A sale or refund line uses the order ID and its `line_no`. A receipt line uses the receipt ID and its 1-based position. An adjustment uses its `adjustment_id` and line 1.

## POST /adjustments

```json
{"adjustment_id": "3f2b…", "branch_id": "BR-04", "sku": "COKE-330", "qty_delta": -3, "note": "Count after breakage"}
```

`qty_delta` is non-zero, from -100000 to 100000. `note` is optional, at most 500 characters. Writes an `ADJUST` movement, updates `on_hand`, and returns the new stock row with 201, in the `GET /stock` row shape. A SKU that Inventory does not know returns 404 `UNKNOWN_SKU`, with the SKU in `details.skus`. A negative `qty_delta` that would take `on_hand` below zero returns 409 `INSUFFICIENT_STOCK` (`Only 3 on hand`, `details: {"sku", "on_hand"}`) and writes nothing. A positive `qty_delta` is never refused, so a negative count can always be corrected upward.

`adjustment_id` is a UUID the client generates once per adjustment and sends again on every retry. It becomes the movement's `source_ref`. A second POST with the same `adjustment_id` writes nothing and returns 200 with the SKU's current stock row, whatever its other fields say, so a retry after a network error never adjusts twice. The same `adjustment_id` at another branch returns 409 `ADJUSTMENT_ID_CONFLICT`.

## POST /receipts

```json
{"receipt_id": "9c41…", "po_id": null, "branch_id": "BR-04", "lines": [{"sku": "COKE-330", "qty": 48}]}
```

- `receipt_id` is a UUID the client generates once per receipt and sends again on every retry. A second POST with the same `receipt_id` writes nothing and returns 200 with the stored receipt, so a retry never receives the goods twice. The same `receipt_id` at another branch returns 409 `RECEIPT_ID_CONFLICT`.

- `po_id` is `null` or absent for an ad hoc receipt.
- Against a PO, a receipt may be partial or full. Each line raises `qty_received` on the PO line, raises `on_hand` and lowers `on_order` (never below 0), in one `stock.adjusted` per line. The PO becomes `PARTIAL`, or `RECEIVED` when every line is fully received.
- Against a PO: an unknown PO or another branch's PO returns 404 `NOT_FOUND`. A `RECEIVED` or `CANCELLED` PO returns 409 `PO_CLOSED`. A SKU that is not on the PO, or more than is left to receive, returns 400 `VALIDATION_ERROR` with `details` keyed by SKU. Nothing is written in those cases.
- Writes one `RECEIPT` movement per line. A receipt has 1 to 500 lines, each `qty` from 1 to 100000. A SKU may appear on one line only. `received_by` comes from the token.
- A SKU that Inventory does not know returns 404 `UNKNOWN_SKU`, with the SKUs in `details.skus`. Nothing is written.

Returns 201:

```json
{"receipt_id": "…", "po_id": null, "branch_id": "BR-04", "received_by": "4c1e…",
 "received_at": "2026-11-26T09:10:00+07:00", "lines": [{"sku": "COKE-330", "qty": 48}]}
```

## GET /purchase-orders

`?branch_id=BR-04&status=OPEN` lists POs, newest first, paginated. `status` is `OPEN`, `PARTIAL`, `RECEIVED` or `CANCELLED`; omit it for all. Without `branch_id`, it lists every branch the manager runs. Each line carries the product `name` (empty for a SKU Inventory hasn't seen).

```json
{
  "results": [
    {
      "po_id": "…",
      "branch_id": "BR-04",
      "supplier_id": "…",
      "recommendation_id": "…",
      "status": "OPEN",
      "created_at": "2026-11-27T00:41:10+07:00",
      "lines": [{"sku": "COKE-330", "name": "Coca-Cola 330 ml", "qty_ordered": 48, "qty_received": 0}]
    }
  ],
  "count": 1
}
```

## POST /internal/sales

S9. Order calls this inside the transaction that stores a sale, just before it commits. Needs `X-Service-Token`. The gateway refuses every `/internal/` path, so a browser cannot reach it.

```json
{"order_id": "6f1c…", "branch_id": "BR-04", "occurred_at": "2026-11-26T14:03:22+07:00",
 "lines": [{"line_no": 1, "sku": "COKE-330", "qty": 4}, {"line_no": 2, "sku": "COKE-330", "qty": 2}]}
```

Deducts every line or none. The stock rows are locked in SKU order, and the quantities of one SKU are summed over the order's lines. A SKU with no stock row counts as 0 on hand.

- Enough stock: writes one `SALE` movement per line, under `(order_id, line_no)` as the `order.completed` handler would, publishes `stock.adjusted` per line, and returns 200 `{"deducted": true}`. The later `order.completed` event then finds the movements and changes nothing.
- The same `order_id` again (a retry, or after its `order.completed` event): writes nothing and returns 200 `{"deducted": false}`.
- Not enough stock: writes nothing and returns 409 `INSUFFICIENT_STOCK`, with every short SKU in `details.shortages`:

```json
{"error": {"code": "INSUFFICIENT_STOCK", "message": "Not enough stock for this sale",
           "details": {"shortages": [{"sku": "COKE-330", "requested": 6, "on_hand": 5}]}}}
```

## Transfers (deferred)

Not built. The design: `POST /transfers {from_branch_id, to_branch_id, lines: [{sku, qty}]}` creates a transfer in `REQUESTED`. `ship` writes `TRANSFER_OUT` movements at the source and sets `SHIPPED`. `receive` writes `TRANSFER_IN` movements at the destination and sets `RECEIVED`.

## Events

| Event | Direction | Phase | Effect |
|---|---|---|---|
| `branch.upserted` (E1) | consumes | 1 (built) | Upsert `branch_ref` |
| `product.upserted` (E2) | consumes | 2 (built) | Upsert `sku_ref`. `active` is `status == "ACTIVE"`. |
| `order.completed` (E5) | consumes | 3 (built) | One `SALE` movement per line (`-qty`), never refused. A sale S9 already deducted is skipped by the movement's `UNIQUE` key. |
| `order.refunded` (E6) | consumes | 3 (built) | One `REFUND` movement per line (`+qty`) |
| `replenishment.approved` (E8) | consumes | 4 (REORDER, built), deferred (TRANSFER) | REORDER: create a PO with one line and raise `on_order`, publishing `stock.adjusted` with `qty_delta` 0 and `reason` `PURCHASE_ORDER` (no movement is written). TRANSFER is logged and skipped. A repeat is skipped by `recommendation_id`, which is also `UNIQUE`. |
| `stock.adjusted` (E7) | publishes | 3 (built) | After every stock change. Payload in design doc §6.3. |
