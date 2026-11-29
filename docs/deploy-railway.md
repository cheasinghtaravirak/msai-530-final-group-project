# Deploying to Railway

The whole system runs on Railway as one project with one Railway service per Compose service (16 services and the seed job). Only the gateway gets a public domain; everything else talks over Railway's private network as `<service>.railway.internal`. Locally nothing changes: `docker compose up` works as before.

This setup has not been deployed yet. It is derived from `docker-compose.yml` by a script and checked locally (the gateway renders with Railway's host names and an IPv6 DNS server). Expect to fix a detail or two on the first deploy.

## What is different from Compose

| Topic | Compose | Railway |
|---|---|---|
| Host names | `postgres`, `kafka`, `order:8000` | `postgres.railway.internal`, `kafka.railway.internal`, `order.railway.internal:8000` |
| Files from the repo | mounted (gateway config, `init.sh`, seed) | built into images: `infra/gateway`, `infra/postgres`, and `/seed` in the service image |
| Secrets | `.env` from `scripts/gen_env.py` | `.env.railway` from `scripts/gen_env.py --deploy`: fresh keys, random passwords for the databases, HQ and the demo users, `DEBUG=0` |
| LLM | your `CLAUDE_CODE_OAUTH_TOKEN` | `ANTHROPIC_API_KEY`. The claude.ai token is personal; Anthropic does not allow a product others use to run on it |
| Kafka UI | `localhost:8081` | left out: it has no login |
| Failure drills | `scripts/demo/drill.py` | not available: they stop containers with `docker compose` |

## Steps

1. **Create the deploy env file** (git ignores it):

   ```bash
   docker compose build admin
   docker run --rm -v "$PWD:/src" -w /src retail/admin python scripts/gen_env.py --deploy .env.railway
   echo "ANTHROPIC_API_KEY=sk-ant-..." >> .env.railway   # without it, briefings fall back to the template
   ```

   `gen_env.py` needs the `cryptography` package; the service image has it. With it installed locally, run `python3 scripts/gen_env.py --deploy .env.railway` instead.

2. **Generate the settings** for every service:

   ```bash
   python3 scripts/railway_setup.py .env.railway    # writes .railway/setup.md (git ignores it; it holds secrets)
   ```

   Each section names a service and gives its source, start command, volume, healthcheck, restart policy and a block of variables to paste into Railway's Raw Editor. Rerun it after changing `docker-compose.yml`.

3. **Create the Railway project** and connect this GitHub repository. Then create the services **in the order of `setup.md`, named exactly as its headings**: the private host names come from the service names.
   - Source "this GitHub repo" with root directory `/` builds `services/Dockerfile`, chosen by `RAILWAY_DOCKERFILE_PATH`; the `SERVICE` variable picks the service (it is the Dockerfile's `ARG SERVICE`).
   - `postgres`, `gateway` and `web` build from their own folders: set the root directory as `setup.md` says.
   - `kafka` uses the Docker image `apache/kafka:4.1.0`.
   - Add the volumes for `postgres` and `kafka`. `postgres` keeps its data in a `pgdata` subfolder (`PGDATA`), and `kafka` runs as root (`RAILWAY_RUN_UID=0`) because Railway volumes are root-owned.
   - `kafka-init` and `seed` are one-off jobs. They retry on failure and exit when done.

4. **Generate a domain for `gateway`** (Settings → Networking). Railway detects port 80.

5. **Seed** once everything is running: deploy the `seed` service. It waits for the gateway and Kafka, loads about 6 months of history, then runs the nightly jobs, including about 100 Claude explanations (allow 15 minutes).

6. **Check it** from your machine, with the passwords from `.env.railway`:

   ```bash
   export BOOTSTRAP_ADMIN_PASSWORD=... DEMO_PASSWORD=...
   python3 scripts/smoke.py --base-url https://<your-domain>/api
   python3 scripts/dod_check.py --base-url https://<your-domain>/api    # changes data; run it once, after the seed
   ```

## Before sharing the URL

- Log in as `hq@demo.local` with `BOOTSTRAP_ADMIN_PASSWORD`. Managers and cashiers (`manager.br01@demo.local`, `cashier.br01@demo.local`, ...) share `DEMO_PASSWORD`. Anyone with the URL and a password can sell, refund and approve orders.
- Railway bills by usage. About 16 containers using around 3 GB of RAM in total, so check the estimate in the Railway dashboard after the first day.
- The analytics scheduler must run as exactly one instance: never add replicas to `analytics-scheduler`.
