import { Anchor, Button, Card, Grid, Group, SimpleGrid, Skeleton, Stack, Table, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconBuildingStore } from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { api } from "../../api/client";
import type { Page, SalesAnomaly, SalesPeriod, StockRow } from "../../api/types";
import { useBranch } from "../../auth/BranchContext";
import { fromCents } from "../../money";
import { EmptyState, ErrorState, formatMoney, PageHeader, StatTile, today } from "../../ui";
import { BriefingCard } from "../insights/BriefingCard";
import { usePendingRecommendations } from "./ReorderPage";

const loading = <Skeleton height={36} width={96} radius="sm" />;

export function BranchDashboard() {
  const { branchId } = useBranch();

  if (!branchId) {
    return (
      <Stack gap="xl">
        <PageHeader title="Branch dashboard" />
        <Card>
          <EmptyState icon={IconBuildingStore} title="No branch to show">
            This dashboard shows a branch you manage, and your account manages none. Company-wide numbers live on the
            company dashboard.
          </EmptyState>
        </Card>
      </Stack>
    );
  }

  return (
    <Stack gap="xl">
      <PageHeader title="Branch dashboard" description={`Showing ${branchId}.`} />
      <TodaySoFar branchId={branchId} />
      <Grid gutter="lg">
        <Grid.Col span={{ base: 12, md: 7 }}>
          <LastThirtyDays branchId={branchId} />
        </Grid.Col>
        <Grid.Col span={{ base: 12, md: 5 }}>
          <MonthVsLast branchId={branchId} />
        </Grid.Col>
      </Grid>
      <Grid gutter="lg">
        <Grid.Col span={{ base: 12, md: 7 }}>
          <BriefingCard branchId={branchId} />
        </Grid.Col>
        <Grid.Col span={{ base: 12, md: 5 }}>
          <Stack gap="lg" h="100%">
            <StockAlerts branchId={branchId} />
            <Reorders branchId={branchId} />
            <SalesAlerts branchId={branchId} />
          </Stack>
        </Grid.Col>
      </Grid>
    </Stack>
  );
}

function TodaySoFar({ branchId }: { branchId: string }) {
  const report = useQuery({
    queryKey: ["sales-report", branchId],
    queryFn: () => {
      const params = new URLSearchParams({ scope: "branch", branch_id: branchId, grain: "day" });
      return api<Page<SalesPeriod>>(`/analytics/reports/sales?${params}`);
    },
    refetchInterval: 3000,
  });
  const day = report.data?.results[0];
  const show = (value: (d: SalesPeriod) => ReactNode) => (day ? value(day) : report.isLoading ? loading : "-");

  return (
    <Stack gap="sm">
      <Title order={2}>Today so far</Title>
      {report.error && <ErrorState error={report.error} onRetry={() => report.refetch()} />}
      <SimpleGrid cols={{ base: 2, md: 4 }} spacing="lg">
        <StatTile label="Revenue" value={show((d) => formatMoney(d.revenue))} hint="Net of refunds" />
        <StatTile label="Orders" value={show((d) => d.orders)} />
        <StatTile label="Units sold" value={show((d) => d.units)} />
        <StatTile label="Average basket" value={show((d) => formatMoney(d.avg_basket))} />
      </SimpleGrid>
    </Stack>
  );
}

const DAY_MS = 86_400_000;
/** Revenue can be negative on a day of refunds, which toCents (built for cash entered at the till) rejects. */
const cents = (amount: string) => Math.round(Number(amount) * 100);

function shiftDay(day: string, days: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10);
}

function useSalesReport(branchId: string, grain: "day" | "month", from: string, to: string) {
  return useQuery({
    queryKey: ["sales-report", branchId, grain, from, to],
    queryFn: () => {
      const params = new URLSearchParams({ scope: "branch", branch_id: branchId, grain, from, to });
      return api<Page<SalesPeriod>>(`/analytics/reports/sales?${params}`);
    },
  });
}

