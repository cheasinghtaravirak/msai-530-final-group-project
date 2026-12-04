import { Badge, Card, Grid, Group, Select, SimpleGrid, Skeleton, Stack, Table, Text, Title } from "@mantine/core";
import { IconChartBar } from "@tabler/icons-react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { api } from "../../api/client";
import type { BranchMonth, Page, TopSku } from "../../api/types";
import { fromCents, toCents } from "../../money";
import { EmptyState, ErrorState, formatMoney, PageHeader, StatTile, TableSkeleton, today } from "../../ui";
import { BriefingCard } from "../insights/BriefingCard";
import { useBranches } from "./BranchesPage";

const loading = <Skeleton height={36} width={96} radius="sm" />;
const COMPARE_COLUMNS = ["Branch", "Revenue", "Orders", "Avg basket", "vs last year", "Stockouts"];

/** The current month and the 5 before it, newest first, as YYYY-MM. */
function recentMonths(): { value: string; label: string }[] {
  const [year, month] = today().split("-").map(Number);
  return Array.from({ length: 6 }, (_, i) => {
    const d = new Date(year, month - 1 - i, 1);
    const value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    return { value, label: d.toLocaleDateString(undefined, { month: "long", year: "numeric" }) };
  });
}

function lastDay(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return `${month}-${String(new Date(year, number, 0).getDate()).padStart(2, "0")}`;
}

function growth(value: string | null) {
  if (value === null) return <Text c="dimmed">-</Text>;
  const pct = Number(value) * 100;
  return (
    <Text c={pct < 0 ? "red.7" : "green.7"} fw={500} className="num" span>
      {pct > 0 ? "+" : ""}
      {pct.toFixed(1)}%
    </Text>
  );
}

const ALL = "all";

