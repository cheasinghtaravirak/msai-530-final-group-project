import assert from "node:assert/strict";

import { IDLE, saleReducer, type Sale, type SaleAction } from "../src/features/pos/sale";

const cola = { sku: "TEST-COLA", name: "Test cola", unitCents: 170 };
const bread = { sku: "TEST-BREAD", name: "Test bread", unitCents: 150 };
const run = (sale: Sale, ...actions: SaleAction[]) => actions.reduce(saleReducer, sale);

const submitted = run(
  IDLE,
  { type: "add", line: cola, newOrderId: "order-1" },
  { type: "tender", tender: { method: "CARD" } },
  { type: "submit" },
);
const unconfirmed = saleReducer(submitted, { type: "unanswered", message: "Cannot reach the server" });
assert.equal(unconfirmed.step, "unconfirmed");

const edits: SaleAction[] = [
  { type: "add", line: bread, newOrderId: "order-2" },
  { type: "add", line: cola, newOrderId: "order-2" },
  { type: "set_qty", sku: cola.sku, qty: 3 },
  { type: "remove", sku: cola.sku },
  { type: "clear" },
  { type: "tender", tender: { method: "CASH" } },
];
for (const edit of edits) {
  assert.equal(saleReducer(unconfirmed, edit), unconfirmed, `${edit.type} is refused while the outcome is unknown`);
}

const retried = saleReducer(unconfirmed, { type: "submit" });
assert.equal(retried.step, "submitting");
assert.equal(retried.step === "submitting" && retried.orderId, "order-1", "a retry reuses the order id");
assert.equal(saleReducer(retried, { type: "unanswered", message: "Service unavailable" }).step, "unconfirmed");

const refused = saleReducer(retried, { type: "failed", failure: { kind: "prices_changed" } });
assert.equal(refused.step, "cart", "a definite 4xx unlocks the cart");
const edited = saleReducer(refused, { type: "add", line: bread, newOrderId: "order-2" });
assert.equal(edited.step === "cart" && edited.lines.length, 2, "an unlocked cart can be edited again");

const order = { order_id: "order-1", total_amount: "1.70" } as Extract<Sale, { step: "receipt" }>["order"];
const receipt = saleReducer(retried, { type: "succeeded", order, replayed: true });
assert.equal(receipt.step === "receipt" && receipt.replayed, true, "a retry that finds the sale shows its receipt");

const qtyOf = (sale: Sale) => (sale.step === "cart" ? sale.lines[0].qty : null);
const two = { ...cola, onHand: 2 };
const capped = run(
  IDLE,
  { type: "add", line: two, newOrderId: "order-3" },
  { type: "add", line: two, newOrderId: "order-3" },
  { type: "add", line: two, newOrderId: "order-3" },
  { type: "set_qty", sku: cola.sku, qty: 3 },
);
assert.equal(qtyOf(capped), 2, "the quantity stops at the count on hand");
assert.equal(saleReducer(IDLE, { type: "add", line: { ...cola, onHand: 0 }, newOrderId: "order-3" }), IDLE);
const unknown = run(
  IDLE,
  { type: "add", line: cola, newOrderId: "order-3" },
  { type: "set_qty", sku: cola.sku, qty: 9 },
);
assert.equal(qtyOf(unknown), 9, "an unknown count leaves the check to the server");
const short = run(
  unknown,
  { type: "tender", tender: { method: "CARD" } },
  { type: "submit" },
  {
    type: "failed",
    failure: { kind: "item", sku: cola.sku, message: "Only 4", outOfStock: true },
    stock: [{ sku: cola.sku, on_hand: 4 }],
  },
);
assert.equal(qtyOf(saleReducer(short, { type: "set_qty", sku: cola.sku, qty: 10 })), 9, "a refusal sets the cap");
assert.equal(qtyOf(saleReducer(short, { type: "set_qty", sku: cola.sku, qty: 8 })), 8, "lowering is still allowed");

console.log("sale reducer: all checks passed");
