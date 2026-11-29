"""Write the Railway settings for every service, derived from docker-compose.yml and a deploy env file.

    python3 scripts/gen_env.py --deploy .env.railway     # fresh secrets and passwords
    echo "ANTHROPIC_API_KEY=sk-ant-..." >> .env.railway  # Claude on a server needs an API key
    python3 scripts/railway_setup.py .env.railway        # writes .railway/shared.env and .railway/setup.md

Secrets go only to shared.env, pasted once into the project's Shared Variables; each service refers to
them as ${{shared.NAME}}, so setup.md holds none. Both live in .railway/, which git ignores.
docs/deploy-railway.md has the steps.
"""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / ".railway" / "setup.md"
SHARED = ROOT / ".railway" / "shared.env"
SUFFIX = ".railway.internal"
ONE_OFF = {"kafka-init", "seed"}
SKIP = {"kafka-ui": "Kafka UI has no login; leave it out of a public deployment, or deploy it without a domain."}
EXTRA = {
    "postgres": {"PGDATA": "/var/lib/postgresql/data/pgdata"},  # initdb wants an empty directory
    # Railway volumes are root-owned and the Kafka image runs as uid 1000. A smaller heap than locally:
    # Railway bills memory used, and a demo's traffic fits in 256 MB.
    "kafka": {"RAILWAY_RUN_UID": "0", "KAFKA_HEAP_OPTS": "-Xms256m -Xmx256m"},
    "gateway": {"SERVICE_HOST_SUFFIX": SUFFIX, "PORT": "80"},
    "seed": {"PGHOST": f"postgres{SUFFIX}"},
}
SECRETS = ["DJANGO_SECRET_KEY", "SERVICE_TOKEN", "JWT_PRIVATE_KEY_B64", "JWT_PUBLIC_KEY_B64", "POSTGRES_PASSWORD",
           "ADMIN_DB_PASSWORD", "CATALOG_DB_PASSWORD", "INVENTORY_DB_PASSWORD", "ORDER_DB_PASSWORD",
           "ANALYTICS_DB_PASSWORD", "BOOTSTRAP_ADMIN_PASSWORD", "DEMO_PASSWORD", "ANTHROPIC_API_KEY"]  # fmt: skip
ORDER = ["postgres", "kafka", "kafka-init", "admin", "admin-relay", "catalog", "catalog-relay", "inventory",
         "inventory-worker", "order", "order-worker", "analytics", "analytics-worker", "analytics-scheduler",
         "web", "gateway", "seed"]  # fmt: skip


def compose_config(env_file: Path) -> dict:
    command = ["docker", "compose", "--env-file", str(env_file), "--profile", "seed", "config", "--format", "json"]
    return json.loads(subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout)


def railway_hosts(value: str, names: set[str]) -> str:
    """kafka:9092, @postgres:5432, http://order:8000, http://gateway/api -> <name>.railway.internal."""
    pattern = rf"(^|//|@)({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})(?=:\d|/)"
    return re.sub(pattern, rf"\1\2{SUFFIX}", value)


def variables(name: str, svc: dict, names: set[str], env: dict[str, str]) -> dict[str, str]:
    values = {k: railway_hosts(str(v), names) for k, v in (svc.get("environment") or {}).items() if v is not None}
    build = svc.get("build") or {}
    values |= build.get("args") or {}
    if build and Path(build["context"]).resolve() == ROOT:
        values["RAILWAY_DOCKERFILE_PATH"] = build["dockerfile"]
    if "/health" in " ".join((svc.get("healthcheck") or {}).get("test") or []):
        values["PORT"] = "8000"  # Railway health-checks the PORT variable's port; gunicorn listens on 8000
    values |= EXTRA.get(name, {})
    if "LLM_PROVIDER" in values:
        values.pop("CLAUDE_CODE_OAUTH_TOKEN", None)  # personal; a deployment others use needs an API key
        if values["LLM_PROVIDER"] != "ollama":
            values = {k: v for k, v in values.items() if not k.startswith("OLLAMA_")}
        values["ANTHROPIC_API_KEY"] = ""
    return dict(sorted((k, shared_refs(k, v, env)) for k, v in values.items()))


