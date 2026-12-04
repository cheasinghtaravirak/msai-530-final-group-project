"""Failure drills for the demo (implementation plan §11), each timed. Run from the repo root with the stack up:

    python3 scripts/demo/drill.py inventory   # Inventory down: sales go on unchecked, stock catches up
    python3 scripts/demo/drill.py analytics   # Analytics consumer down: "today so far" catches up
    python3 scripts/demo/drill.py llm         # no Claude token: the briefing falls back to the template
    python3 scripts/demo/drill.py dlq         # a malformed event goes to order.completed.dlq, consumers go on
    python3 scripts/demo/drill.py db          # order_svc may not connect to inventory_db

Set GATEWAY_PORT (or --base-url) when the gateway isn't on 8080. The sales drills make real sales at
--branch, which stay in the data. Each drill puts the stack back the way it found it.
"""

import argparse
import os
import subprocess
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smoke import login  # noqa: E402

KAFKA_BIN = "/opt/kafka/bin"
ANALYTICS = ["analytics", "analytics-worker", "analytics-scheduler"]


def compose(*args: str, env: dict | None = None, check: bool = True, stdin: str | None = None):
    return subprocess.run(
        ["docker", "compose", *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=check,
        env=env and os.environ | env,
    )


def step(message: str) -> None:
    print(f"ok   {message}")


def wait_for(what: str, read, done, timeout: float = 90) -> None:
    started = time.monotonic()
    while not done(value := read()):
        if time.monotonic() - started > timeout:
            raise SystemExit(f"FAIL {what}: still {value!r} after {timeout:.0f} s")
        time.sleep(1)
    step(f"{what} ({time.monotonic() - started:.1f} s)")


def end_offsets(topic: str) -> dict[int, int]:
    out = compose(
        "exec", "-T", "kafka", f"{KAFKA_BIN}/kafka-get-offsets.sh",
        "--bootstrap-server", "localhost:9092", "--topic", topic,
    ).stdout  # fmt: skip
    return {int(p): int(end) for p, end in (line.split(":")[1:] for line in out.split())}


def lag(group: str, topic: str) -> int:
    """Unread messages for a consumer group on a topic. Works while the group is stopped: kafka-consumer-groups
    then lists only partitions with a committed offset, so the ends come from kafka-get-offsets."""
    out = compose(
        "exec", "-T", "kafka", f"{KAFKA_BIN}/kafka-consumer-groups.sh",
        "--bootstrap-server", "localhost:9092", "--describe", "--group", group,
        check=False,
    ).stdout.splitlines()  # fmt: skip
    header = next((line.split() for line in out if line.startswith("GROUP")), [])
    col = {name: i for i, name in enumerate(header)}
    committed = {
        int(row[col["PARTITION"]]): int(row[col["CURRENT-OFFSET"]])
        for row in (line.split() for line in out if line.split()[:2] == [group, topic])
        if row[col["CURRENT-OFFSET"]] != "-"
    }
    return sum(end - committed.get(p, 0) for p, end in end_offsets(topic).items())


def dlq_count(topic: str) -> int:
    return sum(end_offsets(f"{topic}.dlq").values())


class Branch:
    """A cashier and a manager at one branch, and the reads the drills watch."""

    def __init__(self, base_url: str, branch: str):
        number = branch.removeprefix("BR-")
        self.branch = branch
        self.cashier = login(base_url, f"cashier.br{number}@demo.local")
        self.manager = login(base_url, f"manager.br{number}@demo.local")
        items = self.cashier("GET", f"/order/pos/items?branch_id={branch}&q=water")["results"]
        self.item = next(i for i in items if i["unit_price"] is not None)

    def sell(self) -> Decimal:
        sale = {
            "order_id": str(uuid.uuid4()),
            "branch_id": self.branch,
            "lines": [{"sku": self.item["sku"], "qty": 1}],
            "payments": [{"method": "CASH", "amount": self.item["unit_price"]}],
        }
        order = self.cashier("POST", "/order/orders", sale)
        step(f"sold 1 x {self.item['sku']} for {order['total_amount']} (order {order['order_id'][:8]})")
        return Decimal(order["total_amount"])

    def on_hand(self) -> int:
        rows = self.manager("GET", f"/inventory/stock?branch_id={self.branch}&sku={self.item['sku']}")["results"]
        return rows[0]["on_hand"] if rows else 0

    def today(self) -> tuple[Decimal, int]:
        row = self.manager("GET", f"/analytics/reports/sales?branch_id={self.branch}&grain=day")["results"][0]
        return Decimal(row["revenue"]), row["orders"]


def inventory(args) -> None:
    shop = Branch(args.base_url, args.branch)
    before = shop.on_hand()
    compose("stop", "inventory", "inventory-worker")
    step("stopped inventory and inventory-worker (Inventory's API and Kafka consumer)")
    try:
        shop.sell()
        shop.sell()
        step("both sales went through: Order could not ask Inventory, so it sold without the stock check")
        wait_for("inventory group shows lag 2 on order.completed", lambda: lag("inventory", "order.completed"),
                 lambda n: n >= 2)  # fmt: skip
    finally:
        compose("start", "inventory", "inventory-worker")
        step("started inventory and inventory-worker")

    def on_hand_once_up() -> int | None:
        try:
            return shop.on_hand()
        except SystemExit:  # 502 until the gateway resolves the restarted container
            return None

    wait_for(f"stock caught up: {before} -> {before - 2}", on_hand_once_up, lambda n: n == before - 2)
    wait_for("inventory lag back to 0", lambda: lag("inventory", "order.completed"), lambda n: n == 0)


def analytics(args) -> None:
    shop = Branch(args.base_url, args.branch)
    revenue, orders = shop.today()
    compose("stop", "analytics-worker")
    step("stopped analytics-worker (Analytics' Kafka consumer)")
    try:
        price = shop.sell()
        wait_for("analytics group shows lag on order.completed", lambda: lag("analytics", "order.completed"),
                 lambda n: n >= 1)  # fmt: skip
        assert shop.today() == (revenue, orders), "today so far must not move while the consumer is down"
        step(f"today so far still {revenue} from {orders} orders")
    finally:
        compose("start", "analytics-worker")
        step("started analytics-worker")
    wait_for(f"today so far caught up to {revenue + price}", shop.today, lambda t: t == (revenue + price, orders + 1))
    wait_for("analytics lag back to 0", lambda: lag("analytics", "order.completed"), lambda n: n == 0)


def run_job(hq, job: str) -> dict:
    run = hq("POST", f"/analytics/jobs/{job}/run", {})
    while (run := hq("GET", f"/analytics/jobs/runs/{run['run_id']}"))["status"] in ("QUEUED", "RUNNING"):
        time.sleep(2)
    return run


def llm(args) -> None:
    hq = login(args.base_url, "hq@demo.local")
    provider = compose("exec", "-T", "analytics", "printenv", "LLM_PROVIDER").stdout.strip()
    if provider == "fake":
        raise SystemExit("LLM_PROVIDER is fake, so there is no LLM to take away. Set it to claude in .env first.")
    compose("up", "-d", "--no-deps", *ANALYTICS, env={"CLAUDE_CODE_OAUTH_TOKEN": ""})
    step("restarted analytics without CLAUDE_CODE_OAUTH_TOKEN")
    try:
        started = time.monotonic()
        run = run_job(hq, "briefing")
        step(f"briefing job {run['status']} in {time.monotonic() - started:.0f} s: {run['message']}")
        briefing = hq("GET", f"/analytics/briefings?branch_id={args.branch}")
        assert (briefing["status"], briefing["model"]) == ("FALLBACK", "TEMPLATE"), briefing
        step(f'{args.branch} briefing is the template: the card says "Automatic summary"')
    finally:
        compose("up", "-d", "--no-deps", *ANALYTICS)
        step("restarted analytics with the token from .env")
    print("     Run the briefing job again (HQ > Scheduled jobs) to get Claude's text back; it takes minutes.")


def dlq(args) -> None:
    topic, groups = "order.completed", ("analytics", "inventory")
    before = dlq_count(topic)
    compose(
        "exec", "-T", "kafka", f"{KAFKA_BIN}/kafka-console-producer.sh",
        "--bootstrap-server", "localhost:9092", "--topic", topic,
        "--property", "parse.key=true", "--property", "key.separator=|",
        stdin=f"drill-{uuid.uuid4().hex[:8]}|this is not a JSON event\n",
    )  # fmt: skip
    step(f"published a message to {topic} that is not a valid event")
    wait_for(f"both consumers sent it to {topic}.dlq", lambda: dlq_count(topic) - before, lambda n: n >= len(groups))
    for group in groups:
        wait_for(f"{group} lag on {topic} is 0: it moved past the bad message", lambda g=group: lag(g, topic),
                 lambda n: n == 0)  # fmt: skip
    print(f"     In Kafka UI: Topics > {topic}.dlq > Messages; the headers carry the error and the consumer group.")


def db(args) -> None:
    def psql(user: str, database: str) -> subprocess.CompletedProcess:
        return compose("exec", "-T", "postgres", "psql", "-U", user, "-d", database, "-tAc", "select current_user",
                       check=False)  # fmt: skip

    own = psql("order_svc", "order_db")
    assert own.returncode == 0, own.stderr
    step("order_svc connects to its own order_db")
    other = psql("order_svc", "inventory_db")
    assert other.returncode != 0 and "permission denied" in other.stderr, other
    step(f"order_svc is refused by inventory_db: {other.stderr.strip().splitlines()[0].split('FATAL:')[-1].strip()}")


DRILLS = {"inventory": inventory, "analytics": analytics, "llm": llm, "dlq": dlq, "db": db}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("drill", choices=DRILLS)
    port = os.environ.get("GATEWAY_PORT", "8080")
    parser.add_argument("--base-url", default=os.environ.get("API_BASE_URL", f"http://localhost:{port}/api"))
    parser.add_argument("--branch", default="BR-01")
    args = parser.parse_args()
    started = time.monotonic()
    DRILLS[args.drill](args)
    print(f"PASS {args.drill} in {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    main()
