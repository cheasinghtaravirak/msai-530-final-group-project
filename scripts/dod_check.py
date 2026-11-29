"""Walk definition-of-done items 1-7 (implementation plan §1) through the gateway, after a seed.

    python3 scripts/dod_check.py                       # gateway on http://localhost:8080
    GATEWAY_PORT=8090 python3 scripts/dod_check.py

Items 2 and 3 are scripts/smoke.py, which this runs first. Item 1 checks the role grants and branch
scope the web app builds its menus from, not the menus themselves. Items 6 and 7 fail on a template
FALLBACK, and print the model, so a run with LLM_PROVIDER=fake says so.

It changes data: item 6 approves the largest pending reorder at BR-01 and receives its purchase
order in full, and the smoke test makes and refunds a sale. Run it on a freshly seeded stack.
"""

import argparse
import os
import subprocess
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke import password_for, wait_for  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "seed"))
from seed_reference import Api  # noqa: E402

BRANCH, OTHER_BRANCH = "BR-01", "BR-02"


def step(message: str) -> None:
    print(f"ok   {message}", flush=True)


def refused(api, path: str) -> bool:
    try:
        api("GET", path)
    except SystemExit as exc:
        return "-> 403" in str(exc)
    return False


def sign_in(base_url: str, email: str):
    api = Api(base_url)
    session = api("POST", "/admin/auth/login", {"email": email, "password": password_for(email)})
    api.token = session["access_token"]
    return api, session["user"]["roles"]


def roles_and_scope(base_url: str):
    (hq, hq_roles), (manager, manager_roles), (cashier, cashier_roles) = (
        sign_in(base_url, email) for email in ("hq@demo.local", "manager.br01@demo.local", "cashier.br01@demo.local")
    )
    assert hq_roles == [{"role": "HQ_ADMIN", "branch_id": None}], hq_roles
    assert manager_roles == [{"role": "BRANCH_MANAGER", "branch_id": BRANCH}], manager_roles
    assert cashier_roles == [{"role": "CASHIER", "branch_id": BRANCH}], cashier_roles
    report = "/analytics/reports/sales?grain=day&branch_id="
    assert refused(cashier, report + BRANCH), "a cashier reads no reports"
    assert refused(manager, report + OTHER_BRANCH), "a manager reads only their own branch"
    assert refused(manager, "/analytics/reports/branches/compare"), "branch comparison is for HQ"
    step("1 HQ, manager and cashier log in with their own roles and branch scope")
    return hq, manager


def reports(hq, manager) -> None:
    """The seed loads about 6 months ending yesterday, so check the last full month and the 5 before it."""
    first_of_this_month = date.today().replace(day=1)
    last_month_end = first_of_this_month - timedelta(days=1)
    last_month = last_month_end.strftime("%Y-%m")
    six_ago = (first_of_this_month - timedelta(days=150)).strftime("%Y-%m")
    days = manager(
        "GET",
        f"/analytics/reports/sales?branch_id={BRANCH}&grain=day&from={last_month}-01&to={last_month_end}",
    )
    months = hq("GET", f"/analytics/reports/sales?scope=company&grain=month&from={six_ago}&to={last_month}")
    compare = hq("GET", f"/analytics/reports/branches/compare?month={last_month}")
    assert days["count"] == last_month_end.day, days
    assert len(months["results"]) >= 5 and compare["count"] == 5, (months, compare)
    step(
        f"4 reports: {days['count']} days of {last_month} at {BRANCH}, {len(months['results'])} company months,"
        f" 5 branches compared ({', '.join(r['branch_id'] + ' $' + r['revenue'] for r in compare['results'])})"
    )


def forecast_and_reorder(manager) -> None:
    pending = manager("GET", f"/analytics/recommendations?branch_id={BRANCH}&status=PENDING")["results"]
    assert pending, "the seed's nightly run suggests reorders"
    rec = max(pending, key=lambda r: r["suggested_qty"])
    sku = rec["sku"]
    run = manager("GET", f"/analytics/forecasts?branch_id={BRANCH}&sku={sku}")["run"]
    assert run["wape"] is not None and run["baseline_wape"] is not None, run
    step(f"5 forecast for {sku}: {run['method']}, WAPE {run['wape']} vs baseline {run['baseline_wape']}")

    why = manager("POST", f"/analytics/recommendations/{rec['recommendation_id']}/explain")
    assert why["status"] == "OK" and why["text"].strip(), why  # FALLBACK means the LLM did not answer
    step(f'6 "Why?" for {sku} ({why["status"]}, {why["model"]}): {why["text"][:90]}...')

    def on_hand() -> int:
        rows = manager("GET", f"/inventory/stock?branch_id={BRANCH}&sku={sku}")["results"]
        return rows[0]["on_hand"] if rows else 0

    before = on_hand()
    manager("POST", f"/analytics/recommendations/{rec['recommendation_id']}/decision", {"outcome": "APPROVED"})

    def po():
        rows = manager("GET", f"/inventory/purchase-orders?branch_id={BRANCH}&status=OPEN")["results"]
        return next((p for p in rows if p["recommendation_id"] == rec["recommendation_id"]), None)

    wait_for("6 approving it creates a purchase order", po, lambda p: p is not None)
    order = po()
    qty = order["lines"][0]["qty_ordered"]
    receipt = {"receipt_id": str(uuid.uuid4()), "po_id": order["po_id"], "branch_id": BRANCH,
               "lines": [{"sku": sku, "qty": qty}]}  # fmt: skip
    manager("POST", "/inventory/receipts", receipt)
    wait_for(f"6 receiving {qty} raises stock {before} -> {before + qty}", on_hand, lambda n: n == before + qty)


def briefings(hq, manager) -> None:
    branch = manager("GET", f"/analytics/briefings?branch_id={BRANCH}")
    company = hq("GET", "/analytics/briefings?branch_id=ALL")
    for b in (branch, company):
        assert b["status"] == "OK" and b["output"]["headline"], b
    step(f"7 briefings for {BRANCH} ({branch['status']}, {branch['model']}) and the company ({company['status']})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    port = os.environ.get("GATEWAY_PORT", "8080")
    parser.add_argument("--base-url", default=os.environ.get("API_BASE_URL", f"http://localhost:{port}/api"))
    args = parser.parse_args()
    hq, manager = roles_and_scope(args.base_url)
    smoke = [sys.executable, str(Path(__file__).with_name("smoke.py")), "--base-url", args.base_url]
    assert subprocess.run(smoke).returncode == 0, "smoke test"
    step("2-3 sale, no duplicate on retry, stock and today so far, refund (smoke.py)")
    reports(hq, manager)
    forecast_and_reorder(manager)
    briefings(hq, manager)
    print("PASS definition of done 1-7")


if __name__ == "__main__":
    main()
