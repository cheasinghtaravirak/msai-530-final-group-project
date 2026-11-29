import {
  Alert,
  Anchor,
  Badge,
  Button,
  Card,
  Group,
  Modal,
  NumberInput,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconBuildingStore, IconChevronDown, IconChevronRight, IconTruckDelivery } from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api, ApiError } from "../../api/client";
import type { Explanation, Page, Recommendation } from "../../api/types";
import { useBranch } from "../../auth/BranchContext";
import { EmptyState, ErrorState, PageHeader, TableSkeleton } from "../../ui";

const COLUMNS = ["", "Product", "Suggested", "Based on", ""];
type Outcome = "APPROVED" | "EDITED" | "REJECTED";

export function usePendingRecommendations(branchId: string) {
  return useQuery({
    queryKey: ["recommendations", branchId],
    queryFn: () =>
      api<Page<Recommendation>>(`/analytics/recommendations?${new URLSearchParams({ branch_id: branchId })}`),
    select: (page) => [...page.results].sort((a, b) => b.suggested_qty - a.suggested_qty),
  });
}

export function ReorderPage() {
  const { branchId } = useBranch();
  if (!branchId) {
    return (
      <Stack gap="xl">
        <PageHeader title="Reorder suggestions" />
        <Card>
          <EmptyState icon={IconBuildingStore} title="No branch to show">
            Reorder suggestions are for branch managers. Your account manages no branch.
          </EmptyState>
        </Card>
      </Stack>
    );
  }
  return <BranchReorders key={branchId} branchId={branchId} />;
}

