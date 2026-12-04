import { Badge, Card, Group, List, Skeleton, Stack, Text, Title } from "@mantine/core";
import { IconFileText } from "@tabler/icons-react";
import { useQuery } from "@tanstack/react-query";

import { api, ApiError } from "../../api/client";
import type { Briefing } from "../../api/types";
import { EmptyState, ErrorState, today } from "../../ui";

/** The morning briefing J7 writes each night. `branchId` "ALL" is the company briefing (HQ only). */
export function BriefingCard({ branchId }: { branchId: string }) {
  const date = today();
  const briefing = useQuery({
    queryKey: ["briefing", branchId, date],
    queryFn: () => api<Briefing>(`/analytics/briefings?${new URLSearchParams({ branch_id: branchId, date })}`),
    retry: (count, e) => !(e instanceof ApiError && e.status === 404) && count < 1,
  });
  const b = briefing.data;
  const output = b?.output;
  const missing = (briefing.error instanceof ApiError && briefing.error.status === 404) || (!!b && !output);

  return (
    <Card h="100%">
      <Stack gap="md">
        <Group justify="space-between" wrap="nowrap">
          <Title order={3}>Morning briefing</Title>
          {b && output && (
            <Badge variant="light" color={b.status === "OK" ? "accent" : "gray"}>
              {b.status === "OK" ? `Written by ${b.model}` : "Automatic summary"}
            </Badge>
          )}
        </Group>
        {briefing.isLoading ? (
          <Stack gap="xs">
            <Skeleton height={16} width="80%" />
            <Skeleton height={12} />
            <Skeleton height={12} width="90%" />
          </Stack>
        ) : missing ? (
          <EmptyState icon={IconFileText} title="No briefing yet today">
            It is written each night at 00:30. HQ can run the briefing job now from Scheduled jobs.
          </EmptyState>
        ) : briefing.error ? (
          <ErrorState error={briefing.error} onRetry={() => briefing.refetch()} />
        ) : (
          output && (
            <>
              <Text fw={600}>{output.headline}</Text>
              <List size="sm" spacing={4}>
                {output.highlights.map((h) => (
                  <List.Item key={h}>{h}</List.Item>
                ))}
              </List>
              <Section title="Risks" items={output.risks} color="orange.7" />
              <Section title="Suggested actions" items={output.actions} />
            </>
          )
        )}
      </Stack>
    </Card>
  );
}

function Section({ title, items, color }: { title: string; items: string[]; color?: string }) {
  if (items.length === 0) return null;
  return (
    <div>
      <Text size="sm" fw={600} c={color}>
        {title}
      </Text>
      <List size="sm" spacing={4} mt={4}>
        {items.map((i) => (
          <List.Item key={i}>{i}</List.Item>
        ))}
      </List>
    </div>
  );
}
