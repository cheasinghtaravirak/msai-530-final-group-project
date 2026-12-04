"""Demo data in one command: reference data, about 6 months of sales history, then the nightly jobs.

    docker compose run --rm seed

1. seed_reference.py creates branches, users, products, prices and suppliers through the REST APIs.
2. It waits until Analytics has received every product and supplier term from Kafka (J5 and J7 need them).
3. load_history.py bulk-loads the history and runs day_close and month_close.
4. The nightly job (day_close, forecast, anomaly_check, replenishment, briefing) runs once, so every screen has data.

Every step skips what is already there, so a rerun is safe.
"""

import os
import sys
import time
import urllib.error

import load_history
import seed_reference
from generate_history import CATALOGUE

WAIT_SECONDS = 180


def wait_for(what: str, ready) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            if ready():
                return
        except (urllib.error.URLError, OSError):
            pass  # the gateway or a service is still starting
        if time.monotonic() > deadline:
            raise SystemExit(f"Gave up after {WAIT_SECONDS} s waiting for {what}")
        time.sleep(2)


def login() -> seed_reference.Api:
    api = seed_reference.Api(os.environ.get("API_BASE_URL", "http://gateway/api"))
    email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "hq@demo.local")
    password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", seed_reference.PASSWORD)
    api.token = api("POST", "/admin/auth/login", {"email": email, "password": password})["access_token"]
    return api


def analytics_has_reference_data() -> bool:
    with load_history.connect("analytics") as db:
        products, terms = db.execute(
            "SELECT (SELECT count(*) FROM dim_product), (SELECT count(*) FROM supplier_terms)"
        ).fetchone()
    return products >= len(CATALOGUE) and terms >= len(CATALOGUE)


def main() -> None:
    sys.argv = sys.argv[:1]  # the steps parse their own arguments; take their defaults
    wait_for("the admin service to accept a login", lambda: login() is not None)
    seed_reference.main()
    wait_for("Analytics to receive the products and supplier terms", analytics_has_reference_data)
    load_history.main()
    load_history.run_job(login(), "nightly")
    demo = "demo1234" if seed_reference.PASSWORD == "demo1234" else "DEMO_PASSWORD"
    hq = (
        "BOOTSTRAP_ADMIN_PASSWORD"
        if os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "demo1234") != "demo1234"
        else "demo1234"
    )
    print(f"Done. Open the web app and log in as hq@demo.local (password {hq}) or manager.br01@demo.local ({demo}).")


if __name__ == "__main__":
    main()