function BranchReorders({ branchId }: { branchId: string }) {
  const recs = usePendingRecommendations(branchId);
  const [open, setOpen] = useState<string | null>(null);
  const [deciding, setDeciding] = useState<{ rec: Recommendation; outcome: Outcome } | null>(null);
  const decide = useDecision(branchId);

  return (
    <Stack gap="xl">
      <PageHeader
        title="Reorder suggestions"
        description={`What ${branchId} should order, worked out each night from the forecast, stock on hand and supplier lead times. Approving sends the order to Inventory.`}
      />
      {recs.error && <ErrorState error={recs.error} onRetry={() => recs.refetch()} />}
      {recs.data?.length === 0 ? (
        <Card>
          <EmptyState icon={IconTruckDelivery} title="Nothing to reorder">
            Stock on hand covers the forecast for every product. New suggestions arrive each night.
          </EmptyState>
        </Card>
      ) : (
        <Card padding={0}>
          <Table.ScrollContainer minWidth={720} type="native">
            <Table>
              <Table.Thead className="table-head">
                <Table.Tr>
                  {COLUMNS.map((c, i) => (
                    <Table.Th key={i} ta={c === "Suggested" ? "right" : undefined}>
                      {c}
                    </Table.Th>
                  ))}
                </Table.Tr>
              </Table.Thead>
              {recs.isLoading ? (
                <TableSkeleton columns={COLUMNS.length} />
              ) : (
                <Table.Tbody>
                  {recs.data?.map((r) => {
                    const expanded = open === r.recommendation_id;
                    const busy = decide.isPending && decide.variables?.rec.recommendation_id === r.recommendation_id;
                    return (
                      <Fragment key={r.recommendation_id}>
                        <Table.Tr>
                          <Table.Td w={1}>
                            <Button
                              size="xs"
                              variant="subtle"
                              color="gray"
                              aria-expanded={expanded}
                              leftSection={expanded ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                              onClick={() => setOpen(expanded ? null : r.recommendation_id)}
                            >
                              Why?
                            </Button>
                          </Table.Td>
                          <Table.Td>
                            <Text size="sm" fw={600}>
                              {r.name || r.sku}
                            </Text>
                            <Anchor component={Link} to={`/branch/forecast?sku=${encodeURIComponent(r.sku)}`} size="xs">
                              {r.sku} forecast
                            </Anchor>
                          </Table.Td>
                          <Table.Td className="num" ta="right" fw={600}>
                            {r.suggested_qty}
                          </Table.Td>
                          <Table.Td>
                            {r.fallback ? (
                              <Badge color="yellow" variant="light">
                                28-day average
                              </Badge>
                            ) : (
                              <Badge color="gray" variant="light">
                                Forecast
                              </Badge>
                            )}
                          </Table.Td>
                          <Table.Td ta="right">
                            <Group gap={4} justify="flex-end" wrap="nowrap">
                              <Button
                                size="xs"
                                loading={busy}
                                onClick={() => decide.mutate({ rec: r, outcome: "APPROVED" })}
                              >
                                Approve
                              </Button>
                              <Button
                                size="xs"
                                variant="light"
                                disabled={busy}
                                onClick={() => setDeciding({ rec: r, outcome: "EDITED" })}
                              >
                                Edit
                              </Button>
                              <Button
                                size="xs"
                                variant="subtle"
                                color="red"
                                disabled={busy}
                                onClick={() => setDeciding({ rec: r, outcome: "REJECTED" })}
                              >
                                Reject
                              </Button>
                            </Group>
                          </Table.Td>
                        </Table.Tr>
                        {expanded && (
                          <Table.Tr>
                            <Table.Td colSpan={COLUMNS.length} bg="var(--mantine-color-default-hover)">
                              <Why rec={r} />
                            </Table.Td>
                          </Table.Tr>
                        )}
                      </Fragment>
                    );
                  })}
                </Table.Tbody>
              )}
            </Table>
          </Table.ScrollContainer>
        </Card>
      )}
      <Modal
        opened={deciding !== null}
        onClose={() => setDeciding(null)}
        title={
          <Text fw={600}>
            {deciding?.outcome === "EDITED" ? "Change quantity for" : "Reject"}{" "}
            {deciding?.rec.name || deciding?.rec.sku}
          </Text>
        }
      >
        {deciding && (
          <DecisionForm
            {...deciding}
            pending={decide.isPending}
            error={decide.error}
            onSubmit={(finalQty, note) =>
              decide.mutate({ ...deciding, finalQty, note }, { onSuccess: () => setDeciding(null) })
            }
          />
        )}
      </Modal>
    </Stack>
  );
}

function Why({ rec }: { rec: Recommendation }) {
  // POST because a missing explanation is generated on the first ask; later asks return the stored one.
  const why = useQuery({
    queryKey: ["explanation", rec.recommendation_id],
    queryFn: () => api<Explanation>(`/analytics/recommendations/${rec.recommendation_id}/explain`, { method: "POST" }),
    staleTime: Infinity,
  });
  if (why.isLoading) {
    return (
      <Stack gap={6} py={4}>
        <Skeleton height={12} width="90%" />
        <Skeleton height={12} width="70%" />
        <Text size="xs" c="dimmed">
          Writing the explanation. This can take up to a minute the first time.
        </Text>
      </Stack>
    );
  }
  if (why.error) return <ErrorState error={why.error} onRetry={() => why.refetch()} />;
  return (
    <Stack gap={6} py={4} className="measure">
      <Text size="sm">{why.data?.text}</Text>
      <Group gap="xs">
        <Badge size="xs" variant="light" color={why.data?.status === "OK" ? "accent" : "gray"}>
          {why.data?.status === "OK" ? `Written by ${why.data.model}` : "Automatic summary"}
        </Badge>
        <Text size="xs" c="dimmed" className="num">
          {rec.reason}
        </Text>
      </Group>
    </Stack>
  );
}

interface DecisionVars {
  rec: Recommendation;
  outcome: Outcome;
  finalQty?: number;
  note?: string;
}

function useDecision(branchId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ rec, outcome, finalQty, note }: DecisionVars) =>
      api(`/analytics/recommendations/${rec.recommendation_id}/decision`, {
        method: "POST",
        json: { outcome, note: note ?? "", ...(outcome === "EDITED" ? { final_qty: finalQty } : {}) },
      }),
    onSuccess: (_, { rec, outcome, finalQty }) => {
      const name = rec.name || rec.sku;
      notifications.show({
        color: outcome === "REJECTED" ? "gray" : "green",
        message:
          outcome === "REJECTED"
            ? `Rejected the suggestion for ${name}`
            : `Ordered ${outcome === "EDITED" ? finalQty : rec.suggested_qty} × ${name}. Inventory will create the purchase order.`,
      });
    },
    onError: (e, { outcome }) => {
      // The modal shows its own errors; the inline Approve button needs a toast. 409 means someone else decided.
      if (outcome === "APPROVED" || (e instanceof ApiError && e.status === 409)) {
        notifications.show({ color: "red", message: e.message });
      }
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["recommendations", branchId] }),
  });
}

function DecisionForm({
  rec,
  outcome,
  pending,
  error,
  onSubmit,
}: {
  rec: Recommendation;
  outcome: Outcome;
  pending: boolean;
  error: Error | null;
  onSubmit: (finalQty: number | undefined, note: string) => void;
}) {
  const [qty, setQty] = useState<number | string>(rec.suggested_qty);
  const [note, setNote] = useState("");
  const editing = outcome === "EDITED";
  const valid = !editing || (typeof qty === "number" && Number.isInteger(qty) && qty >= 1 && qty !== rec.suggested_qty);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (valid) onSubmit(editing ? (qty as number) : undefined, note.trim());
  }

  return (
    <form onSubmit={submit}>
      <Stack>
        {error && <Alert color="red">{error.message}</Alert>}
        <Text size="sm" c="dimmed">
          Suggested {rec.suggested_qty} units: {rec.reason}.
        </Text>
        {editing && (
          <NumberInput label="Quantity to order" required min={1} allowDecimal={false} value={qty} onChange={setQty} />
        )}
        <TextInput
          label="Note"
          placeholder={editing ? "Promo ends Friday" : "Supplier out of stock"}
          value={note}
          onChange={(e) => setNote(e.currentTarget.value)}
        />
        <Button type="submit" color={editing ? undefined : "red"} loading={pending} disabled={!valid} mt="xs">
          {editing ? "Order this quantity" : "Reject suggestion"}
        </Button>
      </Stack>
    </form>
  );
}