def ref(name: str) -> str:
    return "${{shared." + name + "}}"


def shared_refs(key: str, value: str, env: dict[str, str]) -> str:
    """A secret becomes a reference to the shared variable; one inside a URL is replaced in place."""
    if key in SECRETS:
        return ref(key)
    for name in SECRETS:
        if len(env.get(name, "")) >= 8 and env[name] in value:
            value = value.replace(env[name], ref(name))
    return value


def source(svc: dict) -> list[str]:
    build = svc.get("build")
    if not build:
        return [f"Source: Docker image `{svc['image']}`"]
    context = Path(build["context"]).resolve().relative_to(ROOT)
    dockerfile = Path(build.get("dockerfile", "Dockerfile"))
    if str(context) == ".":
        return [f"Source: this GitHub repo, root directory `/`, built from `{dockerfile}` (set by a variable below)"]
    return [f"Source: this GitHub repo, root directory `/{context}` (uses its `{dockerfile.name}`)"]


def section(name: str, svc: dict, names: set[str], env: dict[str, str]) -> list[str]:
    lines = [f"## {name}", "", *source(svc)]
    if svc.get("command"):
        lines.append(f"Custom start command: `{shlex.join(svc['command'])}`")
    for volume in svc.get("volumes") or []:
        if volume.get("type") == "volume":
            lines.append(f"Volume mounted at `{volume['target']}`")
    test = " ".join((svc.get("healthcheck") or {}).get("test") or [])
    if "/health" in test:
        lines.append("Healthcheck path: `/health`")
    if name in ONE_OFF:
        lines.append(
            "Restart policy: On failure, a few retries (it may start before its dependencies are up). "
            "It exits when done; redeploy it to run it again."
        )
    if name == "gateway":
        lines.append("Networking: generate a public domain on port 80. This is the only public service.")
    lines += ["", "Variables (Raw Editor):", "", "```env"]
    lines += [f"{k}={v}" for k, v in variables(name, svc, names, env).items()]
    return [*lines, "```", ""]


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    env_file = Path(sys.argv[1]).resolve()
    env = dict(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line and line[0] != "#")
    services = compose_config(env_file)["services"]
    names = set(services)
    unknown = names - set(ORDER) - set(SKIP)
    if unknown:
        sys.exit(f"Services missing from ORDER in this script: {sorted(unknown)}")
    lines = [
        "# Railway setup (generated by scripts/railway_setup.py)",
        "",
        "Paste .railway/shared.env into the project's Shared Variables first (Project Settings > Shared Variables).",
        "",
        "Create one service per section, named exactly as the heading, so the private host names match.",
        "",
        *(f"- Left out: `{name}`. {why}" for name, why in SKIP.items()),
        "",
    ]
    if env.get("LLM_PROVIDER", "claude") == "claude" and not env.get("ANTHROPIC_API_KEY"):
        lines += ["**No ANTHROPIC_API_KEY in the env file:** briefings will fall back to the template.", ""]
    for name in ORDER:
        lines += section(name, services[name], names, env)
    text = "\n".join(lines)
    leaked = [name for name in SECRETS if len(env.get(name, "")) >= 8 and env[name] in text]
    if leaked:
        sys.exit(f"Secrets would appear in {OUT.name}: {leaked}")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(text)
    SHARED.write_text("".join(f"{name}={env[name]}\n" for name in SECRETS if env.get(name)))
    print(f"Wrote {SHARED.relative_to(ROOT)} (secrets) and {OUT.relative_to(ROOT)} ({len(ORDER)} services)")


if __name__ == "__main__":
    main()
