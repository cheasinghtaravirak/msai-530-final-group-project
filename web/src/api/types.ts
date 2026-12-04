export interface Page<T> {
  results: T[];
  count: number;
}

export interface PosItem {
  sku: string;
  name: string;
  unit_price: string | null;
}

export type PaymentMethod = "CASH" | "CARD" | "QR";

export interface Payment {
  method: PaymentMethod;
  amount: string;
}

export interface OrderLine {
  line_no: number;
  sku: string;
  name: string;
  unit_price: string;
  qty: number;
  line_total: string;
}

export interface Order {
  order_id: string;
  branch_id: string;
  cashier_id: string;
  status: "COMPLETED" | "REFUNDED";
  total_amount: string;
  completed_at: string;
  sale_date: string;
  refunded_at: string | null;
  refund_date: string | null;
  lines: OrderLine[];
  payments: Payment[];
}

export interface StockRow {
  sku: string;
  name: string;
  on_hand: number;
  on_order: number;
  low: boolean;
}

export interface Movement {
  movement_id: string;
  qty_delta: number;
  reason: "SALE" | "REFUND" | "RECEIPT" | "ADJUST" | "TRANSFER_OUT" | "TRANSFER_IN";
  source_ref: string;
  source_line: number;
  note: string;
  created_by: string | null;
  occurred_at: string;
}

export interface SalesPeriod {
  period: string;
  branch_id: string;
  revenue: string;
  units: number;
  orders: number;
  avg_basket: string;
  status: string;
}

export type ForecastMethod = "HOLT_WINTERS" | "WEEKDAY_AVG" | "FALLBACK";

export interface Forecast {
  branch_id: string;
  sku: string;
  run: {
    run_id: string;
    method: ForecastMethod;
    data_cutoff: string;
    wape: string | null;
    baseline_wape: string | null;
  };
  actuals: { date: string; units: number }[];
  forecast: { target_date: string; units_low: string; units_mid: string; units_high: string }[];
}

export interface Recommendation {
  recommendation_id: string;
  run_id: string | null;
  branch_id: string;
  sku: string;
  name: string;
  type: "REORDER" | "TRANSFER";
  suggested_qty: number;
  supplier_id: string | null;
  source_branch_id: string | null;
  reason: string;
  status: "PENDING" | "APPROVED" | "EDITED" | "REJECTED" | "EXPIRED";
  fallback: boolean;
}

export interface SalesAnomaly {
  anomaly_id: string;
  run_id: string;
  branch_id: string;
  sku: string;
  name: string;
  sale_date: string;
  actual_units: number;
  expected_low: string;
  days_below: number;
  status: "OPEN" | "CHECKED" | "DISMISSED";
}

export type LlmStatus = "OK" | "FALLBACK";

export interface Explanation {
  recommendation_id: string;
  text: string;
  status: LlmStatus;
  model: string;
  created_at: string;
}

export interface AnalystAnswer {
  answer: string;
  status: "OK" | "REFUSED";
  model: string;
  latency_ms: number;
  tools_used: string[];
  charts: ChartSpec[];
}

export type ChartKind = "bar" | "horizontal_bar" | "stacked_bar" | "line" | "area" | "pie" | "scatter";
export type ChartUnit = "money" | "units" | "percent" | "count";

/** A chart the analyst drew. The server checked its shape and every number in it. Scatter uses only
 * points; every other kind uses categories and series, each series holding one value per category. */
export interface ChartSpec {
  kind: ChartKind;
  title: string;
  unit: ChartUnit | null;
  x_label: string | null;
  y_label: string | null;
  categories: string[];
  series: { name: string; values: number[] }[];
  points: { x: number; y: number; label: string | null }[];
}

/** One line of the NDJSON reply from POST /analytics/analyst/ask. */
export type AnalystEvent =
  { type: "step"; tool: string } | ({ type: "answer" } & AnalystAnswer) | { type: "error"; message: string };

export interface Briefing {
  briefing_id: string;
  branch_id: string;
  briefing_date: string;
  status: LlmStatus;
  model: string;
  prompt_version: string;
  output: { headline: string; highlights: string[]; risks: string[]; actions: string[] } | null;
  created_at: string;
}

export interface BranchMonth {
  branch_id: string;
  name: string;
  revenue: string;
  units: number;
  orders: number;
  avg_basket: string;
  growth_vs_last_year: string | null;
  stockout_days: number;
  status: "PROVISIONAL" | "FINAL";
}

export interface TopSku {
  sku: string;
  name: string;
  category_name: string;
  units: number;
  revenue: string;
}

export interface PurchaseOrder {
  po_id: string;
  branch_id: string;
  supplier_id: string;
  recommendation_id: string | null;
  status: "OPEN" | "PARTIAL" | "RECEIVED" | "CANCELLED";
  created_at: string;
  lines: { sku: string; name: string; qty_ordered: number; qty_received: number }[];
}