export function HqDashboard() {
  const months = [...recentMonths(), { value: ALL, label: "All months" }];
  const [month, setMonth] = useState(months[0].value);
  const branches = useBranches();
  const total = branches.data?.length;
  const open = branches.data?.filter((b) => b.status === "OPEN").length;
  const compare = useQuery({
    queryKey: ["branch-compare", month],
    queryFn: () => api<Page<BranchMonth> & { month: string }>(`/analytics/reports/branches/compare?month=${month}`),
    placeholderData: keepPreviousData,
  });
  const rows = compare.data?.results;
  const revenue = rows && fromCents(rows.reduce((sum, r) => sum + (toCents(r.revenue) ?? 0), 0));
  const orders = rows?.reduce((sum, r) => sum + r.orders, 0);

  return (
    <Stack gap="xl">
      <PageHeader
        title="Company dashboard"
        description="How every branch is doing, in one place."
        actions={
          <Select
            aria-label="Month"
            w={180}
            data={months}
            value={month}
            allowDeselect={false}
            onChange={(m) => m && setMonth(m)}
          />
        }
      />
      <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="lg">
        <StatTile
          label="Open branches"
          value={branches.isLoading ? loading : (open ?? "-")}
          hint={
            branches.isError
              ? "Couldn't load branches"
              : total !== undefined
                ? `of ${total} branch${total === 1 ? "" : "es"}`
                : " "
          }
        />
        <StatTile
          label="Revenue"
          value={revenue !== undefined ? formatMoney(revenue) : compare.isLoading ? loading : "-"}
          hint={
            month === ALL
              ? "All months, up to yesterday"
              : month === months[0].value
                ? "This month, up to yesterday"
                : "Whole month"
          }
        />
        <StatTile label="Orders" value={orders ?? (compare.isLoading ? loading : "-")} hint="All branches" />
      </SimpleGrid>
      <Card>
        <Stack gap="md">
          <Title order={3}>Branches</Title>
          {compare.error && <ErrorState error={compare.error} onRetry={() => compare.refetch()} />}
          {rows?.length === 0 ? (
            <EmptyState icon={IconChartBar} title={month === ALL ? "No sales yet" : "No sales this month"}>
              Branch totals appear after the first night's day close.
            </EmptyState>
          ) : (
            <>
              <div style={{ height: 220 }} role="img" aria-label="Revenue by branch">
                {rows && (
                  <ResponsiveContainer>
                    <BarChart data={rows.map((r) => ({ name: r.name || r.branch_id, revenue: Number(r.revenue) }))}>
                      <CartesianGrid vertical={false} stroke="var(--app-hairline)" />
                      <XAxis
                        dataKey="name"
                        tick={{ fontSize: 12, fill: "var(--mantine-color-dimmed)" }}
                        stroke="var(--app-hairline)"
                      />
                      <YAxis
                        tickFormatter={(v: number) => `$${Math.round(v / 1000)}k`}
                        tick={{ fontSize: 12, fill: "var(--mantine-color-dimmed)" }}
                        stroke="none"
                      />
                      <Tooltip
                        formatter={(v: number) => [formatMoney(v.toFixed(2)), "Revenue"]}
                        cursor={{ fill: "var(--mantine-color-default-hover)" }}
                        contentStyle={{
                          background: "var(--app-surface)",
                          border: "1px solid var(--app-hairline)",
                          borderRadius: 8,
                          fontSize: 13,
                        }}
                      />
                      <Bar dataKey="revenue" fill="var(--mantine-color-accent-6)" radius={[4, 4, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                )}
              </div>
              <Table.ScrollContainer minWidth={640} type="native">
                <Table>
                  <Table.Thead className="table-head">
                    <Table.Tr>
                      {COMPARE_COLUMNS.map((c, i) => (
                        <Table.Th key={c} ta={i === 0 ? undefined : "right"}>
                          {c}
                        </Table.Th>
                      ))}
                    </Table.Tr>
                  </Table.Thead>
                  {compare.isLoading ? (
                    <TableSkeleton columns={COMPARE_COLUMNS.length} />
                  ) : (
                    <Table.Tbody>
                      {rows?.map((r) => (
                        <Table.Tr key={r.branch_id}>
                          <Table.Td>
                            <Group gap="xs" wrap="nowrap">
                              <Text size="sm" fw={600}>
                                {r.name || r.branch_id}
                              </Text>
                              <Text size="xs" c="dimmed">
                                {r.branch_id}
                              </Text>
                              {r.status === "PROVISIONAL" && (
                                <Badge size="xs" variant="light" color="gray">
                                  Provisional
                                </Badge>
                              )}
                            </Group>
                          </Table.Td>
                          <Table.Td className="num" ta="right" fw={600}>
                            {formatMoney(r.revenue)}
                          </Table.Td>
                          <Table.Td className="num" ta="right">
                            {r.orders}
                          </Table.Td>
                          <Table.Td className="num" ta="right">
                            {formatMoney(r.avg_basket)}
                          </Table.Td>
                          <Table.Td ta="right">{growth(r.growth_vs_last_year)}</Table.Td>
                          <Table.Td className="num" ta="right" c={r.stockout_days ? "orange.7" : "dimmed"}>
                            {r.stockout_days}
                          </Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  )}
                </Table>
              </Table.ScrollContainer>
              <Text size="xs" c="dimmed">
                "vs last year" needs the same month a year earlier; the demo history starts in May. Stockouts count
                product-days that closed at zero or below.
              </Text>
            </>
          )}
        </Stack>
      </Card>
      <Grid gutter="lg">
        <Grid.Col span={{ base: 12, md: 7 }}>
          <BriefingCard branchId="ALL" />
        </Grid.Col>
        <Grid.Col span={{ base: 12, md: 5 }}>
          <TopProducts month={month} />
        </Grid.Col>
      </Grid>
    </Stack>
  );
}

function TopProducts({ month }: { month: string }) {
  const top = useQuery({
    queryKey: ["top-skus", month],
    queryFn: () => {
      const range: Record<string, string> =
        month === ALL ? { all: "true" } : { from: `${month}-01`, to: lastDay(month) };
      const params = new URLSearchParams({ ...range, limit: "10" });
      return api<Page<TopSku>>(`/analytics/reports/top-skus?${params}`);
    },
    placeholderData: keepPreviousData,
  });

  return (
    <Card h="100%">
      <Stack gap="md">
        <Title order={3}>Best sellers</Title>
        {top.error ? (
          <ErrorState error={top.error} onRetry={() => top.refetch()} />
        ) : top.data?.count === 0 ? (
          <Text c="dimmed" size="sm">
            {month === ALL ? "No sales recorded yet." : "No sales recorded for this month yet."}
          </Text>
        ) : (
          <Table>
            <Table.Thead className="table-head">
              <Table.Tr>
                <Table.Th>Product</Table.Th>
                <Table.Th ta="right">Units</Table.Th>
                <Table.Th ta="right">Revenue</Table.Th>
              </Table.Tr>
            </Table.Thead>
            {top.isLoading ? (
              <TableSkeleton columns={3} rows={5} />
            ) : (
              <Table.Tbody>
                {top.data?.results.map((t) => (
                  <Table.Tr key={t.sku}>
                    <Table.Td>
                      <Text size="sm" fw={500}>
                        {t.name || t.sku}
                      </Text>
                      <Text size="xs" c="dimmed">
                        {t.category_name}
                      </Text>
                    </Table.Td>
                    <Table.Td className="num" ta="right">
                      {t.units}
                    </Table.Td>
                    <Table.Td className="num" ta="right" fw={600}>
                      {formatMoney(t.revenue)}
                    </Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            )}
          </Table>
        )}
      </Stack>
    </Card>
  );
}