function LastThirtyDays({ branchId }: { branchId: string }) {
  const last = today();
  const first = shiftDay(last, -29);
  const report = useSalesReport(branchId, "day", first, last);
  const byDay = new Map(report.data?.results.map((r) => [r.period, r]));
  // A day without sales has no row: show it as zero, so the bars keep their place.
  const data = Array.from({ length: 30 }, (_, i) => {
    const day = shiftDay(first, i);
    return { day, label: day.slice(5), revenue: Number(byDay.get(day)?.revenue ?? 0) };
  });
  const rows = report.data?.results ?? [];
  const total = fromCents(rows.reduce((sum, r) => sum + cents(r.revenue), 0));
  const orders = rows.reduce((sum, r) => sum + r.orders, 0);

  return (
    <Card h="100%">
      <Stack gap="md">
        <div>
          <Title order={3}>Last 30 days</Title>
          <Text size="sm" c="dimmed">
            {report.data ? `${formatMoney(total)} from ${orders} orders, today included` : " "}
          </Text>
        </div>
        {report.error && <ErrorState error={report.error} onRetry={() => report.refetch()} />}
        <div style={{ height: 200 }} role="img" aria-label="Revenue per day for the last 30 days">
          {report.data && (
            <ResponsiveContainer>
              <BarChart data={data}>
                <CartesianGrid vertical={false} stroke="var(--app-hairline)" />
                <XAxis
                  dataKey="label"
                  interval={6}
                  tick={{ fontSize: 12, fill: "var(--mantine-color-dimmed)" }}
                  stroke="var(--app-hairline)"
                />
                <YAxis
                  width={48}
                  tickFormatter={(v: number) => (v >= 1000 ? `$${Math.round(v / 100) / 10}k` : `$${v}`)}
                  tick={{ fontSize: 12, fill: "var(--mantine-color-dimmed)" }}
                  stroke="none"
                />
                <Tooltip
                  formatter={(v: number) => [formatMoney(v.toFixed(2)), "Revenue"]}
                  labelFormatter={(_, payload) => payload?.[0]?.payload.day ?? ""}
                  cursor={{ fill: "var(--mantine-color-default-hover)" }}
                  contentStyle={{
                    background: "var(--app-surface)",
                    border: "1px solid var(--app-hairline)",
                    borderRadius: 8,
                    fontSize: 13,
                  }}
                />
                <Bar dataKey="revenue" fill="var(--mantine-color-accent-6)" radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>
      </Stack>
    </Card>
  );
}

function previousMonth(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return number === 1 ? `${year - 1}-12` : `${year}-${String(number - 1).padStart(2, "0")}`;
}

function daysInMonth(month: string): number {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number, 0)).getUTCDate();
}

function Change({ now, before }: { now: number | null; before: number | null }) {
  if (now === null || !before) return <Text c="dimmed">-</Text>;
  const pct = (now / before - 1) * 100;
  return (
    <Text span size="sm" fw={500} className="num" c={pct < 0 ? "red.7" : "green.7"}>
      {pct > 0 ? "+" : ""}
      {pct.toFixed(1)}%
    </Text>
  );
}

