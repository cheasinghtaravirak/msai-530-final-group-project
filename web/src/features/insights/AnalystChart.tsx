import { UnstyledButton } from "@mantine/core";
import { useReducedMotion } from "@mantine/hooks";
import { useState, type ReactElement } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  type TooltipProps,
} from "recharts";

import type { ChartKind, ChartSpec, ChartUnit } from "../../api/types";
import { downloadChartCsv } from "./chartCsv";

const HEIGHT = 260;
const SURFACE = "var(--app-surface)";
const ACCENT = "var(--mantine-color-accent-6)";
const TICK = { fontSize: 12, fill: "var(--mantine-color-dimmed)" };
const BAR_CURSOR = { fill: "var(--mantine-color-default-hover)" };
const CROSSHAIR = { stroke: "var(--app-hairline)", strokeWidth: 1 };
const ACTIVE_DOT = { r: 5, strokeWidth: 2, stroke: SURFACE };

const FORMAT: Record<ChartUnit | "plain", (n: number) => string> = {
  money: new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format,
  units: new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 }).format,
  count: new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 }).format,
  percent: (n) => `${new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(n)}%`,
  plain: new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format,
};

function formatValue(value: number, unit: ChartUnit | null): string {
  return FORMAT[unit ?? "plain"](value);
}

/** Axis ticks are in full under 10,000 and compact once the axis reaches it. */
function tickFormat(unit: ChartUnit | null, max: number): (n: number) => string {
  const format = new Intl.NumberFormat("en-US", {
    notation: max >= 10_000 ? "compact" : "standard",
    maximumFractionDigits: max >= 10_000 ? 1 : 2,
    ...(unit === "money" ? { style: "currency", currency: "USD" } : {}),
  }).format;
  return unit === "percent" ? (n) => `${format(n)}%` : format;
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const SHORT_DATE = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

function shortCategory(category: string): string {
  if (ISO_DATE.test(category)) return SHORT_DATE.format(new Date(`${category}T00:00:00Z`));
  return category.length > 18 ? `${category.slice(0, 17)}…` : category;
}

/** Series take the app accent when alone; several take the validated palette slots in server order. */
function seriesColor(spec: ChartSpec, index: number): string {
  return spec.series.length === 1 && spec.kind !== "pie" ? ACCENT : `var(--analyst-series-${index + 1})`;
}

type Row = Record<string, string | number>;
type Plot = { spec: ChartSpec; rows: Row[]; animate: boolean };

function rowsOf(spec: ChartSpec): Row[] {
  return spec.categories.map((category, i) => {
    const row: Row = { category };
    spec.series.forEach((s, j) => (row[`s${j}`] = s.values[i]));
    return row;
  });
}

function Readout({ active, payload, label, spec }: TooltipProps<number, string> & { spec: ChartSpec }) {
  if (!active || !payload?.length) return null;
  const point = payload[0].payload as ChartSpec["points"][number];
  const heading = spec.kind === "scatter" ? point.label : spec.kind === "pie" ? null : (label as string);
  const rows =
    spec.kind === "scatter"
      ? [
          { key: ACCENT, name: spec.x_label ?? "x", value: formatValue(point.x, null) },
          { key: ACCENT, name: spec.y_label ?? "y", value: formatValue(point.y, spec.unit) },
        ]
      : payload.map((p) => ({
          key: (p.payload as { fill?: string }).fill ?? p.color ?? ACCENT,
          name: String(p.name),
          value: formatValue(Number(p.value), spec.unit),
        }));
  return (
    <div className="analyst-chart-tip">
      {heading && <p className="analyst-chart-tip-head">{heading}</p>}
      {rows.map((row) => (
        <p key={row.name} className="analyst-chart-tip-row">
          <span className="analyst-chart-key" style={{ background: row.key }} aria-hidden />
          <strong>{row.value}</strong>
          <span>{row.name}</span>
        </p>
      ))}
    </div>
  );
}

function legend(spec: ChartSpec, icon: "square" | "plainline") {
  if (spec.series.length < 2 && spec.kind !== "pie") return null;
  return (
    <Legend
      key="legend"
      iconType={icon}
      iconSize={10}
      formatter={(value: string) => <span className="analyst-chart-legend">{value}</span>}
    />
  );
}

function maxValue(spec: ChartSpec): number {
  const values = spec.kind === "scatter" ? spec.points.map((p) => p.y) : spec.series.flatMap((s) => s.values);
  return Math.max(0, ...values.map(Math.abs));
}

/** Grid, axes, tooltip and legend shared by the charts with a category axis and one value axis. */
function cartesianChrome(
  spec: ChartSpec,
  opts: { horizontal?: boolean; cursor: object; icon: "square" | "plainline"; everyLabel?: boolean },
) {
  const valueAxis = { tick: TICK, stroke: "none", tickFormatter: tickFormat(spec.unit, maxValue(spec)) };
  const categoryAxis = {
    dataKey: "category",
    tick: TICK,
    stroke: "var(--app-hairline)",
    tickFormatter: shortCategory,
    minTickGap: 8,
  };
  const xLabel = spec.x_label
    ? { value: spec.x_label, position: "insideBottom" as const, offset: -2, ...TICK }
    : undefined;
  return [
    <CartesianGrid
      key="grid"
      horizontal={!opts.horizontal}
      vertical={!!opts.horizontal}
      stroke="var(--app-hairline)"
    />,
    opts.horizontal ? (
      <XAxis key="x" type="number" {...valueAxis} />
    ) : // Bars name discrete things, so every one is labelled; slanted when they would collide, and the
    // slanted names stand in for the axis title.
    opts.everyLabel && spec.categories.length > 6 ? (
      <XAxis key="x" {...categoryAxis} interval={0} angle={-35} textAnchor="end" height={72} />
    ) : (
      <XAxis key="x" {...categoryAxis} height={spec.x_label ? 44 : 30} label={xLabel} />
    ),
    opts.horizontal ? (
      <YAxis key="y" type="category" {...categoryAxis} width={120} interval={0} />
    ) : (
      <YAxis key="y" {...valueAxis} />
    ),
    <Tooltip key="tip" content={<Readout spec={spec} />} cursor={opts.cursor} isAnimationActive={false} />,
    legend(spec, opts.icon),
  ];
}

const MARGIN = { top: 8, right: 8, bottom: 0, left: 0 };

function bars({ spec, rows, animate }: Plot, horizontal = false): ReactElement {
  return (
    <BarChart data={rows} layout={horizontal ? "vertical" : "horizontal"} margin={MARGIN} barGap={2}>
      {cartesianChrome(spec, { horizontal, cursor: BAR_CURSOR, icon: "square", everyLabel: true })}
      {spec.series.map((s, j) => (
        <Bar
          key={j}
          dataKey={`s${j}`}
          name={s.name}
          fill={seriesColor(spec, j)}
          radius={horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]}
          maxBarSize={24}
          isAnimationActive={animate}
        />
      ))}
    </BarChart>
  );
}

