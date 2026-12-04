import type { Order, PaymentMethod } from "../../api/types";
import { fromCents, toCents } from "../../money";

export interface CartLine {
  sku: string;
  name: string;
  unitCents: number;
  qty: number;
  /** The branch's count when the item was added. Missing or null: unknown, so only the server's check applies. */
  onHand?: number | null;
}

/** False when the till knows the branch has fewer than qty. */
export function inStock(line: Pick<CartLine, "onHand">, qty: number): boolean {
  return line.onHand == null || qty <= line.onHand;
}

export interface Tender {
  method: PaymentMethod;
  tendered: string;
}

export type Failure =
  | { kind: "prices_changed" }
  | { kind: "item"; sku: string; message: string; outOfStock?: boolean }
  | { kind: "error"; message: string };

// unconfirmed: frozen until a retry under the same orderId is answered; the server replays a known orderId.
export type Sale =
  | { step: "idle" }
  | { step: "cart"; orderId: string; lines: CartLine[]; tender: Tender; failure: Failure | null }
  | { step: "submitting"; orderId: string; lines: CartLine[]; tender: Tender }
  | { step: "unconfirmed"; orderId: string; lines: CartLine[]; tender: Tender; message: string }
  | { step: "receipt"; order: Order; tender: Tender; chargedCents: number; replayed: boolean };

export type SaleAction =
  | { type: "add"; line: Omit<CartLine, "qty">; newOrderId: string }
  | { type: "set_qty"; sku: string; qty: number }
  | { type: "remove"; sku: string }
  | { type: "clear" }
  | { type: "tender"; tender: Partial<Tender> }
  | { type: "submit" }
  | { type: "succeeded"; order: Order; replayed: boolean }
  | {
      type: "failed";
      failure: Failure;
      prices?: { sku: string; unit_price: string }[];
      stock?: { sku: string; on_hand: number }[];
    }
  | { type: "unanswered"; message: string }
  | { type: "new_sale" };

export const IDLE: Sale = { step: "idle" };

export function cartTotal(lines: CartLine[]): number {
  return lines.reduce((sum, l) => sum + l.unitCents * l.qty, 0);
}

export function tenderedCents(tender: Tender): number | null {
  return toCents(tender.tendered);
}

export function canSubmit(sale: Sale): boolean {
  if (sale.step === "unconfirmed") return true;
  if (sale.step !== "cart") return false;
  if (sale.tender.method !== "CASH") return true;
  const cash = tenderedCents(sale.tender);
  return cash !== null && cash >= cartTotal(sale.lines);
}

export function orderRequest(sale: { orderId: string; lines: CartLine[]; tender: Tender }, branchId: string) {
  return {
    order_id: sale.orderId,
    branch_id: branchId,
    lines: sale.lines.map(({ sku, qty }) => ({ sku, qty })),
    payments: [{ method: sale.tender.method, amount: fromCents(cartTotal(sale.lines)) }],
  };
}

export function saleReducer(sale: Sale, action: SaleAction): Sale {
  switch (action.type) {
    case "add": {
      if (!inStock(action.line, 1)) return sale;
      if (sale.step === "idle") {
        return {
          step: "cart",
          orderId: action.newOrderId,
          lines: [{ ...action.line, qty: 1 }],
          tender: { method: "CASH", tendered: "" },
          failure: null,
        };
      }
      if (sale.step !== "cart") return sale;
      const exists = sale.lines.some((l) => l.sku === action.line.sku);
      const lines = exists
        ? sale.lines.map((l) =>
            l.sku === action.line.sku
              ? { ...l, onHand: action.line.onHand, qty: inStock(action.line, l.qty + 1) ? l.qty + 1 : l.qty }
              : l,
          )
        : [...sale.lines, { ...action.line, qty: 1 }];
      return { ...sale, lines };
    }
    case "set_qty": {
      if (sale.step !== "cart" || action.qty < 1) return sale;
      const line = sale.lines.find((l) => l.sku === action.sku);
      // Lowering is always allowed, so a cart that is already over the count can be brought back under it.
      if (!line || (action.qty > line.qty && !inStock(line, action.qty))) return sale;
      return { ...sale, lines: sale.lines.map((l) => (l === line ? { ...l, qty: action.qty } : l)) };
    }
    case "remove": {
      if (sale.step !== "cart") return sale;
      const lines = sale.lines.filter((l) => l.sku !== action.sku);
      if (lines.length === 0) return IDLE;
      const failure = sale.failure?.kind === "item" && sale.failure.sku === action.sku ? null : sale.failure;
      return { ...sale, lines, failure };
    }
    case "clear":
      return sale.step === "cart" ? IDLE : sale;
    case "tender":
      return sale.step === "cart" ? { ...sale, tender: { ...sale.tender, ...action.tender } } : sale;
    case "submit":
      if (!canSubmit(sale) || (sale.step !== "cart" && sale.step !== "unconfirmed")) return sale;
      return { step: "submitting", orderId: sale.orderId, lines: sale.lines, tender: sale.tender };
    case "succeeded":
      if (sale.step !== "submitting") return sale;
      return {
        step: "receipt",
        order: action.order,
        tender: sale.tender,
        chargedCents: cartTotal(sale.lines),
        replayed: action.replayed,
      };
    case "failed": {
      if (sale.step !== "submitting") return sale;
      const prices = new Map(action.prices?.map((p) => [p.sku, toCents(p.unit_price)]));
      const stock = new Map(action.stock?.map((s) => [s.sku, s.on_hand]));
      const lines = sale.lines.map((l) => {
        const cents = prices.get(l.sku);
        return { ...l, unitCents: cents ?? l.unitCents, onHand: stock.get(l.sku) ?? l.onHand };
      });
      return { ...sale, step: "cart", lines, failure: action.failure };
    }
    case "unanswered":
      return sale.step === "submitting" ? { ...sale, step: "unconfirmed", message: action.message } : sale;
    case "new_sale":
      return sale.step === "receipt" ? IDLE : sale;
  }
}
