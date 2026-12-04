"""Check that every must-have test from implementation plan §13 exists, and optionally run them.

    python3 scripts/required_tests.py          # every listed test function exists
    python3 scripts/required_tests.py --run    # and passes, inside each service's container (stack must be up)

Renaming or deleting one of these tests makes this fail, so update the table with it.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# §13 requirement -> (service whose container runs it, test file, test function)
REQUIRED = {
    "retail_common: outbox row written in the same transaction": (
        "admin", "tests/test_messaging.py", "test_outbox_row_shares_the_fate_of_the_business_transaction"),
    "retail_common: consumer skips a duplicate event_id": (
        "admin", "tests/test_messaging.py", "test_consumer_applies_an_event_id_once"),
    "retail_common: failing handler goes to the DLQ after 3 attempts": (
        "admin", "tests/test_messaging.py", "test_failing_handler_goes_to_the_dlq_after_three_attempts"),
    "Catalog: a branch price beats ALL": (
        "catalog", "tests/test_prices.py", "test_branch_price_beats_a_newer_all_price"),
    "Catalog: latest valid_from <= date wins": (
        "catalog", "tests/test_prices.py", "test_latest_valid_from_on_or_before_the_date_wins"),
    "Order: same order_id twice gives one order": (
        "order", "tests/test_orders.py", "test_same_order_id_twice_gives_one_order_and_one_event"),
    "Order: server ignores client prices": (
        "order", "tests/test_orders.py", "test_server_ignores_client_prices"),
    "Order: payment different from the total gives 400": (
        "order", "tests/test_orders.py", "test_payment_that_differs_from_the_total_is_refused"),
    "Order: missing price, S6 times out, PRICE_UNAVAILABLE": (
        "order", "tests/test_orders.py", "test_uncached_sku_is_refused_when_catalog_times_out"),
    "Inventory: SALE movement per line": (
        "inventory", "tests/test_stock.py", "test_a_sale_writes_one_sale_movement_per_line_and_can_go_negative"),
    "Inventory: UNIQUE blocks a double deduction": (
        "inventory", "tests/test_stock.py", "test_the_same_sale_redelivered_under_a_new_event_id_deducts_once"),
    "Inventory: the order.completed path never refuses a sale": (
        "inventory", "tests/test_stock.py", "test_a_sale_writes_one_sale_movement_per_line_and_can_go_negative"),
    "Inventory: S9 refuses a sale above the stock on hand and writes nothing": (
        "inventory", "tests/test_stock.py", "test_a_sale_above_the_stock_on_hand_is_refused_and_writes_nothing"),
    "Inventory: S9 and order.completed deduct a sale once": (
        "inventory", "tests/test_stock.py", "test_a_sale_within_stock_is_deducted_once_whatever_repeats_it"),
    "Inventory: an adjustment cannot take stock below zero": (
        "inventory", "tests/test_stock.py", "test_an_adjustment_cannot_take_stock_below_zero"),
    "Order: a refused sale leaves no order and no event": (
        "order", "tests/test_orders.py", "test_a_sale_inventory_refuses_leaves_no_order_and_no_event"),
    "Order: a sale goes through when Inventory cannot be reached": (
        "order", "tests/test_orders.py", "test_a_sale_goes_through_when_inventory_cannot_be_reached"),
    "Catalog: a selling price must be above 0.00": (
        "catalog", "tests/test_prices.py", "test_a_selling_price_must_be_above_zero"),
    "Analytics: an edited reorder fits the supplier's pack and minimum": (
        "analytics", "tests/test_replenishment.py", "test_an_edited_quantity_must_fit_the_suppliers_pack_and_minimum"),
    "Analytics: a closed branch cannot order": (
        "analytics", "tests/test_replenishment.py", "test_a_closed_branch_cannot_order_but_can_reject"),
    "Admin: an HQ admin cannot disable themselves": (
        "admin", "tests/test_branches.py", "test_an_admin_cannot_disable_their_own_account"),
    "Admin: an HQ admin cannot revoke their own admin role": (
        "admin", "tests/test_branches.py", "test_an_admin_cannot_revoke_their_own_admin_role"),
    "Inventory: E8 twice gives one PO": (
        "inventory", "tests/test_purchasing.py", "test_an_approved_reorder_becomes_one_po_and_raises_on_order"),
    "Analytics: fact insert is idempotent": (
        "analytics", "tests/test_sales.py", "test_fact_insert_is_idempotent_even_for_a_reread_event"),
    "Analytics: a late event marks its day dirty and J2 recomputes it": (
        "analytics", "tests/test_sales.py", "test_a_late_event_marks_its_day_dirty_and_day_close_recomputes_it"),
    "Analytics: reorder formula on a hand-worked example": (
        "analytics", "tests/test_replenishment.py", "test_need_is_rounded_up_to_the_pack_and_counts_stock_on_order"),
    "Analytics: forecast method chosen by history length": (
        "analytics", "tests/test_forecasting.py", "test_method_depends_on_history_length"),
    "Analytics: LLM output with an invented number falls back": (
        "analytics", "tests/test_insights.py", "test_generate_retries_once_then_falls_back_to_the_template"),
}  # fmt: skip


def missing() -> list[str]:
    gone = []
    for need, (service, path, name) in REQUIRED.items():
        source = ROOT / "services" / service / path
        if not source.exists() or not re.search(rf"^def {name}\(", source.read_text(), re.MULTILINE):
            gone.append(f"{need}: services/{service}/{path}::{name}")
    return gone


def run() -> bool:
    ok = True
    for service in sorted({s for s, _, _ in REQUIRED.values()}):
        ids = sorted({f"{path}::{name}" for s, path, name in REQUIRED.values() if s == service})
        result = subprocess.run(
            ["docker", "compose", "exec", "-T", service, "python", "-m", "pytest", "-q", *ids],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        summary = (result.stdout.strip().splitlines() or ["no output"])[-1]
        passed = result.returncode == 0 and f"{len(ids)} passed" in summary  # a skip or xfail is not a pass
        print(f"{'ok  ' if passed else 'FAIL'} {service}: {summary}")
        ok &= passed
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="store_true", help="run them in the service containers")
    args = parser.parse_args()
    if gone := missing():
        sys.exit("Missing §13 tests:\n  " + "\n  ".join(gone))
    print(f"ok   all {len(REQUIRED)} §13 requirements map to a test")
    if args.run and not run():
        sys.exit(1)


if __name__ == "__main__":
    main()
