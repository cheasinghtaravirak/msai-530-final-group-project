# Option A: one staff web app

One web app for staff, five backend services and one Kafka broker. All sales happen at the POS screen, run by a cashier. Customers do not use the system.

> **Status (2026-11-22):** the team has chosen this option. Revised after the architecture review: Kafka replaces RabbitMQ, APScheduler replaces Celery, and six gaps found in review are fixed (see [section 14](#14-changes-from-the-architecture-review)). [Section 13.2](#132-demo-priority) lists what is built and what is deferred.

- [1. Scope](#1-scope)
- [2. Architecture overview](#2-architecture-overview)
- [3. Tech stack](#3-tech-stack)
- [4. Services](#4-services)
- [5. Database design](#5-database-design)
- [6. Communication matrix](#6-communication-matrix)
- [7. Key flows](#7-key-flows)
- [8. Data pipeline and aggregation](#8-data-pipeline-and-aggregation)
- [9. Reporting and forecasting](#9-reporting-and-forecasting)
- [10. Front end](#10-front-end)
- [11. Failure handling and design rationale](#11-failure-handling-and-design-rationale)
- [12. Deployment](#12-deployment)
- [13. Team split and build order](#13-team-split-and-build-order)
- [14. Changes from the architecture review](#14-changes-from-the-architecture-review)

---

## 1. Scope

**In scope**

| Requirement (from the brief) | Covered by |
|---|---|
| Shop and branch administration | Admin service, HQ screens |
| Customer orders | POS sales and whole-order refunds (Order service) |
| Products and inventory | Catalog and Inventory services |
| Daily and monthly sales reporting | Analytics: reporting module |
| Cross-branch comparison | Analytics: reporting module |
| Sales forecasting | Analytics: forecasting module |
| Stock replenishment recommendations | Analytics: replenishment module, approved by managers |
| AI explanations for managers (added) | Analytics: insights module. An LLM (Claude, through the Claude Agent SDK) writes the morning briefing, explains each recommendation and, as the AI analyst, answers managers' questions from the reporting tables. |

**Out of scope:** customer accounts and online ordering (see Option B), real payment processing, tax, discounts, partial refunds, the POS offline queue, multiple timezones and currencies.

---

## 2. Architecture overview

```mermaid
flowchart LR
  subgraph Client
    FE["Web app (React)<br/>HQ · Manager · Cashier"]
  end

  GW["API Gateway<br/>(Nginx)"]

  subgraph Services
    ADM["Admin<br/>auth · branches · users"]
    CAT["Catalog<br/>products · prices · suppliers"]
    INV["Inventory<br/>stock · receipts · transfers · POs"]
    ORD["Order<br/>POS sales · refunds"]
    ANA["Analytics<br/>reporting · forecasting · replenishment · insights"]
  end

  subgraph Data
    ADB[(admin_db)]
    CDB[(catalog_db)]
    IDB[(inventory_db)]
    ODB[(order_db)]
    XDB[(analytics_db)]
  end

  MQ{{"Kafka<br/>one topic per event type"}}

  FE -->|HTTPS + JWT| GW
  GW --> ADM & CAT & INV & ORD & ANA

  ADM --- ADB
  CAT --- CDB
  INV --- IDB
  ORD --- ODB
  ANA --- XDB

  LLM["Claude (Anthropic)<br/>via the Claude Agent SDK"]
  ANA -->|"S8 generate briefing / explanation"| LLM

  ORD -->|"S6 price lookup on cache miss"| CAT
  ORD -->|"S9 check and take stock for a sale"| INV
  ANA -->|"S7 sales summary for J1"| ORD

  ADM -.->|events| MQ
  CAT -.->|events| MQ
  INV -.->|events| MQ
  ORD -.->|events| MQ
  ANA -.->|events| MQ
  MQ -.->|events| INV & ORD & ANA
```

Solid arrows are synchronous REST calls. Dotted arrows are asynchronous events. Each service reads and writes only its own database.

**Principles**

1. **One owner per piece of data.** Other services hold an ID, a snapshot, or an event-fed read-only copy.
2. **The till depends on one service.** The POS screen talks only to Order, which keeps local copies of products and prices. A Catalog or Inventory outage does not stop sales.
3. **Events for facts, REST for questions.** A finished sale is announced as an event. A screen that needs an answer now calls REST.
4. **Reports never touch operational databases.** Analytics builds its own tables from events.

---

## 3. Tech stack

| Concern | Choice | Notes |
|---|---|---|
| Services | Python 3.12, Django 5 + Django REST Framework | Matches the existing Django system; the team already knows it |
| Front end | React + Vite + TypeScript, React Router, Mantine (UI kit), TanStack Query, Recharts | One app; routes grouped by role. A UI kit is needed to build three role areas in time. |
| Gateway | Nginx | Path routing, request IDs, rate limiting. JWTs are verified in each service. In development, the Vite dev server proxies `/api` to the gateway. |
| Auth | Admin service issues RS256 JWTs (PyJWT); every service gets the public key from an env var | No Keycloak, no JWKS fetching |
| Databases | One PostgreSQL 16 server, **one database and one DB user per service** | The init script runs `REVOKE CONNECT ... FROM PUBLIC` on every database, so a service's user can connect only to its own (see [5.6](#56-how-services-reference-each-others-data)) |
| Messaging | Apache Kafka 4.x, **single broker in KRaft mode** (no ZooKeeper), one topic per event type, one consumer group per consuming service. Client: `confluent-kafka` | `kafka-ui` container to show topics and messages during the demo |
| Scheduled jobs | APScheduler, in a dedicated `analytics-scheduler` process | The nightly jobs run in sequence in one Python function, so Celery isn't needed. HQ can also trigger any job on demand. |
| Forecasting | statsmodels + NumPy | |
| LLM | **Claude** through the **Claude Agent SDK** (`claude-agent-sdk`), which runs the bundled Claude Code binary inside the Analytics containers, signed in with `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` (a Claude plan). For briefings and explanations it gets no tools and returns JSON matching a schema; the AI analyst gets only read-only tools ([9.5](#95-ai-analyst)). Model `claude-opus-5-5`, overridable with `CLAUDE_MODEL`. `LLM_PROVIDER=ollama` uses a local Ollama instead (`/api/chat`, default `gemma4:12b`) | The LLM only writes text about numbers the system already computed. `LLM_PROVIDER=fake` returns the code template, for teammates without a token. |
| Packaging | Docker Compose, **one monorepo** | One `docker compose up` runs everything. Each image installs `retail-common` from the repo with `pip install`. |

**Shared library `retail-common`** (owned by member 2), used by every service:

- `JWTAuthentication` (`decode_token()`) and a DRF permission class `HasRole("BRANCH_MANAGER", branch_from="branch_id")`
- `Outbox` model + `publish_event()` + the outbox relay in the `run_worker` command: publishes unsent outbox rows to Kafka in `created_at` order, with `acks=all` and an idempotent producer, then sets `published_at`
- `ProcessedEvent` model + `@handles("<event>")` decorator, which registers an idempotent handler
- The consumer in the same `run_worker` command: subscribes a consumer group to its topics, applies each message in one DB transaction, and **commits the Kafka offset only after that transaction commits**. After 3 failed attempts the message goes to `<topic>.dlq` with the error in its headers, and the offset is committed.
- The event envelope (`build_envelope()`) and the topic catalogue (names, keys, cleanup policy)

---

## 4. Services

### 4.1 Admin

| | |
|---|---|
| **Purpose** | Who works for the company, where, and with what rights. Issues login tokens. |
| **Owns** | shop, branch, user, role grant |
| **Not its job** | stock or sales of a branch. It only says the branch exists. |
| **Merged from full design** | Identity & Access + Branch. Merging them means a role grant can have a real foreign key to `branch`. |
| **Key API** | `POST /auth/login`, `GET /auth/me`, `GET/POST/PATCH /branches`, `POST /branches/{id}/close`, `GET/POST/PATCH /users`, `POST /users/{id}/roles`, `DELETE /users/{id}/roles/{grant_id}` |
| **Publishes** | `branch.upserted` |
| **Consumes** | nothing |

JWT claims: `sub` (user_id), `name`, `email`, `roles: [{"role": "BRANCH_MANAGER", "branch_id": "BR-04"}, {"role": "HQ_ADMIN", "branch_id": null}]`, `exp` (8 hours). Roles: `HQ_ADMIN`, `BRANCH_MANAGER`, `CASHIER`.

### 4.2 Catalog

| | |
|---|---|
| **Purpose** | What the company sells, at what price, and who supplies it. |
| **Owns** | category, product, SKU, price (base and per-branch), supplier, supplier terms |
| **Not its job** | quantities on hand |
| **Key API** | `GET /products?q=&category_id=`, `GET /skus/{sku}`, `POST/PATCH /products`, `PUT /prices/{sku}` (body: `branch_scope`, `amount`, `valid_from`), `GET /prices/{sku}?branch_id=`, `GET/POST/PATCH /suppliers`, `PUT /suppliers/{id}/skus/{sku}` |
| **Publishes** | `product.upserted`, `price.changed`, `supplier_terms.changed` |
| **Consumes** | nothing |

### 4.3 Inventory

| | |
|---|---|
| **Purpose** | How many units of each SKU are in each branch, and why that number changed. |
| **Owns** | stock level, movement ledger, goods receipt, inter-branch transfer, purchase order |
| **Not its job** | deciding what to reorder (Analytics) or prices (Catalog) |
| **Key API** | `GET /stock?branch_id=&sku=&low_only=`, `GET /stock/{branch_id}/{sku}/movements`, `POST /adjustments`, `GET /purchase-orders?branch_id=&status=`, `POST /receipts` (against a PO or ad hoc), `GET/POST /transfers`, `POST /transfers/{id}/ship`, `POST /transfers/{id}/receive` (transfers are design only, see [13.2](#132-demo-priority)), internal: `POST /internal/sales` (S9) |
| **Publishes** | `stock.adjusted` |
| **Consumes** | `branch.upserted`, `product.upserted`, `order.completed`, `order.refunded`, `replenishment.approved` |

Every change to `stock_level` writes one `stock_movement` row in the same transaction, so stock can always be recomputed from the ledger. Inventory is the only service that can say whether a branch has enough of a SKU, so it owns that rule: a sale (S9) or an adjustment that asks for more than `on_hand` is refused.

### 4.4 Order

| | |
|---|---|
| **Purpose** | Record POS sales and refunds. Serve the POS screen. |
| **Owns** | sales order, order lines with price snapshots, payments, local branch, product and price copies |
| **Not its job** | stock levels, report totals |
| **Key API** | `GET /pos/items?branch_id=&barcode=` or `&q=` (served from local copies), `POST /orders`, `GET /orders?branch_id=&date=`, `GET /orders/{id}`, `POST /orders/{id}/refund`, internal: `GET /internal/sales-summary?date=` |
| **Publishes** | `order.completed`, `order.refunded` |
| **Consumes** | `branch.upserted`, `product.upserted`, `price.changed` |

`POST /orders` body:

```json
{
  "order_id": "6f1c…",            // generated by the browser; a retry with the same id returns the first result
  "branch_id": "BR-04",
  "lines": [{"sku": "COKE-330", "qty": 2}, {"sku": "BREAD-WHT", "qty": 1}],
  "payments": [{"method": "CASH", "amount": "3.40"}]
}
```

Order looks up each SKU's price itself. It never trusts a price sent by the browser. If a price is missing from `price_cache`, it calls Catalog (S6).

Order holds no stock data. As the last step before it commits a sale, it asks Inventory to check and take the stock (S9). A 409 `INSUFFICIENT_STOCK` from Inventory rolls the order back, and the cashier sees, for example, "Only 5 of Coca-Cola 330 ml in stock, 6 asked for". Any other outcome of that call, including no answer within 500 ms, lets the sale through.

### 4.5 Analytics

| | |
|---|---|
| **Purpose** | Turn sales and stock events into reports, forecasts, anomaly alerts, reorder suggestions and LLM-written briefings. |
| **Owns** | the reporting star schema, forecasts, anomalies, stock policies, recommendations, manager decisions |
| **Not its job** | writing to any operational database or changing stock directly |
| **Merged from full design** | Reporting + Forecasting + Replenishment, as three Django apps in one service, plus a fourth app, **Insights**, for the LLM features, and a small `jobs` app for the scheduler and run history. They share data and the nightly schedule, and one team member owns them. They can be split later along those app boundaries. |
| **Key API** | `GET /reports/sales?scope=branch|company&branch_id=&grain=day|month&from=&to=`, `GET /reports/branches/compare?month=`, `GET /reports/top-skus?branch_id=&from=&to=`, `GET /forecasts?branch_id=&sku=`, `GET /anomalies?branch_id=&status=`, `PATCH /anomalies/{id}`, `GET /recommendations?branch_id=&status=PENDING`, `POST /recommendations/{id}/decision`, `GET/PUT /stock-policies` (design only, see [13.2](#132-demo-priority)), `POST /jobs/{job}/run` and `GET /jobs/runs` (HQ only; runs J1–J7 on demand), `GET /briefings?branch_id=&date=`, `POST /recommendations/{id}/explain`, `POST /analyst/ask` |
| **Publishes** | `replenishment.approved` |
| **Consumes** | `branch.upserted`, `product.upserted`, `supplier_terms.changed`, `order.completed`, `order.refunded`, `stock.adjusted` |

### What stays together, what is split

| Decision | Reason |
|---|---|
| Identity + Branch → **Admin** | Both are low-traffic HQ admin data. Merging gives a real FK from role grant to branch and removes Keycloak. |
| Payments inside **Order** | Payment is only a recorded method and amount; it changes with the order. |
| Reporting + Forecasting + Replenishment → **Analytics** | All three read the same sales facts on the same nightly schedule. Split later if separate teams form. |
| Catalog vs Inventory **split** | Catalog is read-mostly and edited by HQ. Inventory is written on every sale line and needs row locking. |
| Order vs Inventory **split** | Order owns the sale and Inventory owns the count. Order asks Inventory to check and take the stock before it completes a sale (S9). If Inventory does not answer, the sale still succeeds and events correct the stock afterwards. |

---

## 5. Database design

Every database that publishes events has an `outbox` table. Every database that consumes events has a `processed_event` table. Both come from the shared `retail_common` app, so in practice all five databases have both:

```
outbox          (event_id uuid PK, event_type, topic, key, envelope jsonb, created_at, published_at null)
processed_event (event_id uuid PK, event_type, processed_at)
```

The business change and its outbox row are written in **one transaction**, so an event is never lost and never sent for a change that rolled back. A consumer inserts into `processed_event` in the same transaction as its own change, and commits its Kafka offset only afterwards. If it crashes in between, Kafka redelivers the event, which hits the `processed_event` primary key and is skipped. Delivery is at-least-once, and processing is effectively once.

Published outbox rows can be deleted after 7 days (no cleanup job is built, so they are kept for now). Replay comes from Kafka's retained log, not from the outbox.

In the diagrams below, a solid line is a database foreign key. A dotted line is a link by ID, or a roll-up into a summary table, with no constraint in the database. Each database also holds Django's own tables (`django_migrations`, `django_content_type`, `auth_*`); they carry no business data and are left out.

### 5.1 admin_db

```mermaid
erDiagram
  SHOP ||--|{ BRANCH : operates
  APP_USER ||--o{ ROLE_GRANT : "is granted"
  BRANCH |o--o{ ROLE_GRANT : "scopes"
  SHOP {
    uuid shop_id PK
    string name
    string base_currency "USD"
  }
  BRANCH {
    string branch_id PK "BR-01"
    uuid shop_id FK
    string name
    string address
    string region "PHNOM_PENH, SIEM_REAP, ..."
    string timezone "Asia/Phnom_Penh"
    string status "OPEN, CLOSED"
    date opened_on
  }
  APP_USER {
    uuid user_id PK
    string email UK
    string password_hash
    string full_name
    string status "ACTIVE, DISABLED"
    timestamp created_at
  }
  ROLE_GRANT {
    uuid grant_id PK
    uuid user_id FK
    string role_code "HQ_ADMIN, BRANCH_MANAGER, CASHIER (CUSTOMER reserved for option B)"
    string branch_id FK "null for HQ_ADMIN"
    timestamp granted_at
    timestamp revoked_at
  }
```

Closing a branch sets `branch.status = CLOSED`, revokes its role grants and publishes `branch.upserted`. Branches are never deleted. A check constraint on `role_grant` keeps `branch_id` null for HQ_ADMIN and required for BRANCH_MANAGER and CASHIER.

### 5.2 catalog_db

```mermaid
erDiagram
  CATEGORY |o--o{ CATEGORY : contains
  CATEGORY ||--o{ PRODUCT : groups
  PRODUCT ||--|{ SKU : "sold as"
  SKU ||--o{ PRICE : "priced by"
  SUPPLIER ||--o{ SUPPLIER_SKU : supplies
  SKU ||--o{ SUPPLIER_SKU : "supplied by"
  CATEGORY {
    uuid category_id PK
    uuid parent_id FK
    string name UK
  }
  PRODUCT {
    uuid product_id PK
    uuid category_id FK
    string name
    string brand
    string status "ACTIVE, DISCONTINUED"
  }
  SKU {
    string sku PK "COKE-330"
    uuid product_id FK
    string name
    string barcode UK "may be null"
    string unit "EA, KG"
    int pack_size
  }
  PRICE {
    string sku PK
    string branch_scope PK "branch_id or ALL"
    date valid_from PK
    decimal amount
  }
  SUPPLIER {
    uuid supplier_id PK
    string name UK
    string contact_email
    int lead_time_days
  }
  SUPPLIER_SKU {
    uuid supplier_id PK
    string sku PK
    decimal unit_cost
    int min_order_qty
    bool is_preferred "at most one per sku"
  }
```

Price rule: for a SKU at a branch on a date, take the latest `valid_from <= date` with `branch_scope = branch_id`. If there is none, use the latest with `branch_scope = 'ALL'`.

### 5.3 inventory_db

```mermaid
erDiagram
  SKU_REF ||..o{ STOCK_LEVEL : describes
  BRANCH_REF ||..o{ STOCK_LEVEL : holds
  STOCK_LEVEL ||..o{ STOCK_MOVEMENT : "changed by"
  PURCHASE_ORDER ||--|{ PO_LINE : contains
  PURCHASE_ORDER |o--o{ GOODS_RECEIPT : "received by"
  GOODS_RECEIPT ||--|{ RECEIPT_LINE : contains
  TRANSFER ||--|{ TRANSFER_LINE : moves
  SKU_REF {
    string sku PK "copy of product.upserted"
    string name
    uuid category_id
    int pack_size
    bool active
    timestamp updated_at
  }
  BRANCH_REF {
    string branch_id PK "copy of branch.upserted"
    string name
    string status
    timestamp updated_at
  }
  STOCK_LEVEL {
    string branch_id PK
    string sku PK
    int on_hand
    int on_order
    int version "plus 1 on every change, sent in events"
    timestamp updated_at
  }
  STOCK_MOVEMENT {
    uuid movement_id PK
    string branch_id
    string sku
    int qty_delta
    string reason "SALE, REFUND, RECEIPT, ADJUST, TRANSFER_OUT, TRANSFER_IN"
    string source_ref "order_id, receipt_id, adjustment_id or transfer_id"
    int source_line
    string note
    uuid created_by "user_id, null for events"
    timestamp occurred_at
  }
  PURCHASE_ORDER {
    uuid po_id PK
    string branch_id
    uuid supplier_id "ID ref to Catalog"
    uuid recommendation_id UK "ID ref to Analytics, null if manual"
    string status "OPEN, PARTIAL, RECEIVED, CANCELLED"
    timestamp created_at
  }
  PO_LINE {
    uuid po_id PK
    string sku PK
    int qty_ordered
    int qty_received
  }
  GOODS_RECEIPT {
    uuid receipt_id PK
    uuid po_id FK "null for ad hoc"
    string branch_id
    uuid received_by "ID ref to Admin"
    timestamp received_at
  }
  RECEIPT_LINE {
    uuid receipt_id PK
    string sku PK
    int qty
  }
  TRANSFER {
    uuid transfer_id PK
    string from_branch_id
    string to_branch_id
    uuid recommendation_id UK "null if manual"
    string status "REQUESTED, SHIPPED, RECEIVED, CANCELLED"
  }
  TRANSFER_LINE {
    uuid transfer_id PK
    string sku PK
    int qty
  }
```

- `stock_movement` has `UNIQUE (source_ref, source_line, branch_id, reason)`. Even if idempotency failed, the same sale line could not be deducted twice.
- `on_hand` does not go below zero in normal work. A sale (S9) or a stock adjustment that asks for more than `on_hand` is refused with `INSUFFICIENT_STOCK`. The one exception is a sale made while Inventory could not be reached: the goods were physically sold, so the `order.completed` event deducts them without a check and the count can go negative. Negative stock is listed on the manager's stock screen for a count adjustment.
- `on_order` rises when a PO is created and falls when it is received. It never goes below zero.
- `stock_level` and `stock_movement` hold `branch_id` and `sku` as plain values. There is no foreign key to `branch_ref` or `sku_ref`, or from a movement to its stock level.
- `transfer` and `transfer_line` exist in the database, but inter-branch transfers are deferred ([13.2](#132-demo-priority)), so they stay empty. The same goes for the two `TRANSFER_*` reasons.

### 5.4 order_db

```mermaid
erDiagram
  SALES_ORDER ||--|{ ORDER_LINE : contains
  SALES_ORDER ||--|{ PAYMENT : "paid by"
  PRODUCT_CACHE ||..o{ PRICE_CACHE : "priced by"
  SALES_ORDER {
    uuid order_id PK "generated by the client"
    string branch_id "ID ref to Admin"
    uuid cashier_id "ID ref to Admin"
    string channel "POS (ONLINE in option B)"
    string status "COMPLETED, REFUNDED"
    decimal total_amount
    timestamp completed_at
    date sale_date "branch-local date of completed_at"
    timestamp refunded_at
    date refund_date
    uuid refunded_by
  }
  ORDER_LINE {
    uuid order_id PK
    int line_no PK
    string sku "ID ref to Catalog"
    string product_name_snapshot
    decimal unit_price_snapshot
    int qty
    decimal line_total
  }
  PAYMENT {
    uuid payment_id PK
    uuid order_id FK
    string method "CASH, CARD, QR"
    decimal amount
    string reference
  }
  PRODUCT_CACHE {
    string sku PK "copy of product.upserted"
    string barcode UK
    string name
    bool active
    timestamp updated_at
  }
  PRICE_CACHE {
    string sku PK
    string branch_scope PK
    date valid_from PK
    decimal amount
  }
  BRANCH_REF {
    string branch_id PK "copy of branch.upserted"
    string status
  }
```

`order_line` keeps the name and price **at the time of sale**, so an old receipt stays correct after a price change.

`price_cache` has no foreign key to `product_cache`: `price.changed` and `product.upserted` are separate topics and may arrive in either order. `branch_ref` is a copy of each branch's status, used to refuse a sale at a closed branch.

### 5.5 analytics_db

One database. Its tables are grouped into five Django apps, one per internal module: `reporting`, `forecasting`, `replenishment`, `insights` and `jobs`. All tables are in PostgreSQL's default `public` schema.

```mermaid
erDiagram
  DIM_BRANCH ||..o{ FACT_SALES_LINE : "sold at"
  DIM_PRODUCT ||..o{ FACT_SALES_LINE : sold
  DIM_BRANCH ||..o{ FACT_STOCK_DAILY : "stocked at"
  FACT_SALES_LINE }o..|| AGG_SALES_DAILY : "summed into"
  AGG_SALES_DAILY }o..|| AGG_SALES_MONTHLY : "summed into"
  DIM_BRANCH {
    string branch_id PK "copy of branch.upserted"
    string name
    string region
    string status
  }
  DIM_PRODUCT {
    string sku PK "copy of product.upserted"
    string name
    uuid category_id
    string category_name
    string brand
  }
  CALENDAR {
    date calendar_date PK
    int iso_week
    int weekday
    bool is_holiday "always false, the holiday multiplier is deferred"
  }
  FACT_SALES_LINE {
    uuid order_id PK
    int line_no PK
    string entry_type PK "SALE, REFUND"
    string branch_id
    string sku
    string channel
    date sale_date "date the sale or refund counts on"
    int qty "negative for REFUND"
    decimal net_amount "negative for REFUND"
    uuid event_id
  }
  STOCK_CURRENT {
    string branch_id PK
    string sku PK
    int on_hand
    int on_order
    int version
  }
  FACT_STOCK_DAILY {
    string branch_id PK
    string sku PK
    date stock_date PK
    int closing_on_hand
    bool stockout_flag
  }
  DIRTY_DAY {
    string branch_id PK
    date sale_date PK
    timestamp marked_at
  }
  AGG_SALES_DAILY {
    string branch_id PK
    string sku PK
    date sale_date PK
    int units
    decimal revenue
    int order_count
    string status "PROVISIONAL, FINAL"
    timestamp computed_at
  }
  AGG_SALES_MONTHLY {
    string branch_id PK
    string month PK "YYYY-MM"
    decimal revenue
    int units
    int orders
    decimal avg_basket
    string status "PROVISIONAL, FINAL"
  }
```

Reporting tables above. Forecasting and replenishment tables:

```mermaid
erDiagram
  FORECAST_RUN ||--|{ DEMAND_FORECAST : produces
  FORECAST_RUN ||--o{ SALES_ANOMALY : flags
  FORECAST_RUN |o--o{ RECOMMENDATION : "basis for"
  RECOMMENDATION ||--o| DECISION : "decided by"
  FORECAST_RUN {
    uuid run_id PK
    string method "WEEKDAY_AVG, HOLT_WINTERS, FALLBACK (most used in the run)"
    date data_cutoff
    int horizon_days "14"
    string status "RUNNING, DONE, FAILED"
    decimal wape "backtest error on the last 14 days of history"
    decimal baseline_wape "same backtest, same weekday last week"
    timestamp finished_at
  }
  DEMAND_FORECAST {
    uuid run_id PK
    string branch_id PK
    string sku PK
    date target_date PK
    string method "method used for this branch and SKU"
    decimal units_low
    decimal units_mid
    decimal units_high
  }
  SALES_ANOMALY {
    uuid anomaly_id PK
    string branch_id
    string sku
    date sale_date
    uuid run_id FK
    int actual_units
    decimal expected_low
    int days_below
    string status "OPEN, CHECKED, DISMISSED"
  }
  STOCK_POLICY {
    string branch_id PK
    uuid category_id PK
    decimal service_level "0.95"
    int review_days "1"
  }
  SUPPLIER_TERMS {
    string sku PK "copy of supplier_terms.changed, preferred only"
    uuid supplier_id
    int lead_time_days
    int pack_size
    int min_order_qty
    timestamp occurred_at "time of the event that set this row"
  }
  RECOMMENDATION {
    uuid recommendation_id PK
    uuid run_id FK "null if no recent forecast run was usable"
    string branch_id
    string sku
    string type "REORDER, TRANSFER"
    int suggested_qty
    uuid supplier_id "REORDER only"
    string source_branch_id "TRANSFER only"
    string reason "e.g. 14d demand 42, on hand 6, on order 0"
    jsonb inputs "the numbers behind the suggestion"
    string status "PENDING, APPROVED, EDITED, REJECTED, EXPIRED"
  }
  DECISION {
    uuid recommendation_id PK
    uuid decided_by "ID ref to Admin"
    int final_qty
    string outcome "APPROVED, EDITED, REJECTED"
    string note
    timestamp decided_at
  }
```

- `sales_anomaly` has `UNIQUE (run_id, branch_id, sku, sale_date)`, so re-running the check does not duplicate an alert.
- `recommendation` has a partial unique index on `(branch_id, sku)` where `status = PENDING`: one open suggestion per branch and SKU.
- `stock_policy` is read by J5, but nothing writes it: the `/stock-policies` endpoints are not built ([13.2](#132-demo-priority)), so the defaults apply.
- `branch_id`, `sku`, `category_id` and `supplier_id` in these tables are plain IDs with no foreign key.

Insights tables (LLM output):

```mermaid
erDiagram
  FORECAST_RUN |o--o{ AI_BRIEFING : "summarised in"
  RECOMMENDATION ||--o| AI_EXPLANATION : "explained by"
  AI_BRIEFING {
    uuid briefing_id PK
    string branch_id UK "with briefing_date; ALL for the company briefing"
    date briefing_date UK
    uuid run_id FK "forecast run the numbers came from, may be null"
    string model "e.g. claude-opus-5-5, or TEMPLATE"
    string prompt_version "e.g. briefing-v1"
    jsonb input_json "exact numbers sent to the LLM"
    jsonb output_json "headline, highlights, risks, actions"
    string status "OK, FALLBACK, FAILED"
    int latency_ms
    timestamp created_at
  }
  AI_EXPLANATION {
    uuid recommendation_id PK
    string model
    string prompt_version
    jsonb input_json
    string text
    string status "OK, FALLBACK"
    timestamp created_at
  }
```

`input_json` keeps the exact numbers the LLM was given, so every sentence can be checked against its source.

Jobs table (run history of the scheduled jobs in [section 8.2](#82-jobs-apscheduler-analytics-only)):

```
job_run (run_id uuid PK, job, trigger, status, requested_by, message, created_at, started_at null, finished_at null)
```

`trigger` is SCHEDULE or MANUAL. `status` is QUEUED, RUNNING, DONE or FAILED. A manual "Run now" inserts a `QUEUED` row. The scheduler process picks it up, so only one process ever runs jobs.

### 5.6 How services reference each other's data

```mermaid
flowchart LR
  subgraph holders[Holds the ID]
    SO["sales_order · order_db"]
    OL["order_line · order_db"]
    SL["stock_level · inventory_db"]
    PO["purchase_order · inventory_db"]
    FSL["fact_sales_line · analytics_db"]
    RC["recommendation · analytics_db"]
    DC["decision · analytics_db"]
  end
  subgraph owners[Owner]
    BR(["branch · Admin"])
    US(["app_user · Admin"])
    SK(["sku · Catalog"])
    SU(["supplier · Catalog"])
    OR(["sales_order · Order"])
    RE(["recommendation · Analytics"])
  end
  SO -.->|branch_id| BR
  SO -.->|cashier_id| US
  OL -.->|sku| SK
  SL -.->|branch_id, sku| BR & SK
  PO -.->|supplier_id| SU
  PO -.->|recommendation_id| RE
  FSL -.->|order_id| OR
  RC -.->|branch_id, sku| BR & SK
  DC -.->|decided_by| US
```

| Pattern | Use it when | Example |
|---|---|---|
| **Reference by ID** | Always, for any cross-service link. No foreign key. | `sales_order.branch_id = "BR-04"` |
| **Snapshot** | The value must not change after the record is created | `order_line.unit_price_snapshot` |
| **Event-fed local copy** | The value is read often and can be seconds stale | `product_cache`, `price_cache`, `branch_ref`, `sku_ref`, `dim_branch`, `dim_product`, `supplier_terms`, `stock_current` |
| **Synchronous call to the owner** | A write needs data the copy doesn't have yet | Order → Catalog `GET /prices/{sku}` on a cache miss |
| **Never hard-delete** | A shared ID is retired | `branch.status = CLOSED`, `product.status = DISCONTINUED` |

**How cross-database access is prevented:** each service connects with its own PostgreSQL user, which has `CONNECT` only on its own database. PostgreSQL grants `CONNECT` to `PUBLIC` by default, so the init script removes that first:

```sql
REVOKE CONNECT ON DATABASE order_db FROM PUBLIC;
GRANT  CONNECT ON DATABASE order_db TO order_svc;
-- repeated for admin_db, catalog_db, inventory_db, analytics_db
```

A connection from one service's user to another service's database fails with a permission error, so the rule is enforced by the database, not just by convention. This is worth showing live in the demo.

---

## 6. Communication matrix

### 6.1 Overview

Read a row as "this service sends to that column".

| From ↓ / To → | Admin | Catalog | Inventory | Order | Analytics |
|---|---|---|---|---|---|
| **Gateway** | S1 | S2 | S3 | S4 | S5 |
| **Admin** | | | E1 | E1 | E1 |
| **Catalog** | | | E2 | E2, E3 | E2, E4 |
| **Inventory** | | | | | E7 |
| **Order** | | S6 | S9, E5, E6 | | E5, E6 |
| **Analytics** | | | E8 | S7 | |

S = synchronous REST, E = asynchronous event via Kafka. Scheduled jobs (J) run inside Analytics and are listed in [section 8](#8-data-pipeline-and-aggregation). Outside the five services, Analytics also calls the LLM (Claude) with **S8**.

### 6.2 Synchronous calls

| ID | From → To | Request → response fields | Trigger |
|---|---|---|---|
| S1 | Gateway → Admin | `POST /auth/login {email, password}` → `{access_token, expires_in}`. Branch and user CRUD with `branch_id, name, address, region, status`, `user_id, email, full_name, role_code, branch_id` | Sign-in, HQ admin edit |
| S2 | Gateway → Catalog | `GET /products?q=` → `[{product_id, name, brand, category, skus:[{sku, barcode, pack_size}]}]`. `PUT /prices/{sku} {branch_scope, amount, valid_from}` | HQ edits catalog or prices |
| S3 | Gateway → Inventory | `GET /stock?branch_id=` → `[{sku, name, on_hand, on_order}]`. `POST /receipts {receipt_id, po_id, branch_id, lines:[{sku, qty}]}`. `POST /transfers {from_branch_id, to_branch_id, lines}` (deferred, not built). `POST /adjustments {adjustment_id, branch_id, sku, qty_delta, note}` | Manager stock action |
| S4 | Gateway → Order | `GET /pos/items?branch_id=&barcode=` → `{sku, name, unit_price}`. `POST /orders {order_id, branch_id, lines:[{sku, qty}], payments:[{method, amount}]}` → `{order_id, status, total_amount, lines}` | Cashier scans, completes a sale |
| S5 | Gateway → Analytics | `GET /reports/sales?scope&branch_id&grain&from&to` → `[{period, branch_id, revenue, units, orders, avg_basket, status}]`. `GET /recommendations` → `[{recommendation_id, sku, type, suggested_qty, reason}]`. `POST /recommendations/{id}/decision {outcome, final_qty, note}` | Manager or HQ opens a dashboard, decides a reorder |
| S6 | Order → Catalog | `GET /prices/{sku}?branch_id=` → `{sku, name, barcode, amount, valid_from}`. Timeout 300 ms. On a timeout or error the whole sale is rejected with `PRICE_UNAVAILABLE` ("price unavailable"). | Sale contains a SKU missing from `product_cache` or `price_cache` |
| S7 | Analytics → Order | `GET /internal/sales-summary?date=` → `[{branch_id, order_count, total_amount}]`. Detection only: on a mismatch, Analytics re-reads that day's events from Kafka itself (see J1). | Nightly reconciliation job J1, 00:15 |
| S8 | Analytics → Claude | Claude Agent SDK `query(prompt, ClaudeAgentOptions(model, system_prompt, tools=[], setting_sources=[], output_format={type: json_schema, schema}))` → the result's `structured_output`, JSON matching the schema. With `LLM_PROVIDER=ollama`: `POST {OLLAMA_URL}/api/chat {model, messages, format:<JSON schema>, stream:false, options:{temperature:0.2}}`. Briefing schema: `{headline, highlights:[], risks:[], actions:[]}`. Explanation: `{text}`. Timeout 60 s. | J7 `briefing` at the end of the nightly pipeline, or a manager clicks "Why?" on a recommendation. The AI analyst ([9.5](#95-ai-analyst)) also calls `query` when a manager asks a question, with read-only tools, a plain-text answer and 55 s per attempt |
| S9 | Order → Inventory | `POST /internal/sales {order_id, branch_id, occurred_at, lines:[{line_no, sku, qty}]}` → `{deducted}`. Inventory locks the stock rows, adds up the quantity per SKU, and either deducts every line or answers 409 `INSUFFICIENT_STOCK` with `shortages:[{sku, requested, on_hand}]` and deducts nothing. Timeout 500 ms. Only that 409 refuses the sale: on a timeout or any other error the sale goes through unchecked and E5 deducts the stock later. | Every sale, inside the order transaction, before it commits |

The list responses in S2, S3 and S5 arrive as `{results: [...], count}`; the table shows the items. All external requests carry `Authorization: Bearer <JWT>`. S6, S7 and S9 are internal: they use a service token and are not routed by the gateway. S8 leaves the machine: the SDK's binary calls Anthropic's API over the internet (with `LLM_PROVIDER=ollama`, only the host machine, at `http://host.docker.internal:11434`). Only aggregated numbers are sent, never customer or staff personal data.

### 6.3 Events

Every event uses the same envelope. The topic name is the event type, and the Kafka message key is given in the topics table below.

```json
{
  "event_id": "uuid",
  "event_type": "order.completed",
  "event_version": 1,
  "occurred_at": "2026-11-06T14:03:22+07:00",
  "producer": "order",
  "correlation_id": "X-Request-ID of the request that caused it",
  "payload": { }
}
```

| ID | Event (topic) | From → To | Payload fields | Trigger | Consumer action |
|---|---|---|---|---|---|
| E1 | `branch.upserted` | Admin → Inventory, Order, Analytics | `branch_id, name, region, timezone, status` | Branch created, edited or closed | Upsert `branch_ref` (Inventory, Order) / `dim_branch`. Order uses its copy to refuse sales at a closed branch. |
| E2 | `product.upserted` | Catalog → Inventory, Order, Analytics | `sku, product_id, barcode, name, brand, category_id, category_name, pack_size, status` | Product or SKU created, edited, discontinued | Upsert `sku_ref` / `product_cache` / `dim_product` |
| E3 | `price.changed` | Catalog → Order | `sku, branch_scope, amount, currency, valid_from` | Price edit | Upsert into `price_cache` |
| E4 | `supplier_terms.changed` | Catalog → Analytics | `sku, supplier_id, is_preferred, lead_time_days, pack_size, min_order_qty, unit_cost` | Supplier or terms edit | Upsert `supplier_terms` when `is_preferred` |
| E5 | `order.completed` | Order → Inventory, Analytics | `order_id, branch_id, channel, cashier_id, completed_at, sale_date, total_amount, lines:[{line_no, sku, qty, unit_price, line_total}]` | POS sale saved | Inventory: one SALE movement per line. Analytics: SALE rows in `fact_sales_line`, mark day dirty. |
| E6 | `order.refunded` | Order → Inventory, Analytics | `order_id, branch_id, channel, refunded_at, refund_date, lines:[{line_no, sku, qty, line_total}]` | Whole-order refund | Inventory: REFUND movement (+qty). Analytics: REFUND rows dated `refund_date`, mark day dirty. |
| E7 | `stock.adjusted` | Inventory → Analytics | `branch_id, sku, qty_delta, reason, on_hand, on_order, version, occurred_at` | Any stock movement, or a purchase order changing `on_order` | Upsert `stock_current` if `version` is newer |
| E8 | `replenishment.approved` | Analytics → Inventory | `recommendation_id, type, branch_id, sku, qty, supplier_id, source_branch_id, approved_by, approved_at` | Manager approves or edits a recommendation | REORDER: create PO, raise `on_order`. TRANSFER: create transfer in `REQUESTED` (deferred: every recommendation is a REORDER, and Inventory logs and skips a TRANSFER). Duplicate blocked by `UNIQUE recommendation_id`. |

### 6.4 Kafka topics and consumer groups

Topics are created at startup by a `kafka-init` container, before any service publishes. 3 partitions each (1 for each DLQ topic), replication factor 1 (single broker).

| Topic | Message key | Cleanup policy | Consumer groups |
|---|---|---|---|
| `branch.upserted` | `branch_id` | **compact** | `inventory`, `order`, `analytics` |
| `product.upserted` | `sku` | **compact** | `inventory`, `order`, `analytics` |
| `price.changed` | `sku:branch_scope:valid_from` | **compact** | `order` |
| `supplier_terms.changed` | `supplier_id:sku` | **compact** | `analytics` |
| `order.completed` | `order_id` | delete, retention unlimited | `inventory`, `analytics` |
| `order.refunded` | `order_id` | delete, retention unlimited | `inventory`, `analytics` |
| `stock.adjusted` | `branch_id:sku` | delete, retention 30 days | `analytics` |
| `replenishment.approved` | `recommendation_id` | delete, retention unlimited | `inventory` |
| `<topic>.dlq` | same as source | delete, retention 30 days | none (inspected in `kafka-ui`) |

- **Compacted topics are the source for rebuilding copies.** Kafka keeps the latest message per key, so a new or wiped consumer that reads from the start rebuilds `product_cache`, `sku_ref`, `dim_branch` and the others with no resync job.
- **Sales topics are kept indefinitely** at this scale. J1 relies on this to re-read any past day, and it would also let Analytics rebuild its fact tables from scratch. In production you would set a finite retention and treat `analytics_db` as the archive.
- **Consumers start from `earliest`** when their group has no committed offset. A service that starts after events were published still receives them.

**Ordering:** Kafka keeps order within a partition. The keys put everything for one order, and every stock change for one branch and SKU, in the same partition, so those arrive in publish order. Correctness does not depend on that: stock snapshots carry `version`, and facts are upserts on natural keys.

---

## 7. Key flows

### 7.1 POS sale

```mermaid
sequenceDiagram
  autonumber
  participant P as Cashier screen
  participant G as Gateway
  participant O as Order
  participant C as Catalog
  participant Q as Kafka
  participant I as Inventory
  participant A as Analytics

  P->>G: GET /pos/items?branch_id=...&barcode=... (S4)
  G->>O: lookup in product_cache + price_cache
  O-->>P: sku, name, unit_price
  P->>G: POST /orders {order_id, lines, payments} (S4)
  G->>O: create order
  opt price missing from price_cache
    O->>C: GET /prices/{sku}?branch_id= (S6, 300 ms)
  end
  O->>I: POST /internal/sales (S9, 500 ms)
  I->>I: enough on hand? deduct each line, write movement
  I-->>O: taken, or 409 INSUFFICIENT_STOCK (sale refused)
  O->>O: save order COMPLETED + outbox row (one transaction)
  O-->>P: 201 receipt
  I-)Q: stock.adjusted (E7)
  O-)Q: order.completed (E5)
  Q-)I: already deducted by S9, nothing to do
  Q-)A: fact_sales_line SALE rows, mark day dirty
  Q-)A: update stock_current
```

If the browser retries `POST /orders` with the same `order_id`, Order returns the stored order instead of creating a second one.

S9 and E5 write the same stock movements, keyed by `(order_id, line_no)`, so a sale is deducted once whichever arrives. When S9 gets no answer (Inventory is down or slow), Order completes the sale anyway and E5 is what deducts the stock.

### 7.2 Nightly reorder and approval

```mermaid
sequenceDiagram
  autonumber
  participant B as Scheduler (APScheduler)
  participant A as Analytics
  participant M as Manager screen
  participant Q as Kafka
  participant I as Inventory

  participant L as Claude
  B->>A: 00:30 nightly pipeline: day_close (J2) → forecast (J3) → anomaly_check (J4) → replenishment (J5) → briefing (J7)
  A->>A: write demand_forecast, sales_anomaly, recommendation (PENDING)
  A->>L: J7: numbers per branch → briefing JSON (S8)
  A->>A: write ai_briefing
  M->>A: GET /recommendations?branch_id=BR-04 (S5)
  M->>A: POST /recommendations/{id}/decision {APPROVED, final_qty} (S5)
  A->>A: save decision + outbox row
  A-)Q: replenishment.approved (E8)
  Q-)I: create purchase_order, on_order += qty
  I-)Q: stock.adjusted (E7)
  Note over M,I: Later: goods arrive, manager posts POST /receipts against the PO (S3)
```

In the demo, HQ starts the same pipeline with `POST /jobs/nightly/run` instead of waiting for 00:30.

---

## 8. Data pipeline and aggregation

```mermaid
flowchart TB
  subgraph OLTP[Operational services]
    ODB[(order_db)]
    IDB[(inventory_db)]
    CDB[(catalog_db)]
    ADB[(admin_db)]
  end
  ODB & IDB & CDB & ADB -->|outbox relay| MQ{{"Kafka topics<br/>(retained log)"}}
  MQ -->|"consumer group analytics, seconds"| CON[Analytics consumer]
  CON --> FACT[(fact_sales_line)]
  CON --> DIM[(dim_branch, dim_product)]
  CON --> SC[(stock_current)]
  CON --> DD[(dirty_day)]

  FACT -->|live query| TODAY[Today so far]
  DD --> J2[J2 day_close]
  FACT --> J2
  SC --> J2
  J2 --> DAILY[(agg_sales_daily)]
  J2 --> FSD[(fact_stock_daily)]
  DAILY --> J6[J6 month_close]
  J6 --> MONTH[(agg_sales_monthly)]
  J2 --> MONTH
  DAILY --> J3[J3 forecast]
  J3 --> FC[(demand_forecast)]
  FC --> J4[J4 anomaly_check] --> AN[(sales_anomaly)]
  FC --> J5[J5 replenishment] --> REC[(recommendation)]
  DAILY & FC & REC --> J7[J7 briefing]
  J7 <-->|S8| LLM[Claude]
  J7 --> BR[(ai_briefing)]
  ODB -.->|S7 sales-summary| J1[J1 reconcile]
  J1 -.->|"mismatch: re-read that day<br/>from Kafka by timestamp"| MQ
```

### 8.1 Approaches compared

| Criterion | REST pull | Event-driven | Scheduled batch |
|---|---|---|---|
| How | Analytics calls Order's API for sales | Services publish events; Analytics consumes | A job extracts and aggregates at fixed times |
| Freshness | Last poll | Seconds | Next run |
| Load on the till's database | High: every report hits Order | One outbox row per sale | Spike during extract |
| Coupling | Reports break when Order is down | Loose: consumer catches up later | Loose, but timing-dependent |
| Late or duplicate data | Missed updates are lost | Idempotent upserts; late events still land | Recompute the window |
| Heavy computation | Poor fit | Poor fit on its own | Good fit |

**Selected: events for ingestion, scheduled batch for aggregation and forecasting, REST only to serve results**, plus one REST reconciliation check per night to detect missing events.

- **Events** bring each sale into Analytics within seconds without querying `order_db`. "Today so far" is a live query on `fact_sales_line`. Kafka keeps the log, so Analytics can also re-read any past day, or rebuild its tables from scratch, without asking Order for data.
- **Batch** is used where a complete day is needed: daily and monthly rollups, forecasts and reorder suggestions.
- **REST** serves finished results to the web app.

### 8.2 Jobs (APScheduler, Analytics only)

| Job | Schedule | What it does |
|---|---|---|
| J1 `reconcile` | Daily 00:15 | Compare yesterday's and today's `order_count` and `total_amount` per branch with Order's `/internal/sales-summary` (S7); today is included so that "Run now" works in the demo. On a mismatch, start a temporary consumer (its own group id, so the main group's offsets are untouched) on `order.completed` and `order.refunded`. Use `offsets_for_times` to seek to the start of the earliest day that is off, minus a 1-hour margin. Re-apply every event through the normal handler; idempotency skips the ones already stored. Log the result. Nothing is sent to Inventory. |
| J2 `day_close` | Daily 00:30 | Recompute `agg_sales_daily` for **every day in `dirty_day`** (always including yesterday), then clear those markers. Write `fact_stock_daily` for yesterday from `stock_current`. Mark days older than 3 days `FINAL`. Then recompute `agg_sales_monthly` for the month of every day it recomputed. |
| J6 `month_close` | 4th of each month, 02:00. J2 runs the same month step every night for the months it touched, so a late sale also updates its month | For every branch and month, sum the month's daily rows into `agg_sales_monthly`. Mark it `FINAL` if the month has ended and all its days are final. |
| J3 `forecast` | Runs right after J2 succeeds, in the same nightly pipeline | Build a 14-day forecast per branch and SKU. Backtest inside the run: refit without the last 14 days, score that fit against them, and store `wape` next to the baseline's `baseline_wape`. |
| J4 `anomaly_check` | After J3 | Flag branch + SKU pairs selling below `units_low` for 2 days in a row. |
| J5 `replenishment` | After J4 | Expire all unanswered (`PENDING`) recommendations. Compute new ones per branch, all of type `REORDER` (transfer suggestions are deferred). |
| J7 `briefing` | After J5 | For each open branch and for the company: gather yesterday's numbers, call the LLM (S8), validate the answer, and store it in `ai_briefing`. Then pre-generate "Why?" explanations for the new recommendations (at most 20 per branch) into `ai_explanation`. Falls back to a template if the LLM fails. See [9.4](#94-llm-briefings-and-explanations). |

The nightly pipeline is one function, `nightly()` in `jobs/registry.py`, that calls J2 → J3 → J4 → J5 → J7 in order and stops at the first failure (if J3 fails, J5 does not run that night; when it next runs without a recent forecast, the fallback rule in [11.2](#112-when-a-component-is-down) applies). J7 runs last, so an LLM problem can never block reports, forecasts or recommendations. Each run is logged in a `job_run (run_id, job, started_at, finished_at, status, message)` table.

**On demand.** `POST /jobs/{job}/run` (HQ only; `job` is one of `reconcile`, `day_close`, `month_close`, `forecast`, `anomaly_check`, `replenishment`, `briefing`, `nightly`) queues a job, and the scheduler starts it within about 3 seconds. `GET /jobs/runs` shows recent runs. The HQ Jobs page has a "Run" button for each job. The demo needs this, because nobody can wait until 00:30.

**Late data.** Every fact insert marks its `(branch_id, sale_date)` dirty, so a sale that arrives a week late still updates the right day and its month. `FINAL` only means "past the usual late window". A final day can still be restated: J2 recomputes it like any other dirty day, and the run's `job_run` message gives the number of branch-days recomputed.

**Duplicates.** `processed_event` stops a redelivered event. `fact_sales_line` is keyed by `(order_id, line_no, entry_type)` and written with `INSERT … ON CONFLICT DO NOTHING`, so even an event re-read by J1 cannot double-count.

---

## 9. Reporting and forecasting

### 9.1 Questions from the brief

| Question | Answer |
|---|---|
| Where is historical data collected? | `fact_sales_line` and `fact_stock_daily` in `analytics_db`, fed by events. For the demo, a seed generator creates 6 months of sales history and bulk-loads it, so forecasting has history on day one (see [section 12](#12-deployment)). In a real migration the same loader would read the old Django database. |
| How are daily and monthly reports generated? | Daily: J2 at 00:30 rebuilds `agg_sales_daily` for dirty days. Monthly: J2 also refreshes `agg_sales_monthly` each night, and J6 recomputes every month on the 4th, when the previous month's days are all final. Days 1–3 of a month show the previous month as `PROVISIONAL`. |
| Cross-branch comparison | `GET /reports/branches/compare?month=`: revenue, units, orders, average basket, growth vs the same month last year, stockout days. A `GROUP BY branch_id` over the same tables; no extra table. |
| Company-wide | `scope=company`: the same tables summed over all branches, so it always matches the branch reports. |
| When do forecasts run? | Nightly, in the same pipeline right after day close (starts 00:30), or on demand from the HQ "Run now" button. No retraining pipeline; the model is refit on each run. |
| Where are predictions stored? | `demand_forecast` (keyed by run, branch, SKU and date, with low, mid and high values) and `forecast_run`. Recommendations go to `recommendation`. |
| How do managers retrieve results? | Through the web app via the gateway (S5). A branch manager sees only the branches in their token; HQ sees all. The branch dashboard has a card for the reorder suggestions waiting for approval and one for open sales alerts, and beside them an AI briefing written by the LLM from the night's numbers ([9.4](#94-llm-briefings-and-explanations)). CSV export of reports for HQ is deferred (not built); AI analyst charts download as CSV ([9.5](#95-ai-analyst)). |

### 9.2 Forecast method

Keep it explainable:

1. **SKU with at least 8 weeks of history:** Holt-Winters exponential smoothing with weekly seasonality (statsmodels), on daily units.
2. **SKU with 2–8 weeks of history:** the average of the same weekday over the last 4 weeks.
3. **New SKU or new branch (under 2 weeks of history):** the category average per SKU at branches in the same region, over the last 28 days.

`units_mid` is the forecast. `units_low` and `units_high` are `mid ± 1.28 × σ`, where σ is the standard deviation of the last 28 days of forecast errors (an 80% band); `units_low` never goes below 0. To avoid extra Holt-Winters fits, the errors are the one-day-ahead errors of the weekday average (rule 2) for every method; under rule 3, σ is half the forecast. Holidays from `calendar` added as a multiplier learned from last year are deferred (not built).

Report `wape = Σ|actual − forecast| / Σ actual` per run, and show it next to a "same weekday last week" baseline so the team can show the forecast is better than guessing. It is a backtest inside the run: the last 14 days are held out, the forecast is refit without them, and both are scored on weekly totals per SKU.

### 9.3 From forecast to reorder quantity

```
D      = Σ units_mid over the next (lead_time_days + review_days) days
safety = z × σ × √(lead_time_days + review_days)       z = 1.65 for service_level 0.95
target = D + safety
need   = target − on_hand − on_order
qty    = 0 if need ≤ 0, else max(min_order_qty, round_up_to_pack(need))
```

`service_level` and `review_days` come from `stock_policy`. With no row for the branch and category, J5 uses 0.95 and 1 day (the `/stock-policies` endpoints are deferred). Lead time and minimum order come from the SKU's preferred supplier, and the pack size from the SKU; a SKU with no preferred supplier gets no suggestion.

**Transfers before reorders (deferred, not built: every suggestion is a REORDER):** if another branch's `on_hand` exceeds its own `target × 2`, suggest a TRANSFER of the surplus (up to `need`) instead of a REORDER.

Each recommendation stores a human-readable `reason`. Managers approve, edit or reject. Decisions are kept, so the team can report how often suggestions were accepted.

### 9.4 LLM briefings and explanations

**Rule: the LLM explains numbers, it never produces them.** Totals, forecasts and reorder quantities all come from the code above. The LLM receives those finished numbers and turns them into text for managers. A wrong sentence can't change a stock level, a report or an order.

| Feature | When | Input sent to the LLM | Output | Shown where |
|---|---|---|---|---|
| **Morning briefing** | J7, nightly or "Run now" | Per branch: yesterday's revenue, units and orders vs the same weekday last week, and units vs forecast; top 5 SKUs up and down; SKUs at stockout risk (days of cover < lead time); number of pending recommendations; open anomalies; latest WAPE | `{headline, highlights[3], risks[≤3], actions[≤3]}` | Card on the branch dashboard; a company version on the HQ dashboard |
| **"Why?" on a recommendation** | Pre-generated by J7 for new `PENDING` recommendations (the 20 largest per branch); generated on click only if missing. Stored in `ai_explanation` | The recommendation's numbers: forecast demand over lead time, safety stock, on hand, on order, pack size, min order, supplier lead time | `{text}`: 2–3 plain sentences | Expandable row on the reorder suggestions screen |

**Prompting.** The system prompt says: use only numbers from the input JSON, don't invent figures, be short, write in English. The input is passed as JSON. Each prompt has a `prompt_version` stored with its output, so wording changes can be compared. With Ollama, temperature is 0.2 for stable wording; the Agent SDK uses Claude's default.

**Validation.** The reply must parse against the JSON schema. A light check also compares every number in the text with the numbers in `input_json`. If either check fails, or the call fails or takes over 60 seconds, J7 retries once. If it fails again, it stores a **template briefing** built in code, for example "BR-04: revenue $1,240.00 on 2026-11-28 (-8.0% vs the same day last week)", "3 SKUs at stockout risk", "Review 12 reorder suggestions", with `status = FALLBACK`. A "Why?" falls back to a template sentence the same way. The dashboard labels these, so a manager always knows whether the text came from the LLM.

**Performance.** Claude takes about 7 s per explanation and 9–20 s per briefing (measured Nov 29: 6 briefings and 35 explanations in 334 s). A local 12B model can take a minute or more per call on a laptop without a GPU. Either way, briefings are **generated ahead of time**, and a page only reads `ai_briefing`. "Why?" explanations are generated by J7 too, so clicking the button is instant. To keep the run short, J7 explains at most 20 recommendations per branch, largest quantity first; any others are generated on click. Before the demo, run `POST /jobs/briefing/run` so everything is ready.

**Model choice.** The default is `claude-opus-5-5` (`CLAUDE_MODEL`); `claude-sonnet-5-5` is faster if J7 runs long. With Ollama, `OLLAMA_MODEL` picks the model, such as `gemma4:12b`. The model name is stored with every output and shown on the card.

### 9.5 AI analyst

A chat screen for managers and HQ (`POST /analyst/ask`). A manager types a question, such as "Which products were refunded most last month?", and gets a short answer, with up to two charts.

**Same rule as 9.4: code computes every number.** Claude never writes SQL and never sees a database. It can only call a fixed set of read-only tools, which run inside the Analytics process and query `analytics_db` through the ORM:

| Tool | Returns |
|---|---|
| `dashboard` | The user's own dashboard page with its figures as the page shows them: a branch manager's branch page (today so far, last 30 days, this month vs last, stock counts, reorder suggestions, sales alerts, briefing), or HQ's company page for a month (open branches, revenue and orders tiles, the branches table with growth vs last year and stock-out days, best sellers, briefing). Each card's figures come from the function its endpoint calls |
| `list_branches`, `find_products` | The branches (with OPEN or CLOSED) and products the user may see |
| `sales_history` | Revenue, units, orders, refunds, basket size and busiest days for any period, from the sale and refund lines (so today is included), grouped by product, category, branch, day or weekday |
| `stock`, `reorders`, `sales_alerts`, `forecast` | Current stock with running-low and below-zero counts, pending suggestions, open alerts, the demand forecast |
| `calculate`, `describe` | Arithmetic and summary statistics on figures already returned |
| `show_chart`, `histogram` | A chart drawn under the answer from figures already returned |

- **Access.** Every tool is limited to the branches in the user's token. A branch manager cannot ask about another branch. A manager of several branches must name one for `dashboard`, and every result that can span branches says whose figures it holds (`scope`).
- **Check.** Every number in the answer and in each chart must appear in a tool result, the question or today's date. If one doesn't, the question is asked once more. If that fails too, the reply is a fixed refusal ("I couldn't answer that with figures I could check"), with `status = REFUSED`. A chart tool refuses a number that no earlier tool returned.
- **Limits.** No file, shell or web tools. At most 12 turns and 55 seconds per attempt, 20 rows per tool result (`sales_history` by day lists every day), 400 days per query, and the last 4 turns of the conversation as context.
- **Streaming.** The reply is NDJSON: one line as each tool starts, so the screen shows progress, then the answer.
- **Report.** The screen prints one answer or the whole conversation as a report (the browser's print dialog saves it as PDF), and each chart downloads as CSV.

The analyst runs only on request, so it is never on the path of a sale, a report or the nightly jobs. It always uses Claude (`CLAUDE_MODEL`), whatever `LLM_PROVIDER` is set to. Without a Claude token it answers with the refusal.

---

## 10. Front end

One React app. After login, the app reads `roles` from the login response (the same list as in the JWT) and shows only the matching menus. A user with several roles, such as a manager who also works the till, can switch between them.

| Area | Role | Screens | APIs |
|---|---|---|---|
| **HQ** | `HQ_ADMIN` | Branches (list, create, close) · Users & role grants · Products, SKUs & prices · Suppliers · Company dashboard with the company AI briefing · Branch comparison · AI analyst · Stock policies · Jobs ("Run now", run history) | Admin, Catalog, Analytics |
| **Branch** | `BRANCH_MANAGER` | Branch dashboard (AI morning briefing card, today so far, daily and monthly) · AI analyst (chat, charts, report) · Stock (search, low stock, negative stock, movement history) · Purchase orders & goods receipt · Transfers · Forecast vs actual chart · Sales alerts · Reorder suggestions (approve, edit, reject, "Why?" explanation) · Sales history & refunds | Inventory, Analytics, Order |
| **POS** | `CASHIER`, `BRANCH_MANAGER` | Sell screen (scan or search → cart → payment → receipt) · Today's sales for this branch | Order; Inventory for the stock count |

The POS screen sells through Order alone, so a cashier can keep selling if Catalog, Inventory or Analytics is down. When an item goes into the cart the till also reads its count from Inventory (`GET /stock`), shows it, and stops the quantity there; if that read fails the till does not cap, and the check at the sale still applies. With Inventory down the sale is not stock-checked ([11.2](#112-when-a-component-is-down)).

Suppliers, stock policies and transfers are in the design but have no screen yet, and role switching is not built: a user with several roles sees the menus of all of them at once. [13.2](#132-demo-priority) lists what is built.

---

## 11. Failure handling and design rationale

### 11.1 What must be immediate, what can be asynchronous

| Immediate (REST) | Asynchronous (events) | Scheduled |
|---|---|---|
| Login, POS item lookup, completing a sale and taking its stock, refunds, stock lookups, receipts, approving a reorder, reading reports | Stock put back after a refund, stock deduction for a sale made while Inventory was unreachable, reference-data copies, facts into Analytics, approved reorder into Inventory | Daily and monthly rollups, forecasts, anomalies, reorder suggestions, reconciliation |

A sale must answer the cashier immediately, and it must not sell stock the branch does not have, so Order takes the stock from Inventory in the same request (S9). Updating reports a few seconds later has no business cost.

### 11.2 When a component is down

| Down | Effect | Recovery |
|---|---|---|
| **Inventory** | POS sales continue without a stock check: S9 gets no answer, and Order completes the sale anyway. Stock and receipt screens show an error (transfer screens are deferred). | `order.completed` events stay in Kafka. On restart the `inventory` consumer group resumes from its last committed offset and deducts them. A count that went below zero shows as "Negative" on the stock screen. |
| **Catalog** | POS sales continue from `product_cache` and `price_cache`. Only a SKU never seen before fails ("price unavailable"). HQ cannot edit products. | Nothing to replay; Catalog publishes from its outbox when back. |
| **Analytics** | Tills and stock unaffected. Dashboards, forecasts and suggestions unavailable. | Events stay in Kafka. On restart the `analytics` consumer group catches up from its committed offset, marks days dirty, and the next J2 fixes the rollups. |
| **Forecast job fails** | J3 is not retried (automatic retries are not built), and the nightly pipeline stops there, so J4, J5 and J7 do not run that night. When J5 next runs, for example from "Run now", it uses the previous run if it is at most 2 days old. Otherwise it uses a fallback rule (28-day average demand) and labels suggestions "28-day average" (`fallback` in the API). | The failed run is marked `FAILED` in `forecast_run` and `job_run`, visible on the HQ "Scheduled jobs" screen. Run `forecast` or `nightly` again from there. |
| **LLM (Claude or Ollama)** | Briefing cards show the template text, labelled "Automatic summary". "Why?" shows a template sentence built from the recommendation's numbers, with the same label. The AI analyst, which always uses Claude, answers with its refusal when Claude is down. Reports, forecasts, recommendations and approvals are unaffected, because J7 runs last and nothing depends on it. | Run `POST /jobs/briefing/run` once the LLM is back. |
| **LLM returns bad JSON or wrong numbers** | Schema or number check fails → one retry → template briefing, `status = FALLBACK`. | Look at `input_json` and `output_json` in `ai_briefing`, adjust the prompt, and bump `prompt_version`. |
| **Admin** | New logins fail. Already logged-in users keep working until their token expires (8 hours after login), because every service verifies tokens itself with the public key in its settings. | None needed. |
| **Kafka** | Business writes continue. Events pile up in each service's `outbox`. Stock and reports stop updating. | The relay retries and publishes in order when the broker is back; consumers resume from their committed offsets. |
| **A consumer keeps failing on one event** | That event goes to `<topic>.dlq` after 3 attempts, so it doesn't block the partition. | Fix the bug, then re-publish the DLQ message to its source topic. Idempotency makes this safe. |
| **Order** | POS cannot sell. This is the one critical service. | Production would run 2 replicas behind the gateway (Compose runs one). A retry with the same `order_id` is safe. |

### 11.3 Missing, delayed or duplicate events

| Problem | Protection |
|---|---|
| Lost before publishing | Transactional outbox: the event is saved with the business change. |
| Lost after publishing | Producer uses `acks=all` and idempotence. Kafka retains the log, and consumers commit offsets only after their DB transaction, so a crash means redelivery, not loss. Failed events go to `<topic>.dlq`. Nightly J1 compares with Order's totals and re-reads the day from Kafka on a mismatch. |
| Delayed | `dirty_day` marks the affected day; the next J2 recomputes it whatever its age. |
| Duplicate | `processed_event` primary key; natural-key upserts in `fact_sales_line`; `UNIQUE` on `stock_movement` and on `purchase_order.recommendation_id`. |
| Out of order | Message keys keep one order's events, and one branch-SKU's stock changes, in a single partition. `stock.adjusted` also carries `version`, so older snapshots are ignored. Facts are keyed upserts, so arrival order doesn't matter. |
| Consumer started late or wiped | Consumers start from `earliest`. Compacted reference topics rebuild every local copy. |

### 11.4 Real-time, nightly or monthly

| Data | When | Why |
|---|---|---|
| Today-so-far sales, current stock | Real time (seconds) | Managers act on them during the day |
| Daily sales and closing stock per SKU | Nightly 00:30 | Needs the whole day; feeds the forecast |
| Forecasts, anomalies, reorder suggestions | Nightly after day close | Needs a final day; ready before branches open |
| Monthly totals | 4th of the month | Waits out late refunds and late events |

### 11.5 Consistency, scalability and trade-offs

- **Consistency.** Strong inside each service (one PostgreSQL transaction per change, including its outbox row). Eventual between services, usually within seconds. A sale is the exception: Order takes the stock from Inventory synchronously (S9) under a row lock, so two tills cannot both sell the last unit. Accepted trade-off: when Inventory cannot be reached the sale still goes through, and stock can then go negative until a manager corrects the count.
- **Scalability.** Order and Inventory are stateless behind the gateway and can run several replicas. Analytics jobs run off-hours and never touch operational databases, so month-end reports cannot slow the tills.
- **Trade-offs.**
  - Kafka instead of RabbitMQ: a heavier container (about 1 GB RAM), no built-in dead-letter queue (we write `.dlq` topics ourselves), and offset handling needs care. In return, the retained log gives replay, catch-up for late consumers and cache rebuilds with no extra endpoints. A single broker with replication factor 1 is not fault tolerant; production would run 3 brokers.
  - No schema registry: events are JSON with an `event_version` in the envelope. Consumers ignore unknown fields, so adding a field is never a breaking change.
  - APScheduler instead of Airflow or Celery: no DAG UI or distributed workers, but the nightly pipeline is a single sequence of jobs on one service, and `job_run` gives the run history.
  - PostgreSQL instead of ClickHouse: fine at this scale; the star schema can move to a columnar store later unchanged.
  - Merged Admin and Analytics services: fewer moving parts, at the cost of coarser deployment. The internal module boundaries match the full design, so splitting later is mechanical.
  - Statistical forecast instead of ML: less accurate on complex patterns, but explainable and needs no training pipeline.
  - A hosted LLM (Claude through the Agent SDK) instead of a local one: better text, about 7 s per answer on any laptop, and no GPU or model download. In return, aggregated business numbers leave the machine (no personal data), it needs internet and a Claude plan, and the token is personal: Anthropic does not allow a product others use to run on claude.ai logins, so a shared deployment would use an API key. Ollama stays as `LLM_PROVIDER=ollama` for an offline run where no data leaves the machine. Either is acceptable because the LLM only writes short summaries, ahead of time, from numbers we already computed. Keeping the LLM out of every decision path means a wrong or missing answer can't corrupt data.

### 11.6 Business rules the services enforce

Each rule is enforced on the server, by the service that owns the data. The screens repeat some of them so the user sees the problem earlier, but a direct API call gets the same answer.

| Rule | Enforced by | Refusal |
|---|---|---|
| A sale cannot take more of a SKU than the branch has on hand. Quantities are added up across the lines of the order, and a SKU with no stock row counts as 0. | Inventory, asked by Order (S9) | 409 `INSUFFICIENT_STOCK` |
| A stock adjustment cannot take `on_hand` below zero. An adjustment upward is always allowed, so a wrong count can be corrected. | Inventory | 409 `INSUFFICIENT_STOCK` |
| A receipt against a purchase order cannot exceed what is left to receive, name a SKU that is not on the order, or use a closed order or another branch's order. | Inventory | 400 `VALIDATION_ERROR`, 409 `PO_CLOSED`, 404 `NOT_FOUND` |
| No sale at a closed branch, and no sale of a discontinued product. | Order | 409 `BRANCH_CLOSED`, 422 `ITEM_NOT_FOUND` |
| The payments of a sale must add up to the total Order computed from its own prices. | Order | 400 `PAYMENT_MISMATCH` |
| The same `order_id`, `adjustment_id`, `receipt_id` or approved recommendation is applied once. | Order, Inventory | 200 with the first result |
| A reorder suggestion is decided once. An edited quantity must be a whole number of supplier packs and at least the supplier's minimum order. No reorder is approved for a closed branch, and J5 suggests none. | Analytics | 409 `ALREADY_DECIDED`, 400 `VALIDATION_ERROR`, 409 `BRANCH_CLOSED` |
| A selling price must be above 0.00. | Catalog | 400 `VALIDATION_ERROR` |
| A barcode or SKU code belongs to one product. | Catalog | 409 `BARCODE_TAKEN`, `SKU_TAKEN` |
| An HQ admin cannot disable their own account or revoke their own HQ role, so the company always keeps one working admin. | Admin | 409 `CANNOT_DISABLE_SELF`, `CANNOT_REVOKE_OWN_ADMIN` |
| A role at a branch needs an open branch. Closing a branch revokes its role grants. | Admin | 400 `VALIDATION_ERROR` |
| Staff act only on branches their token grants: a cashier sells, a manager refunds, adjusts, receives and decides reorders, HQ edits reference data. | Every service (`HasRole`) | 403 `PERMISSION_DENIED` |

Not enforced, by decision: a refund has no time limit and is always for the whole order; a disabled user's token stays valid until it expires (at most 8 hours); a branch can be closed while it still holds stock or open purchase orders.

---

## 12. Deployment

`docker compose up` starts:

| Container | Image / command | Port |
|---|---|---|
| `web` | React build served by Nginx | internal |
| `gateway` | Nginx: `/` → web, `/api/<service>/<path>` → `<service>:8000/<path>` for admin, catalog, inventory, order and analytics (prefix stripped) | **8080** (`GATEWAY_PORT`), the only port the app needs |
| `admin`, `catalog`, `inventory`, `order`, `analytics` | Each service's image: migrations, then `gunicorn` with 2 workers | internal |
| `admin-relay`, `catalog-relay`, `inventory-worker`, `order-worker`, `analytics-worker` | Same image as the service, command `manage.py run_worker`: outbox relay, plus the Kafka consumer for services that consume | — |
| `analytics-scheduler` | Analytics image, `manage.py run_scheduler` (APScheduler) | — |
| `postgres` | PostgreSQL 16. The init script creates 5 databases and 5 users, and revokes `CONNECT` from `PUBLIC` | 5432 (dev) |
| `kafka` | `apache/kafka` 4.x, single broker in KRaft mode, heap capped at 512 MB | 9094 (host scripts) |
| `kafka-init` | Runs once: creates every topic in [6.4](#64-kafka-topics-and-consumer-groups) with its partitions and cleanup policy, and a `.dlq` topic for each, then exits. Services wait for it to finish. | — |
| `kafka-ui` | Web UI for topics, messages, consumer-group lag and DLQs | 8081 (dev and demo) |

**The LLM is not a Compose service.** The Claude Agent SDK and its Claude Code binary are installed in the Analytics image; Analytics, its worker and its scheduler get `CLAUDE_CODE_OAUTH_TOKEN` and `CLAUDE_MODEL` from `.env`. Before the demo, check that a briefing card says "Written by claude-opus-5-5". Teammates without a token set `LLM_PROVIDER=fake`. With `LLM_PROVIDER=ollama`, Ollama runs natively on the host machine and Analytics reaches it at `OLLAMA_URL` (default `http://host.docker.internal:11434`).

**Seed data** (`docker compose run --rm seed`), in two parts:

1. **Reference data through the real APIs:** 5 branches, 200 SKUs in 10 categories, prices, 10 suppliers (one per category) with terms, and a manager and a cashier for each branch. The shop and the HQ admin are created when Admin first starts. Stock policies are not seeded (their endpoints are deferred), so J5 uses its defaults. These go through the services, so the events reach every local copy the normal way.
2. **History through a bulk loader:** a generator creates 6 months of sales (about 85,000 orders, with weekday patterns and some trend). They are bulk-inserted into `order_db` and `fact_sales_line` directly, not sent through Kafka, because publishing that many events would be slow and adds nothing to the demo. The loader then sets realistic `stock_level` rows in Inventory and runs J2 and J6 over the whole history. Last, the seed runs the nightly pipeline once, so forecasts, suggestions and briefings are ready. This is described in the presentation as the "historical import" from the old system.

Generated history never touches the live topics. It is loaded into both `order_db` and `analytics_db`, so J1 finds the two in agreement.

Observability (minimum): each request gets an `X-Request-ID` at the gateway, which is passed on and logged by every service and copied into events as `correlation_id`. `GET /health` on every service.

---

## 13. Team split and build order

### 13.1 Team split

| Member | Owns |
|---|---|
| **M1** | Front end: all three role areas, auth handling, charts |
| **M2** | `retail-common` library (JWT, outbox relay, Kafka consumer, DLQ), gateway, Docker Compose, Kafka topics (`kafka-init`), **Admin** and **Catalog** services, reference seed data |
| **M3** | **Order** and **Inventory** services and the events between them |
| **M4** | **Analytics**: consumer, star schema, jobs J1–J7 and the scheduler, forecast and reorder logic, history generator and bulk loader, LLM client and prompts. M1 builds the briefing card and the "Why?" button. |

**Build order** (each step is demoable):

1. **Skeleton.** Compose file with Postgres, Kafka, `kafka-init` and `kafka-ui`; 5 empty services with `/health`; gateway routing; shared library; login with JWT. M1 builds the app shell and the login screen.
2. **Reference data.** Admin branches and users, Catalog products and prices, events E1–E4 landing in every copy table.
3. **Selling.** POS screen → Order → `order.completed` → Inventory deducts stock. Refunds.
4. **Stock operations.** Adjustments, ad hoc receipts, stock screens.
5. **Reporting.** Facts, J2 and J6, daily, monthly, comparison and company dashboards. History generator and bulk loader.
6. **AI.** J3 forecast, J5 recommendations, approval → E8 → purchase order → receipt. "Run now" job endpoints. Then J7 LLM briefing and "Why?" explanations (fake provider first, then Ollama, then Claude by default).
7. **Hardening.** J1 reconciliation, failure demos (stop Inventory during a sale, then restart it), README and presentation.

Steps 2–4 and 5 can run in parallel once step 1 is done, because M4 can work from generated events before Order is finished.

### 13.2 Demo priority

Everything in this document stays as the design. This is what is built, as of the submission on **4 December 2026**.

| Status | Items |
|---|---|
| **Built and shown live** | Login with role-based menus · POS sale and whole-order refund · stock checked and taken at the sale (S9), with `order.completed` as the fallback · stock screen with movement history · daily, monthly, cross-branch and company reports · forecast vs actual chart · reorder suggestion → approve → purchase order → goods receipt · J1 reconciliation · "Run now" job buttons · J7 LLM morning briefing card (branch and company) · "Why?" explanation on recommendations · template fallback when the LLM is unavailable · J4 sales alerts on the branch dashboard · AI analyst chat with charts and a downloadable report ([9.5](#95-ai-analyst)) · HQ screens for branches, users and role grants, products and prices · scripted failure drills (`scripts/demo/drill.py`): Inventory down, Analytics down, LLM down, malformed event to the DLQ, cross-database access refused by Postgres · deployment on Railway ([deploy-railway.md](../deploy-railway.md)) |
| **Seeded or defaulted, no screen** | Suppliers and supplier terms (seeded through Catalog's API) · stock policies (J5 uses a 95% service level and a 1-day review period unless a `stock_policy` row says otherwise; the `/stock-policies` endpoints are not built) |
| **Deferred: in the design, not built** | Inter-branch transfers and TRANSFER recommendations (every suggestion is a REORDER) · CSV export of reports (analyst charts do download as CSV) · switching between several roles · the holiday multiplier in the forecast |

### 13.3 Timeline

| Dates | Goal |
|---|---|
| Nov 23–24 | Build step 1 (skeleton) |
| Nov 25–27 | Steps 2–4 (M2, M3) in parallel with step 5 on generated events (M4) |
| Nov 28–30 | Steps 5–6: seed history, rollups, dashboards, forecast, recommendations → PO → receipt. Nov 30: J7 LLM briefing and "Why?" |
| Dec 1–2 | Step 7: J1, failure demo, bug fixes, a full run on a clean machine |
| Dec 3 | Slides (export the Mermaid diagrams in this document) and rehearsal |
| Dec 4 | Submission, presentation and live demo |

---

## 14. Changes from the architecture review

Review of 2026-11-22. All changes are already applied in the sections above.

| # | Change | Reason |
|---|---|---|
| 1 | **Kafka replaces RabbitMQ** (single KRaft broker, one topic per event type, compacted reference topics) | The retained log removes three workarounds: events lost before a queue existed, Order's `/internal/replay` endpoint, and a resync job to rebuild caches. It also matches the full target architecture. |
| 2 | **APScheduler replaces Celery + beat** | With Kafka, Celery would need a broker of its own. The nightly jobs are one sequence on one service. |
| 3 | **`REVOKE CONNECT ... FROM PUBLIC`** in the Postgres init script | Postgres lets any user connect to any database by default, so "one user per service" alone did not enforce isolation. |
| 4 | **J1 re-reads the day from Kafka** with a temporary consumer group instead of asking Order to replay | The old replay would have re-sent sales to Inventory too. Now only Analytics re-reads, and Order no longer needs a replay endpoint. |
| 5 | **"Run now" job endpoints** (`POST /jobs/{job}/run`) and a `job_run` table | The demo cannot wait until 00:30 for reports and forecasts. |
| 6 | **Seed history through a bulk loader**, reference data through the real APIs | There is no old Django database to import. Sending about 90,000 historical orders through Kafka would be slow. |
| 7 | **DLQ simplified** to 3 attempts, then `<topic>.dlq` | Kafka has no built-in dead-letter queue. A simple rule written once in `retail-common` is enough. |
| 8 | **Mantine + TanStack Query** added to the front end; **public key from an env var** instead of JWKS; **one monorepo** | Saves time with no architectural cost. |
| 9 | **Demo priority and timeline** (13.2, 13.3) | 12 days remain, and nothing is built yet. |
| 10 | **LLM insights via Claude** (added after the review; first built on local Ollama, which remains an option): J7 briefing, "Why?" explanations, S8, `ai_briefing` and `ai_explanation` tables, template fallback | Adds a visible generative-AI feature to Task 5. The LLM only narrates computed numbers, so it can't corrupt data, and it is never on a critical path. |
