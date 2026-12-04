# Deploying to Railway

The whole system runs on Railway as one project with one Railway service per Compose service (16 services and the seed job). Only the gateway gets a public domain; everything else talks over Railway's private network as `<service>.railway.internal`. Locally nothing changes: `docker compose up` works as before.

Deployed this way on Nov 29 (Trial plan): every service online, the seed loaded the same data as locally, and the public URL served the web app and all five APIs.

## What is different from Compose

| Topic | Compose | Railway |
|---|---|---|
| Host names | `postgres`, `kafka`, `order:8000` | `postgres.railway.internal`, `kafka.railway.internal`, `order.railway.internal:8000` |
| Files from the repo | built into images, nothing is mounted: `infra/gateway`, `infra/postgres`, and `/seed` in the service image | the same images; the gateway gets `SERVICE_HOST_SUFFIX=.railway.internal` |
| Secrets | `.env` from `scripts/gen_env.py` | `.env.railway` from `scripts/gen_env.py --deploy`: fresh keys, random passwords for the databases, HQ and the demo users, `DEBUG=0` |
| LLM | your `CLAUDE_CODE_OAUTH_TOKEN` | `ANTHROPIC_API_KEY`. The claude.ai token is personal; Anthropic does not allow a product others use to run on it |
| Kafka UI | `localhost:8081` | left out: it has no login |
| Kafka heap | 512 MB | 256 MB: Railway bills memory used |
| Failure drills | `scripts/demo/drill.py` | not available: they stop containers with `docker compose` |

## Steps

1. **Create the deploy env file** (git ignores it):

   ```bash
   docker compose build admin
   docker run --rm -v "$PWD:/src" -w /src retail/admin python scripts/gen_env.py --deploy .env.railway
   echo "ANTHROPIC_API_KEY=sk-ant-..." >> .env.railway   # optional here; it can also be added in Railway later
   ```

   `gen_env.py` needs the `cryptography` package; the service image has it. With it installed locally, run `python3 scripts/gen_env.py --deploy .env.railway` instead. `docker compose build` needs the local `.env` to exist; without one, build the image with `docker build -f services/Dockerfile --build-arg SERVICE=admin -t retail/admin .`

2. **Generate the settings** for every service:

   ```bash
   python3 scripts/railway_setup.py .env.railway    # writes .railway/shared.env and .railway/setup.md
   ```

   `shared.env` holds every secret; git ignores `.railway/`. `setup.md` holds none: each section names a service and gives its source, start command, volume, healthcheck, restart policy and a block of variables for Railway's Raw Editor, where secrets are references such as `${{shared.SERVICE_TOKEN}}`. The script reads `docker compose config`, so it needs Docker. Rerun it after changing `docker-compose.yml`.

3. **Create the Railway project**, then paste `.railway/shared.env` into **Project Settings → Shared Variables → production → `{ }`** (the raw editor) and deploy that change. Add `ANTHROPIC_API_KEY` there too. Not into a service's variables, and not the "Suggested Variables" Railway offers: those are placeholders from `.env.example`.

4. **Create the services in the order of `setup.md`**, each from the repository (Add → GitHub Repository) or the image. **Rename each one to its heading before its first deploy**: the private host name (`<name>.railway.internal`) is taken from the name at the first deploy.
   - Source "this GitHub repo" with root directory `/` builds `services/Dockerfile`, chosen by `RAILWAY_DOCKERFILE_PATH`; the `SERVICE` variable picks the service (it is the Dockerfile's `ARG SERVICE`).
   - `postgres`, `gateway` and `web` build from their own folders: set the root directory as `setup.md` says.
   - `kafka` uses the Docker image `apache/kafka:4.1.0`.
   - Add the volumes for `postgres` and `kafka`. `postgres` keeps its data in a `pgdata` subfolder (`PGDATA`), and `kafka` runs as root (`RAILWAY_RUN_UID=0`) because Railway volumes are root-owned.
   - The five Django web services (`admin`, `catalog`, `inventory`, `order`, `analytics`) get `PORT=8000`: Railway health-checks the port in `PORT`, and without it the deploy waits on its health check forever. The gateway gets `PORT=80`.
   - `kafka-init` and `seed` are one-off jobs. They retry on failure and exit when done. Deploy `kafka-init` before the workers so the topics exist.
   - Changes are staged: press Deploy (top left) to apply them, and check that the bar is gone afterwards. Deploying a few services at a time makes a failure easy to find.
   - After their first run, turn off auto-deploy for `kafka-init` and `seed` (Settings → Source → "Auto deploys when pushed to GitHub" → Disable). Otherwise every push to `main` reruns them, and the seed's nightly jobs make about 100 Claude calls each time. Press Redeploy to run one by hand.

5. **Generate a domain for `gateway`** (Settings → Networking). Railway detects port 80.

6. **Seed** once everything is running: deploy the `seed` service. It waits for a login through the gateway and for Analytics to receive the products and supplier terms from Kafka, loads about 6 months of history, then runs the nightly jobs, including about 100 Claude explanations (allow 15 minutes; about 8 minutes without an API key, when every explanation falls back to the template). Once the key is added, HQ → Scheduled jobs → Run now `briefing` replaces the template text: each run writes up to 20 explanations per branch that are missing or still the template, largest suggestions first. A suggestion with no explanation yet gets one on its first "Why?" click.

   Without signing in, queue the same run from the `analytics` service's Console tab (wait for the shell prompt before typing; keys typed on the canvas are Railway shortcuts):

   ```bash
   python manage.py shell -c "from jobs.models import JobRun as J; J.objects.create(job='briefing', trigger='MANUAL', requested_by='railway-console')"
   ```

7. **Check it** from your machine, with the passwords from `.railway/shared.env`:

   ```bash
   set -a; . .railway/shared.env; set +a      # the passwords, without typing them
   python3 scripts/smoke.py --base-url https://<your-domain>/api
   python3 scripts/dod_check.py --base-url https://<your-domain>/api    # changes data; run it once, after the seed
   ```

## Before sharing the URL

- Log in as `hq@demo.local` with `BOOTSTRAP_ADMIN_PASSWORD`. Managers and cashiers (`manager.br01@demo.local`, `cashier.br01@demo.local`, ...) share `DEMO_PASSWORD`. Anyone with the URL and a password can sell, refund and approve orders.
- Railway bills by usage. About 16 containers using around 3 GB of RAM in total, so check the estimate in the Railway dashboard after the first day.
- The analytics scheduler must run as exactly one instance: never add replicas to `analytics-scheduler`.
- Railway marks everything written to stderr as an error, so gunicorn's startup lines and Postgres's checkpoint and shutdown lines show up under "Error logs". Search the logs for `Traceback` to find real failures.

## Refreshing the data

The history ends the day before the first seed, and a rerun of `seed` keeps that window (`seed/load_history.py`). To make it end yesterday again, as before a demo, wipe the data and seed again. This deletes every sale made on the deployment:

1. Wipe the `postgres` and `kafka` volumes (each volume → Settings → Wipe volume), then redeploy both.
2. Redeploy `kafka-init`, then every other service, so they reconnect to the empty databases and topics.
3. Redeploy `seed` and allow about 15 minutes.

These steps mirror `docker compose down -v` locally and have not been run on Railway yet.
