import type { ChartSpec, ChartUnit } from "../../api/types";

/** Plain numbers a spreadsheet parses: no currency symbol, no thousands separator, the same rounding as the chart. */
const NUMBER: Record<ChartUnit | "plain", (n: number) => string> = {
  money: plain({ minimumFractionDigits: 2, maximumFractionDigits: 2 }),
  units: plain({ maximumFractionDigits: 0 }),
  count: plain({ maximumFractionDigits: 0 }),
  percent: plain({ maximumFractionDigits: 2 }),
  plain: plain({ maximumFractionDigits: 2 }),
};

function plain(options: Intl.NumberFormatOptions): (n: number) => string {
  const format = new Intl.NumberFormat("en-US", { ...options, useGrouping: false }).format;
  return (n) => format(n === 0 ? 0 : n).replace(/^-0(\.0+)?$/, "0$1");
}

/** RFC 4180 quoting. Text that a spreadsheet would run as a formula gets a leading apostrophe. */
function text(value: string): string {
  const safe = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  return /[",\r\n]/.test(safe) ? `"${safe.replaceAll('"', '""')}"` : safe;
}

/** The chart's data as a CSV file: a UTF-8 BOM so Excel reads non-ASCII names, then CRLF rows. */
export function chartToCsv(spec: ChartSpec): string {
  const num = NUMBER[spec.unit ?? "plain"];
  const rows =
    spec.kind === "scatter"
      ? [
          [text(spec.x_label ?? "x"), text(spec.y_label ?? "y"), text("Label")],
          ...spec.points.map((p) => [NUMBER.plain(p.x), num(p.y), text(p.label ?? "")]),
        ]
      : [
          [text(spec.x_label ?? "Category"), ...spec.series.map((s) => text(s.name))],
          ...spec.categories.map((c, i) => [text(c), ...spec.series.map((s) => num(s.values[i]))]),
        ];
  return `\uFEFF${rows.map((r) => r.join(",")).join("\r\n")}\r\n`;
}

export function csvFileName(title: string): string {
  const slug = title
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}]+/gu, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 80);
  return `${slug || "chart"}.csv`;
}

export function downloadChartCsv(spec: ChartSpec) {
  const url = URL.createObjectURL(new Blob([chartToCsv(spec)], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = csvFileName(spec.title);
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
