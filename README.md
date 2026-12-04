# Multi-Branch Shop Order Management System

Advanced Programming group project (MSAI-530), team **Works On My Container**: a microservices redesign of a multi-branch retail system, with reporting, forecasting and an LLM assistant. Five Django services, one database each, connected by Kafka events, with a React staff app.

## Submission

| Required | Where to find it |
|---|---|
| **Complete source code** | This repository: [`services/`](services) (the five services), [`libs/retail_common`](libs/retail_common) (shared library), [`web/`](web) (React app), [`infra/`](infra), [`seed/`](seed), [`scripts/`](scripts). See [Repository layout](#repository-layout). |
| **Architecture diagrams** | [docs/diagrams](docs/diagrams): 12 diagrams as PNG and SVG. The table below links each one. |
| **Technical documentation** | [Design document](docs/reduced-scope/option-a-staff-app.md) (all five tasks) · API reference per service: [Admin](services/admin/API.md), [Catalog](services/catalog/API.md), [Inventory](services/inventory/API.md), [Order](services/order/API.md), [Analytics](services/analytics/API.md) · [Deployment guide](docs/deploy-railway.md) · [Implementation plan](docs/implementation-plan.md) |
| **Presentation slides** | [docs/presentation/works-on-my-container.pptx](docs/presentation/works-on-my-container.pptx) |
| **Working system demonstration** | Live: [Deployment](#deployment). On a laptop: [Run it](#run-it), then [Demo walkthrough](#demo-walkthrough) and [Failure demos](#failure-demos). |

## The five tasks

| Task | Design document | Diagrams | Slides |
|---|---|---|---|
| 1. Service decomposition | [§4 Services](docs/reduced-scope/option-a-staff-app.md#4-services) | [Architecture](docs/diagrams/01-architecture-overview.png) | 4, 14 |
| 2. Database conceptual design | [§5 Database design](docs/reduced-scope/option-a-staff-app.md#5-database-design) | [admin](docs/diagrams/02-admin-db.png) · [catalog](docs/diagrams/03-catalog-db.png) · [inventory](docs/diagrams/04-inventory-db.png) · [order](docs/diagrams/05-order-db.png) · analytics [1](docs/diagrams/06-analytics-db.png), [2](docs/diagrams/07-analytics-db-2.png), [3](docs/diagrams/08-analytics-db-3.png) · [cross-service references](docs/diagrams/09-how-services-reference-each-other-s-data.png) | 5–6, 15–19 |
| 3. Service communication matrix | [§6 Communication matrix](docs/reduced-scope/option-a-staff-app.md#6-communication-matrix) (the matrix, every REST call and event with its fields and trigger) | [POS sale flow](docs/diagrams/10-pos-sale.png) · [reorder flow](docs/diagrams/11-nightly-reorder-and-approval.png) | 7–8 |
| 4. Data pipeline and aggregation | [§8 Data pipeline and aggregation](docs/reduced-scope/option-a-staff-app.md#8-data-pipeline-and-aggregation) | [Data pipeline](docs/diagrams/12-data-pipeline-and-aggregation.png) | 9 |
| 5. AI and reporting integration | [§9 Reporting and forecasting](docs/reduced-scope/option-a-staff-app.md#9-reporting-and-forecasting) | [Reorder flow](docs/diagrams/11-nightly-reorder-and-approval.png) | 10 |
| Design rationale: consistency, failure handling, scalability, trade-offs | [§11 Failure handling and design rationale](docs/reduced-scope/option-a-staff-app.md#11-failure-handling-and-design-rationale) | | 11 |

What is built and what is design only: [design document §13.2](docs/reduced-scope/option-a-staff-app.md#132-demo-priority). The assignment brief is in [docs/instruction.md](docs/instruction.md).

## Run it

You need Docker Desktop (give it at least 8 GB of memory) and Python 3 for one setup script.

```bash
pip install cryptography
python scripts/gen_env.py          # once: creates .env with secrets and JWT keys
docker compose up -d --build       # first build takes a few minutes
docker compose run --rm seed       # demo data: about 5 minutes, safe to run again
```

`seed` creates the branches, users, products, prices and suppliers through the APIs, loads about 6 months of sales history, then runs the nightly jobs once (day close, forecast, sales alerts, reorder suggestions, briefings), so every screen has data. With a Claude token in `.env`, the briefing step also asks Claude for up to 100 "Why?" explanations, so allow about 15 minutes.

| URL | What |
|---|---|
| http://localhost:8080 | Web app and APIs (`/api/<service>/...`) |
| http://localhost:8081 | Kafka UI: topics, messages, consumer lag, DLQs |

Port 8080 taken? Set `GATEWAY_PORT=8090` in `.env` and use http://localhost:8090. Port 8081 taken (an Expo or Metro dev server uses it)? Set `KAFKA_UI_PORT=8082` and use http://localhost:8082 for Kafka UI.

**LLM.** Briefings, "Why?" explanations and the AI analyst use Claude through the Claude Agent SDK, billed to your Claude plan (Pro, Max, Ultra, Team or Enterprise). Run `claude setup-token`, put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`, and run `docker compose up -d` again. The model is `CLAUDE_MODEL` (default `claude-opus-5-5`). The token is personal: use it only on your own machine. Without one, set `LLM_PROVIDER=fake`: the text then comes from the code template, checked the same way. `LLM_PROVIDER=ollama` still works with Ollama on the host. The AI analyst always uses Claude, so it needs the token whatever the provider.

Check that everything is up:

```bash
docker compose ps                                   # kafka-init "Exited (0)" is expected
curl http://localhost:8080/api/analytics/health
python scripts/smoke.py                              # sell, watch stock and sales update, refund (~30 s)
```

**Deployed.** The same images also run on Railway: see [Deployment](#deployment).

## Demo accounts

Every password is `demo1234`.

| Email | Role | Sees |
|---|---|---|
| `hq@demo.local` | HQ admin | Company dashboard (briefing, branch comparison, best sellers), branches, users, products, scheduled jobs, AI analyst |
| `manager.br01@demo.local` … `manager.br05@demo.local` | Branch manager | Branch dashboard (briefing, sales alerts), AI analyst, stock, sales history, reorder suggestions, forecast, purchase orders, POS |
| `cashier.br01@demo.local` … `cashier.br05@demo.local` | Cashier | POS and today's sales |

Branches: BR-01 Riverside, BR-02 Toul Kork, BR-03 Old Market, BR-04 Battambang Centre, BR-05 Ochheuteal.

## Demo walkthrough

1. **HQ** (`hq@demo.local`): the company dashboard shows the morning briefing, revenue by branch and best sellers. Pick another month at the top right.
2. **Sell** (`cashier.br04@demo.local`): POS → search an item → pay. In Kafka UI, `order.completed` and `stock.adjusted` appear. Raise the quantity above what the branch has in stock and the sale is refused: "Only 5 of … in stock, 6 asked for".
3. **Manager** (`manager.br04@demo.local`): "Today so far" on the branch dashboard includes the sale, and Stock shows the lower count.
4. **Forecast**: the chart shows 8 weeks of sales, the 14-day forecast with its range, and the WAPE next to the "same day last week" baseline.
5. **Reorder**: Reorder suggestions → "Why?" explains a suggestion → Approve. Within a few seconds the purchase order appears under Purchase orders. Receive it, and Stock goes up by that amount.
6. **AI analyst**: ask "Which products were refunded most last month?". Claude calls read-only tools over the reporting tables and answers, with a chart when one helps; every number is checked against the tool results. "Download report" opens the browser's print dialog, where the answer can be saved as a PDF.

The nightly jobs run at 00:30 Phnom Penh time. To refresh them now, log in as HQ → Scheduled jobs → Run now (`nightly` runs all of them in order).

## Failure demos

Each one is also scripted and timed. With the stack up, from the repo root (set `GATEWAY_PORT` if the gateway isn't on 8080):

```bash
python3 scripts/demo/drill.py inventory   # about 20 s
python3 scripts/demo/drill.py analytics   # about 10 s
python3 scripts/demo/drill.py llm         # about 45 s; afterwards run `briefing` again for Claude's text
python3 scripts/demo/drill.py dlq         # about 5 s
python3 scripts/demo/drill.py db          # about 1 s
```

The sales drills make real sales at BR-01 (`--branch` to change it). Each drill puts the stack back the way it found it and prints `PASS` or the step that failed.

**Inventory down, stock catches up.**

```bash
docker compose stop inventory inventory-worker
```

Sell something at the POS: the sale succeeds. Order asks Inventory to check and take the stock, gets no answer within half a second, and completes the sale anyway. In Kafka UI → Consumers, the `inventory` group shows lag on `order.completed`. Then:

```bash
docker compose start inventory inventory-worker
```

The lag drains and the Stock page shows the lower count within seconds. Each sale is applied once: the movement table has a unique key per order line.

**Analytics misses a sale, J1 finds it.** Stop the Analytics consumer, sell something at the POS, then run HQ → Scheduled jobs → Run now `reconcile`:

```bash
docker compose stop analytics-worker
```

The run's message shows the branch behind Order (for example `BR-01 0 orders $0.00 vs Order 1 orders $3.08`), the events it re-read from Kafka, and `Now every branch matches Order`. Start the consumer again (`docker compose start analytics-worker`): it skips the sale as a duplicate. Deleting a row from `fact_sales_line` and running `reconcile` brings it back the same way. Run `day_close` afterwards to update the reports.

**LLM down, the briefing falls back.** Blank `CLAUDE_CODE_OAUTH_TOKEN` in `.env`, run `docker compose up -d`, then HQ → Scheduled jobs → Run now `briefing`. Each briefing and explanation is tried twice, then the code template is stored, and the card says "Automatic summary" instead of "Written by claude-opus-5-5". Put the token back, run `docker compose up -d` and `briefing` again to get LLM text back. The same fallback happens when the model's reply has the wrong shape or quotes a number that isn't in the input.

**A malformed event goes to the DLQ.** `drill.py dlq` publishes a message to `order.completed` that is not a valid event. Analytics and Inventory each send it to `order.completed.dlq`, with the error and the consumer group in the headers (Kafka UI → Topics → `order.completed.dlq` → Messages), and carry on: their lag goes back to 0.

**Each service is locked to its own database.**

```bash
docker compose exec postgres psql -U order_svc -d inventory_db -c "select 1"
# FATAL:  permission denied for database "inventory_db"
```

## Tests

```bash
docker compose exec analytics pytest       # also: admin, catalog, inventory, order
cd web && npm run typecheck && npm run lint
```

Tests run against each service's database inside a transaction that is rolled back, so they leave the demo data alone.

## What's running

| Container | Role |
|---|---|
| `gateway` | Nginx: `/` → web, `/api/<service>/<path>` → `<service>:8000/<path>` |
| `web` | React app (Vite + Mantine), built and served by Nginx |
| `admin`, `catalog`, `inventory`, `order`, `analytics` | Django REST services, one database each |
| `*-relay`, `*-worker` | Outbox relay (publishes events) + Kafka consumer, same image as the service |
| `analytics-scheduler` | APScheduler: nightly jobs and "Run now" requests. Exactly one instance. |
| `postgres` | One server, 5 databases, 5 users; each user can only connect to its own database |
| `kafka` | Single broker, KRaft mode. Topics are created by `kafka-init` from `libs/retail_common/retail_common/topics.py` |
| `kafka-ui` | Kafka web UI |
| `seed` | One-off demo data loader, same image as analytics. Not started by `up`; run it with `docker compose run --rm seed` |

The LLM is **not** in Docker. With `LLM_PROVIDER=claude` (the default), analytics runs the Claude Code binary bundled with `claude-agent-sdk`. For briefings and explanations it gets no tools and must answer with JSON matching the prompt's schema; the AI analyst gets only the read-only reporting tools defined in `services/analytics/insights/analyst.py`. With `LLM_PROVIDER=ollama`, briefings and explanations call Ollama on the host at `OLLAMA_URL` (model `OLLAMA_MODEL`).

## Deployment

The system is deployed on [Railway](https://railway.com) at **https://gateway-production-bf5350aa.up.railway.app/** (online while the Railway project is running).

![The 17 services of the Railway project, all online](docs/images/railway-services.png)

*The Railway project on 4 December 2026.*

One Railway project holds one Railway service per Compose service, built from this repository with the same Dockerfiles as locally. Only `gateway` has a public domain. Every other service is reachable only on Railway's private network, as `<service>.railway.internal`.

| Service | What it is for |
|---|---|
| `gateway` | The only public entry (Nginx). Serves the web app at `/` and sends `/api/<service>/...` to that service. |
| `web` | The React staff app (HQ, branch manager and cashier screens), built and served by Nginx. |
| `admin` | Logins and JWTs, branches, users and role grants. |
| `admin-relay` | Publishes Admin's outbox events to Kafka (`branch.upserted`). |
| `catalog` | Products, SKUs, prices and suppliers. |
| `catalog-relay` | Publishes Catalog's outbox events to Kafka (`product.upserted`, `price.changed`, `supplier_terms.changed`). |
| `inventory` | Stock levels and movements, purchase orders and goods receipts. Checks and takes the stock for each sale when Order asks, and refuses a sale or an adjustment that asks for more than is on hand. |
| `inventory-worker` | Applies refunds and approved reorders to stock from Kafka, and any sale Inventory was not asked about. Publishes `stock.adjusted`. |
| `order` | POS sales and whole-order refunds. It looks up prices itself and asks Inventory for the stock before it completes a sale. |
| `order-worker` | Keeps Order's copies of branches, products and prices up to date from Kafka, and publishes `order.completed` and `order.refunded`. |
| `analytics` | Reports, forecasts, sales alerts, reorder suggestions, briefings and the AI analyst. |
| `analytics-worker` | Turns sale, refund and stock events into the reporting tables, and publishes `replenishment.approved`. |
| `analytics-scheduler` | Runs the nightly jobs (reconcile at 00:15, the pipeline at 00:30) and "Run now" requests. Exactly one instance. |
| `postgres` | One PostgreSQL server with five databases, one per service, on `postgres-volume`. Each service's user can connect only to its own database. |
| `kafka` | A single Kafka broker in KRaft mode, on `kafka-volume`. |
| `kafka-init` | One-off job that creates the topics. "Completed" is its normal state. |
| `seed` | One-off job that loads the demo data and about 6 months of sales history, then runs the nightly jobs once. |

Differences from the local run:

- **Logins.** The accounts are the ones under [Demo accounts](#demo-accounts), but the passwords are random ones generated for the deployment, not `demo1234`. They are kept out of the repository.
- **LLM.** Claude runs on an Anthropic API key, not a personal Claude token.
- **Kafka UI** is left out, because it has no login.
- **Failure drills** run only locally: they stop containers with `docker compose`.

To deploy it yourself, follow [docs/deploy-railway.md](docs/deploy-railway.md).

## Repository layout

```
infra/                 postgres init, gateway config
libs/retail_common/    shared library: auth, outbox, Kafka consumer, topics, error format
services/<name>/       one Django project per service (config/ + apps)
services/Dockerfile    one image recipe for all services
web/                   React front end
seed/                  demo data: reference data, sales history generator and loader (run by the seed container)
scripts/               gen_env.py, makemigrations.sh, smoke.py and other checks, failure drills (scripts/demo)
docs/                  design, plan, brief, diagrams (docs/diagrams), slides (docs/presentation)
```

## Developing a service

**Publish an event.** Call it in the same transaction as the change; the relay sends it to Kafka:

```python
from django.db import transaction
from retail_common.events import publish_event

with transaction.atomic():
    order = Order.objects.create(...)
    publish_event("order.completed", payload, key=str(order.order_id))
```

**Consume an event.** Register a handler in `<app>/handlers.py` and list the module in `EVENT_HANDLER_MODULES` in the service's `config/settings.py`. The handler runs once per event, inside a transaction:

```python
from retail_common.consumer import handles

@handles("order.completed")
def on_order_completed(event):
    p = event["payload"]
    ...
```

**Protect an endpoint:**

```python
from retail_common.auth import HQ_ADMIN, BRANCH_MANAGER, HasRole

class StockView(APIView):
    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER, branch_from="branch_id")]
```

**Return a business error:** `raise ApiError("PRICE_UNAVAILABLE", "No price for COKE-330", status=422)`.

**After changing models:**

```bash
scripts/makemigrations.sh inventory stock          # writes the migration into your working tree
docker compose up -d --build inventory inventory-worker
```

**Front end:** `cd web && npm install && npm run dev` gives you hot reload at http://localhost:5173 (it proxies `/api` to the gateway on 8080, so keep the stack running).

## Useful commands

```bash
docker compose logs -f inventory-worker                     # follow a service's logs
docker compose up -d --build order order-worker             # rebuild after code changes
docker compose exec postgres psql -U postgres -d order_db   # look at a database
docker compose down -v                                      # stop and DELETE all data
```

Under Git Bash, prefix commands that pass container paths with `MSYS_NO_PATHCONV=1`, e.g.
`MSYS_NO_PATHCONV=1 docker compose exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list`.

## Troubleshooting

- **"ports are not available"** on Windows: Hyper-V reserves some port ranges. Check with `netsh interface ipv4 show excludedportrange protocol=tcp` and change the host port in `docker-compose.yml`.
- **Services restart in a loop after changing `.env` passwords:** passwords only apply when the postgres volume is created. Run `docker compose down -v`.
- **A consumer isn't getting events:** check `kafka-ui` → Consumers for lag, and `<topic>.dlq` for messages that failed 3 times.