function MonthVsLast({ branchId }: { branchId: string }) {
  const thisMonth = today().slice(0, 7);
  const lastMonth = previousMonth(thisMonth);
  const report = useSalesReport(branchId, "month", lastMonth, thisMonth);
  const now = report.data?.results.find((r) => r.period === thisMonth);
  const before = report.data?.results.find((r) => r.period === lastMonth);
  const closedDays = Number(today().slice(8)) - 1; // months hold closed days only: up to yesterday
  const perDay = (row: SalesPeriod | undefined, days: number) => (row && days ? cents(row.revenue) / days : null);
  const nowPerDay = perDay(now, closedDays);
  const beforePerDay = perDay(before, daysInMonth(lastMonth));
  const money = (value: string | undefined) => (value === undefined ? "-" : formatMoney(value));
  const perDayMoney = (value: number | null) => (value === null ? "-" : formatMoney(fromCents(Math.round(value))));
  const rows: { label: string; now: ReactNode; before: ReactNode; change: ReactNode }[] = [
    { label: "Revenue", now: money(now?.revenue), before: money(before?.revenue), change: null },
    {
      label: "Revenue per day",
      now: perDayMoney(nowPerDay),
      before: perDayMoney(beforePerDay),
      change: <Change now={nowPerDay} before={beforePerDay} />,
    },
    { label: "Orders", now: now?.orders ?? "-", before: before?.orders ?? "-", change: null },
    {
      label: "Average basket",
      now: money(now?.avg_basket),
      before: money(before?.avg_basket),
      change: <Change now={now ? cents(now.avg_basket) : null} before={before ? cents(before.avg_basket) : null} />,
    },
  ];
  const plural = closedDays === 1 ? "" : "s";

  return (
    <Card h="100%">
      <Stack gap="md">
        <div>
          <Title order={3}>This month vs last</Title>
          <Text size="sm" c="dimmed">
            {closedDays
              ? `This month runs to yesterday (${closedDays} day${plural}), so compare per day.`
              : "This month starts counting after today's day close."}
          </Text>
        </div>
        {report.error && <ErrorState error={report.error} onRetry={() => report.refetch()} />}
        <Table>
          <Table.Thead className="table-head">
            <Table.Tr>
              <Table.Th />
              <Table.Th ta="right">This month</Table.Th>
              <Table.Th ta="right">Last month</Table.Th>
              <Table.Th ta="right">Change</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {rows.map((r) => (
              <Table.Tr key={r.label}>
                <Table.Td>
                  <Text size="sm">{r.label}</Text>
                </Table.Td>
                <Table.Td ta="right" className="num" fw={600}>
                  {report.isLoading ? loading : r.now}
                </Table.Td>
                <Table.Td ta="right" className="num">
                  {report.isLoading ? loading : r.before}
                </Table.Td>
                <Table.Td ta="right">{r.change}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Stack>
    </Card>
  );
}

function useStockCount(branchId: string, flag: "low_only" | "negative_only") {
  return useQuery({
    queryKey: ["stock-count", branchId, flag],
    queryFn: () => {
      const params = new URLSearchParams({ branch_id: branchId, [flag]: "true", page_size: "1" });
      return api<Page<StockRow>>(`/inventory/stock?${params}`).then((r) => r.count);
    },
    refetchInterval: 5000,
  });
}

function StockAlerts({ branchId }: { branchId: string }) {
  const low = useStockCount(branchId, "low_only");
  const negative = useStockCount(branchId, "negative_only");
  const rows = [
    { label: "Running low", query: low, filter: "low", color: "orange.7" },
    { label: "Below zero", query: negative, filter: "negative", color: "red.7" },
  ];

  return (
    <Card>
      <Stack gap="md">
        <Group justify="space-between">
          <Title order={3}>Stock</Title>
          <Anchor component={Link} to="/branch/stock" size="sm">
            View all stock
          </Anchor>
        </Group>
        {low.error && <ErrorState error={low.error} onRetry={() => low.refetch()} />}
        <SimpleGrid cols={2}>
          {rows.map(({ label, query, filter, color }) => (
            <Anchor
              key={filter}
              component={Link}
              to={`/branch/stock?filter=${filter}`}
              underline="never"
              c="inherit"
              aria-label={`${label}: ${query.data ?? "loading"} products. Show them.`}
            >
              <Text size="sm" fw={500} c="dimmed">
                {label}
              </Text>
              <Text component="div" className="stat-value" mt={6} c={query.data ? color : undefined}>
                {query.data ?? (query.isLoading ? loading : "-")}
              </Text>
              <Text size="sm" c="dimmed" mt={4}>
                products
              </Text>
            </Anchor>
          ))}
        </SimpleGrid>
      </Stack>
    </Card>
  );
}

function Reorders({ branchId }: { branchId: string }) {
  const recs = usePendingRecommendations(branchId);
  const top = recs.data?.slice(0, 3) ?? [];

  return (
    <Card>
      <Stack gap="md">
        <Group justify="space-between">
          <Title order={3}>Reorder suggestions</Title>
          <Anchor component={Link} to="/branch/reorders" size="sm">
            Review all
          </Anchor>
        </Group>
        {recs.error && <ErrorState error={recs.error} onRetry={() => recs.refetch()} />}
        <div>
          <Text component="div" className="stat-value">
            {recs.data?.length ?? (recs.isLoading ? loading : "-")}
          </Text>
          <Text size="sm" c="dimmed" mt={4}>
            waiting for approval
          </Text>
        </div>
        {top.map((r) => (
          <Group key={r.recommendation_id} justify="space-between" wrap="nowrap">
            <Text size="sm" truncate>
              {r.name || r.sku}
            </Text>
            <Text size="sm" fw={600} className="num">
              {r.suggested_qty}
            </Text>
          </Group>
        ))}
      </Stack>
    </Card>
  );
}

const ALERTS_SHOWN = 5;
type AlertOutcome = "CHECKED" | "DISMISSED";

function SalesAlerts({ branchId }: { branchId: string }) {
  const queryClient = useQueryClient();
  const alerts = useQuery({
    queryKey: ["anomalies", branchId],
    queryFn: () => {
      const params = new URLSearchParams({ branch_id: branchId, page_size: String(ALERTS_SHOWN) });
      return api<Page<SalesAnomaly>>(`/analytics/anomalies?${params}`);
    },
  });
  const close = useMutation({
    mutationFn: ({ alert, status }: { alert: SalesAnomaly; status: AlertOutcome }) =>
      api<SalesAnomaly>(`/analytics/anomalies/${alert.anomaly_id}`, { method: "PATCH", json: { status } }),
    onSuccess: (_, { alert, status }) =>
      notifications.show({
        message: `${alert.name || alert.sku}: ${status === "CHECKED" ? "marked as checked" : "alert dismissed"}`,
      }),
    onError: (e) => notifications.show({ color: "red", message: (e as Error).message }),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["anomalies", branchId] }),
  });
  const rows = alerts.data?.results ?? [];
  const more = (alerts.data?.count ?? 0) - rows.length;

  return (
    <Card>
      <Stack gap="md">
        <div>
          <Title order={3}>Sales alerts</Title>
          <Text size="sm" c="dimmed">
            Products that sold below their forecast&apos;s low end two days in a row. Check the shelf, the price and
            deliveries.
          </Text>
        </div>
        {alerts.error && <ErrorState error={alerts.error} onRetry={() => alerts.refetch()} />}
        {alerts.isLoading && loading}
        {alerts.data && rows.length === 0 && (
          <Text size="sm" fw={500}>
            No sales alerts
          </Text>
        )}
        {rows.map((a) => {
          const name = a.name || a.sku;
          const busy = close.isPending && close.variables?.alert.anomaly_id === a.anomaly_id;
          const act = (status: AlertOutcome) => close.mutate({ alert: a, status });
          return (
            <Group key={a.anomaly_id} justify="space-between" wrap="nowrap" align="flex-start">
              <div style={{ minWidth: 0 }}>
                <Text size="sm" fw={500} truncate>
                  {name}
                </Text>
                <Text size="sm" c="dimmed" className="num">
                  Sold {a.actual_units}, expected at least {Number(a.expected_low)}
                </Text>
                <Text size="xs" c="dimmed" className="num">
                  {a.days_below} days in a row, to {a.sale_date}
                </Text>
              </div>
              <Group gap={4} wrap="nowrap">
                <Button
                  size="compact-xs"
                  variant="default"
                  onClick={() => act("CHECKED")}
                  loading={busy && close.variables?.status === "CHECKED"}
                  disabled={busy}
                  aria-label={`Mark the alert for ${name} as checked`}
                >
                  Checked
                </Button>
                <Button
                  size="compact-xs"
                  variant="subtle"
                  color="gray"
                  onClick={() => act("DISMISSED")}
                  loading={busy && close.variables?.status === "DISMISSED"}
                  disabled={busy}
                  aria-label={`Dismiss the alert for ${name}`}
                >
                  Dismiss
                </Button>
              </Group>
            </Group>
          );
        })}
        {more > 0 && (
          <Text size="sm" c="dimmed">
            {more} more
          </Text>
        )}
      </Stack>
    </Card>
  );
}