const RENDERERS: Record<ChartKind, (plot: Plot) => ReactElement> = {
  bar: (plot) => bars(plot),
  horizontal_bar: (plot) => bars(plot, true),
  stacked_bar: ({ spec, rows, animate }) => (
    <BarChart data={rows} margin={MARGIN}>
      {cartesianChrome(spec, { cursor: BAR_CURSOR, icon: "square", everyLabel: true })}
      {spec.series.map((s, j) => (
        <Bar
          key={j}
          dataKey={`s${j}`}
          name={s.name}
          stackId="stack"
          fill={seriesColor(spec, j)}
          stroke={SURFACE}
          strokeWidth={2}
          radius={j === spec.series.length - 1 ? [4, 4, 0, 0] : 0}
          maxBarSize={24}
          isAnimationActive={animate}
        />
      ))}
    </BarChart>
  ),
  line: ({ spec, rows, animate }) => (
    <LineChart data={rows} margin={MARGIN}>
      {cartesianChrome(spec, { cursor: CROSSHAIR, icon: "plainline" })}
      {spec.series.map((s, j) => (
        <Line
          key={j}
          type="linear"
          dataKey={`s${j}`}
          name={s.name}
          stroke={seriesColor(spec, j)}
          strokeWidth={2}
          strokeLinecap="round"
          strokeLinejoin="round"
          dot={rows.length === 1 ? { r: 4 } : false}
          activeDot={ACTIVE_DOT}
          isAnimationActive={animate}
        />
      ))}
    </LineChart>
  ),
  area: ({ spec, rows, animate }) => (
    <AreaChart data={rows} margin={MARGIN}>
      {cartesianChrome(spec, { cursor: CROSSHAIR, icon: "square" })}
      {spec.series.map((s, j) => (
        <Area
          key={j}
          type="linear"
          dataKey={`s${j}`}
          name={s.name}
          stroke={seriesColor(spec, j)}
          strokeWidth={2}
          fill={seriesColor(spec, j)}
          fillOpacity={0.1}
          dot={false}
          activeDot={ACTIVE_DOT}
          isAnimationActive={animate}
        />
      ))}
    </AreaChart>
  ),
  pie: ({ spec, animate }) => {
    const slices = spec.categories.map((category, i) => ({
      category,
      value: spec.series[0].values[i],
      fill: seriesColor(spec, i),
    }));
    return (
      <PieChart margin={MARGIN}>
        <Tooltip content={<Readout spec={spec} />} isAnimationActive={false} />
        {legend(spec, "square")}
        <Pie
          data={slices}
          dataKey="value"
          nameKey="category"
          innerRadius="58%"
          outerRadius="82%"
          stroke={SURFACE}
          strokeWidth={2}
          isAnimationActive={animate}
        >
          {slices.map((slice) => (
            <Cell key={slice.category} fill={slice.fill} />
          ))}
        </Pie>
      </PieChart>
    );
  },
  scatter: ({ spec, animate }) => {
    const xLabel = spec.x_label
      ? { value: spec.x_label, position: "insideBottom" as const, offset: -2, ...TICK }
      : undefined;
    return (
      <ScatterChart margin={MARGIN}>
        <CartesianGrid stroke="var(--app-hairline)" />
        <XAxis
          type="number"
          dataKey="x"
          domain={["auto", "auto"]}
          tick={TICK}
          stroke="var(--app-hairline)"
          tickFormatter={tickFormat(null, Math.max(...spec.points.map((p) => Math.abs(p.x))))}
          height={spec.x_label ? 44 : 30}
          label={xLabel}
        />
        <YAxis
          type="number"
          dataKey="y"
          domain={["auto", "auto"]}
          tick={TICK}
          stroke="none"
          tickFormatter={tickFormat(spec.unit, maxValue(spec))}
        />
        <Tooltip content={<Readout spec={spec} />} cursor={false} isAnimationActive={false} />
        <Scatter data={spec.points} shape={<ScatterDot />} isAnimationActive={animate} />
      </ScatterChart>
    );
  },
};

