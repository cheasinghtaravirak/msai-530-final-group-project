# Multi-Branch Shop Order Management System

Advanced Programming group project: a microservices redesign of a multi-branch retail system, with reporting, forecasting and an LLM assistant.

- **Design:** [docs/reduced-scope/option-a-staff-app.md](docs/reduced-scope/option-a-staff-app.md)
- **Plan and task list:** [docs/implementation-plan.md](docs/implementation-plan.md)
- **Brief:** [docs/instruction.md](docs/instruction.md)

## Run it

You need Docker Desktop (give it at least 8 GB of memory) and Python 3 for one setup script.

```bash
pip install cryptography
python scripts/gen_env.py          # once: creates .env with secrets and JWT keys
docker compose up -d --build       # first build takes a few minutes
docker compose run --rm seed       # demo data: about 5 minutes, safe to run again
```

`seed` creates the branches, users, products, prices and suppliers through the APIs, loads about 6 months of sales history, then runs the nightly jobs once (day close, forecast, reorder suggestions, briefings), so every screen has data.

| URL | What |
|---|---|
| http://localhost:8080 | Web app and APIs (`/api/<service>/...`) |
| http://localhost:8081 | Kafka UI: topics, messages, consumer lag, DLQs |

Port 8080 taken? Set `GATEWAY_PORT=8090` in `.env` and use http://localhost:8090. Port 8081 taken (an Expo or Metro dev server uses it)? Set `KAFKA_UI_PORT=8082` and use http://localhost:8082 for Kafka UI.

**LLM.** Briefings and "Why?" explanations use Claude through the Claude Agent SDK, billed to your Claude plan (Pro, Max, Ultra, Team or Enterprise). Run `claude setup-token`, put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`, and run `docker compose up -d` again. The model is `CLAUDE_MODEL` (default `claude-opus-5-5`). The token is personal: use it only on your own machine. Without one, set `LLM_PROVIDER=fake`: the text then comes from the code template, checked the same way. `LLM_PROVIDER=ollama` still works with Ollama on the host.

Check that everything is up:

```bash
docker compose ps                                   # kafka-init "Exited (0)" is expected
curl http://localhost:8080/api/analytics/health
python scripts/smoke.py                              # sell, watch stock and sales update, refund (~30 s)
```

**Deploying.** To run it on Railway instead of your laptop, see [docs/deploy-railway.md](docs/deploy-railway.md).

## Demo accounts

Every password is `demo1234`.

| Email | Role | Sees |
|---|---|---|
| `hq@demo.local` | HQ admin | Company dashboard (briefing, branch comparison, best sellers), branches, products, scheduled jobs |
| `manager.br01@demo.local` … `manager.br05@demo.local` | Branch manager | Branch dashboard, stock, sales history, reorder suggestions, forecast, purchase orders, POS |
| `cashier.br01@demo.local` … `cashier.br05@demo.local` | Cashier | POS and today's sales |

Branches: BR-01 Riverside, BR-02 Toul Kork, BR-03 Old Market, BR-04 Battambang Centre, BR-05 Ochheuteal.

## Demo walkthrough

1. **HQ** (`hq@demo.local`): the company dashboard shows the morning briefing, revenue by branch and best sellers. Pick another month at the top right.
2. **Sell** (`cashier.br04@demo.local`): POS → search an item → pay. In Kafka UI, `order.completed` and then `stock.adjusted` appear.
3. **Manager** (`manager.br04@demo.local`): "Today so far" on the branch dashboard includes the sale, and Stock shows the lower count.
4. **Forecast**: the chart shows 8 weeks of sales, the 14-day forecast with its range, and the WAPE next to the "same day last week" baseline.
5. **Reorder**: Reorder suggestions → "Why?" explains a suggestion → Approve. Within a few seconds the purchase order appears under Purchase orders. Receive it, and Stock goes up by that amount.

The nightly jobs run at 00:30 Phnom Penh time. To refresh them now, log in as HQ → Scheduled jobs → Run now (`nightly` runs all of them in order).

## Failure demos

Each one is also scripted and timed. With the stack up, from the repo root (set `GATEWAY_PORT` if the gateway isn't on 8080):

```bash
python3 scripts/demo/drill.py inventory   # about 10 s
python3 scripts/demo/drill.py analytics   # about 10 s
python3 scripts/demo/drill.py llm         # about 45 s; afterwards run `briefing` again for Claude's text
python3 scripts/demo/drill.py dlq         # about 5 s
python3 scripts/demo/drill.py db          # about 1 s
```

The sales drills make real sales at BR-01 (`--branch` to change it). Each drill puts the stack back the way it found it and prints `PASS` or the step that failed.

**Inventory down, stock catches up.**

```bash
docker compose stop inventory-worker
```

Sell something at the POS: the sale succeeds, because Order doesn't wait for Inventory. In Kafka UI → Consumers, the `inventory` group shows lag on `order.completed`. Then:

```bash
docker compose start inventory-worker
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

The LLM is **not** in Docker. With `LLM_PROVIDER=claude` (the default), analytics runs the Claude Code binary bundled with `claude-agent-sdk`, with no tools, and asks for JSON matching the prompt's schema. With `LLM_PROVIDER=ollama`, it calls Ollama on the host at `OLLAMA_URL` (model `OLLAMA_MODEL`).

## Repository layout

```
infra/                 postgres init, gateway config
libs/retail_common/    shared library: auth, outbox, Kafka consumer, topics, error format
services/<name>/       one Django project per service (config/ + apps)
services/Dockerfile    one image recipe for all services
web/                   React front end
scripts/               gen_env.py, makemigrations.sh, smoke tests, demo helpers
docs/                  design, plan, brief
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
