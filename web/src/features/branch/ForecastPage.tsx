import { Badge, Card, Group, Select, Skeleton, Stack, Text, Title } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { IconBuildingStore, IconChartLine } from "@tabler/icons-react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Area, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { api, ApiError } from "../../api/client";
import type { Forecast, ForecastMethod, Page, StockRow } from "../../api/types";
import { useBranch } from "../../auth/BranchContext";
import { EmptyState, ErrorState, PageHeader } from "../../ui";
import { usePendingRecommendations } from "./ReorderPage";

const METHOD_LABEL: Record<ForecastMethod, string> = {
  HOLT_WINTERS: "Holt-Winters",
  WEEKDAY_AVG: "Weekday average",
  FALLBACK: "Region and category average",
};

const pct = (wape: string | null) => (wape === null ? "-" : `${Math.round(Number(wape) * 100)}%`);
const shortDate = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });

export function ForecastPage() {
  const { branchId } = useBranch();
  if (!branchId) {
    return (
      <Stack gap="xl">
        <PageHeader title="Forecast" />
        <Card>
          <EmptyState icon={IconBuildingStore} title="No branch to show">
            Forecasts are for branch managers. Your account manages no branch.
          </EmptyState>
        </Card>
      </Stack>
    );
  }
  return <BranchForecast key={branchId} branchId={branchId} />;
}

function BranchForecast({ branchId }: { branchId: string }) {
  const [params, setParams] = useSearchParams();
  const recs = usePendingRecommendations(branchId);
  const sku = params.get("sku") ?? recs.data?.[0]?.sku ?? null;

  return (
    <Stack gap="xl">
      <PageHeader
        title="Forecast"
        description="Units sold per day for the last 8 weeks, and the forecast for the next 14 days with its likely range."
        actions={
          <SkuPicker branchId={branchId} value={sku} onChange={(s) => setParams({ sku: s }, { replace: true })} />
        }
      />
      {sku ? (
        <ForecastChart branchId={branchId} sku={sku} />
      ) : recs.isLoading ? (
        <Skeleton height={360} radius="lg" />
      ) : (
        <Card>
          <EmptyState icon={IconChartLine} title="Pick a product">
            Search for a product by SKU or name to see its forecast.
          </EmptyState>
        </Card>
      )}
    </Stack>
  );
}

function SkuPicker({
  branchId,
  value,
  onChange,
}: {
  branchId: string;
  value: string | null;
  onChange: (sku: string) => void;
}) {
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<{ value: string; label: string } | null>(null);
  const [q] = useDebouncedValue(search.trim(), 300);
  const stock = useQuery({
    queryKey: ["stock-search", branchId, q],
    queryFn: () => {
      const query = new URLSearchParams({ branch_id: branchId, page_size: "20" });
      if (q) query.set("q", q);
      return api<Page<StockRow>>(`/inventory/stock?${query}`);
    },
    placeholderData: keepPreviousData,
  });
  const options = (stock.data?.results ?? []).map((r) => ({
    value: r.sku,
    label: `${r.sku} · ${r.name || "Unknown"}`,
  }));
  if (value && !options.some((o) => o.value === value)) {
    options.unshift(picked?.value === value ? picked : { value, label: value });
  }

  return (
    <Select
      aria-label="Product"
      placeholder="Search SKU or name"
      w={300}
      searchable
      data={options}
      value={value}
      allowDeselect={false}
      nothingFoundMessage="No products match"
      filter={({ options: all }) => all}
      onSearchChange={(s) => setSearch(options.some((o) => o.label === s) ? "" : s)}
      onChange={(s, option) => {
        if (!s) return;
        setPicked(option);
        onChange(s);
      }}
    />
  );
}

function ForecastChart({ branchId, sku }: { branchId: string; sku: string }) {
  const forecast = useQuery({
    queryKey: ["forecast", branchId, sku],
    queryFn: () => api<Forecast>(`/analytics/forecasts?${new URLSearchParams({ branch_id: branchId, sku })}`),
    retry: (count, e) => !(e instanceof ApiError && e.status === 404) && count < 1,
  });

  if (forecast.isLoading) return <Skeleton height={360} radius="lg" />;
  if (forecast.error instanceof ApiError && forecast.error.status === 404) {
    return (
      <Card>
        <EmptyState icon={IconChartLine} title="No forecast for this product">
          The nightly forecast covers products with sales in the last 6 months.
        </EmptyState>
      </Card>
    );
  }
  if (forecast.error) return <ErrorState error={forecast.error} onRetry={() => forecast.refetch()} />;
  const f = forecast.data!;
  const { wape, baseline_wape: baseline } = f.run;
  const beatsBaseline = wape !== null && baseline !== null && Number(wape) < Number(baseline);

  const rows = [
    ...f.actuals.map((a) => ({ date: a.date, actual: a.units })),
    ...f.forecast.map((d) => ({
      date: d.target_date,
      mid: Number(d.units_mid),
      band: [Number(d.units_low), Number(d.units_high)],
    })),
  ];

  return (
    <Card>
      <Stack gap="md">
        <Group justify="space-between" align="flex-start">
          <div>
            <Title order={3}>{sku}</Title>
            <Text size="sm" c="dimmed">
              {METHOD_LABEL[f.run.method]}, data up to {shortDate(f.run.data_cutoff)}
            </Text>
          </div>
          <Group gap="xs">
            <Badge size="lg" variant="light" color={beatsBaseline ? "green" : "yellow"}>
              WAPE {pct(wape)}
            </Badge>
            <Text size="sm" c="dimmed">
              vs {pct(baseline)} for "same day last week"
            </Text>
          </Group>
        </Group>
        <div style={{ height: 320 }} role="img" aria-label={`Daily units sold and forecast for ${sku}`}>
          <ResponsiveContainer>
            <ComposedChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
              <CartesianGrid vertical={false} stroke="var(--app-hairline)" />
              <XAxis
                dataKey="date"
                tickFormatter={shortDate}
                minTickGap={24}
                tick={{ fontSize: 12, fill: "var(--mantine-color-dimmed)" }}
                stroke="var(--app-hairline)"
              />
              <YAxis allowDecimals={false} tick={{ fontSize: 12, fill: "var(--mantine-color-dimmed)" }} stroke="none" />
              <Tooltip
                labelFormatter={(d: string) => shortDate(d)}
                formatter={(v: number | number[], name: string) =>
                  Array.isArray(v) ? [`${v[0].toFixed(1)} to ${v[1].toFixed(1)}`, name] : [v.toFixed?.(1) ?? v, name]
                }
                contentStyle={{
                  background: "var(--app-surface)",
                  border: "1px solid var(--app-hairline)",
                  borderRadius: 8,
                  fontSize: 13,
                }}
              />
              <Area
                dataKey="band"
                name="Likely range (80%)"
                stroke="none"
                fill="var(--mantine-color-accent-6)"
                fillOpacity={0.15}
                isAnimationActive={false}
              />
              <Line
                dataKey="actual"
                name="Sold"
                stroke="var(--mantine-color-text)"
                strokeWidth={1.5}
                dot={false}
                isAnimationActive={false}
              />
              <Line
                dataKey="mid"
                name="Forecast"
                stroke="var(--mantine-color-accent-6)"
                strokeWidth={2}
                strokeDasharray="5 3"
                dot={false}
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
        <Text size="xs" c="dimmed" className="measure">
          WAPE is the forecast's error on the last 14 days, held out and scored as weekly totals across all products in
          the run. Lower is better.
        </Text>
      </Stack>
    </Card>
  );
}