/** An 8px+ dot with a 2px surface ring, inside a 24px transparent hit area. */
function ScatterDot({ cx, cy }: { cx?: number; cy?: number }) {
  return (
    <g>
      <circle cx={cx} cy={cy} r={12} fill="transparent" />
      <circle cx={cx} cy={cy} r={5} fill={ACCENT} stroke={SURFACE} strokeWidth={2} />
    </g>
  );
}

function DataTable({ spec }: { spec: ChartSpec }) {
  const scatter = spec.kind === "scatter";
  const head = scatter
    ? ["", spec.x_label ?? "x", spec.y_label ?? "y"]
    : [spec.x_label ?? "", ...spec.series.map((s) => s.name)];
  const body = scatter
    ? spec.points.map((p) => [p.label ?? "", formatValue(p.x, null), formatValue(p.y, spec.unit)])
    : spec.categories.map((c, i) => [c, ...spec.series.map((s) => formatValue(s.values[i], spec.unit))]);
  return (
    <div className="analyst-chart-table">
      <table aria-label={spec.title}>
        <thead>
          <tr>
            {head.map((h, i) => (
              <th key={i} scope="col" data-num={i > 0 || undefined}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.map((cells, r) => (
            <tr key={r}>
              {cells.map((cell, i) =>
                i === 0 ? (
                  <th key={i} scope="row">
                    {cell}
                  </th>
                ) : (
                  <td key={i} data-num>
                    {cell}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** `still` turns animation off so a chart re-measured for the printed report draws in full at once. */
export function AnalystChart({ spec, still = false }: { spec: ChartSpec; still?: boolean }) {
  const [asTable, setAsTable] = useState(false);
  const reduceMotion = useReducedMotion();
  const height =
    spec.kind === "horizontal_bar"
      ? Math.max(HEIGHT, spec.categories.length * (spec.series.length * 20 + 8) + 40)
      : HEIGHT;
  return (
    <figure className="analyst-chart">
      <figcaption className="analyst-chart-head">
        <span className="analyst-chart-title">{spec.title}</span>
        <span className="analyst-chart-actions">
          <UnstyledButton className="analyst-chart-toggle" onClick={() => setAsTable((t) => !t)}>
            {asTable ? "Show chart" : "Show table"}
          </UnstyledButton>
          <UnstyledButton
            className="analyst-chart-toggle"
            aria-label={`Download CSV of ${spec.title}`}
            onClick={() => downloadChartCsv(spec)}
          >
            Download CSV
          </UnstyledButton>
        </span>
      </figcaption>
      {asTable ? (
        <DataTable spec={spec} />
      ) : (
        <>
          {spec.y_label && spec.kind !== "pie" && <p className="analyst-chart-axis">{spec.y_label}</p>}
          <div style={{ height }} role="img" aria-label={spec.title}>
            <ResponsiveContainer>
              {RENDERERS[spec.kind]({ spec, rows: rowsOf(spec), animate: !reduceMotion && !still })}
            </ResponsiveContainer>
          </div>
        </>
      )}
    </figure>
  );
}
