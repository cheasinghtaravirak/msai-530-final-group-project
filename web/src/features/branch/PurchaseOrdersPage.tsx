import {
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Modal,
  NumberInput,
  Pagination,
  SegmentedControl,
  Stack,
  Table,
  Text,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconBuildingStore, IconClipboardList } from "@tabler/icons-react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api, outcomeUnknown } from "../../api/client";
import type { Page, PurchaseOrder } from "../../api/types";
import { useBranch } from "../../auth/BranchContext";
import { EmptyState, ErrorState, formatDateTime, humanize, PageHeader, TableSkeleton } from "../../ui";

const PAGE_SIZE = 50;
const COLUMNS = ["Ordered", "Products", "Received", "Status", ""];
const FILTERS = ["ALL", "OPEN", "PARTIAL", "RECEIVED"].map((v) => ({ value: v, label: humanize(v) }));
const STATUS_COLOR: Record<PurchaseOrder["status"], string> = {
  OPEN: "accent",
  PARTIAL: "yellow",
  RECEIVED: "green",
  CANCELLED: "gray",
};

const receivable = (po: PurchaseOrder) => po.status === "OPEN" || po.status === "PARTIAL";
const remaining = (line: PurchaseOrder["lines"][number]) => line.qty_ordered - line.qty_received;

export function PurchaseOrdersPage() {
  const { branchId } = useBranch();
  if (!branchId) {
    return (
      <Stack gap="xl">
        <PageHeader title="Purchase orders" />
        <Card>
          <EmptyState icon={IconBuildingStore} title="No branch to show">
            Purchase orders are for branch managers. Your account manages no branch.
          </EmptyState>
        </Card>
      </Stack>
    );
  }
  return <BranchPurchaseOrders key={branchId} branchId={branchId} />;
}

function BranchPurchaseOrders({ branchId }: { branchId: string }) {
  const [filter, setFilter] = useState("ALL");
  const [page, setPage] = useState(1);
  const [receiving, setReceiving] = useState<PurchaseOrder | null>(null);
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["purchase-orders", branchId, { filter, page }],
    queryFn: () => {
      const query = new URLSearchParams({ branch_id: branchId, page: String(page), page_size: String(PAGE_SIZE) });
      if (filter !== "ALL") query.set("status", filter);
      return api<Page<PurchaseOrder>>(`/inventory/purchase-orders?${query}`);
    },
    placeholderData: keepPreviousData,
    refetchInterval: 5000, // approved suggestions arrive through Kafka, a moment after the click
  });
  const pages = Math.ceil((data?.count ?? 0) / PAGE_SIZE);

  return (
    <Stack gap="xl">
      <PageHeader
        title="Purchase orders"
        description={`Orders ${branchId} has placed. Approving a reorder suggestion creates one; receive the goods here when they arrive.`}
      />
      <SegmentedControl
        aria-label="Show"
        data={FILTERS}
        value={filter}
        w="fit-content"
        onChange={(v) => {
          setFilter(v);
          setPage(1);
        }}
      />
      {error && <ErrorState error={error} onRetry={() => refetch()} />}
      {data?.count === 0 ? (
        <Card>
          <EmptyState icon={IconClipboardList} title="No purchase orders">
            {filter === "ALL"
              ? "Approve a reorder suggestion and its purchase order appears here within a few seconds."
              : "No purchase orders with this status."}
          </EmptyState>
        </Card>
      ) : (
        <Card padding={0}>
          <Table.ScrollContainer minWidth={640} type="native">
            <Table>
              <Table.Thead className="table-head">
                <Table.Tr>
                  {COLUMNS.map((c, i) => (
                    <Table.Th key={i} ta={c === "Received" ? "right" : undefined}>
                      {c}
                    </Table.Th>
                  ))}
                </Table.Tr>
              </Table.Thead>
              {isLoading ? (
                <TableSkeleton columns={COLUMNS.length} />
              ) : (
                <Table.Tbody>
                  {data?.results.map((po) => (
                    <Table.Tr key={po.po_id}>
                      <Table.Td className="num">
                        <Text size="sm">{formatDateTime(po.created_at)}</Text>
                        <Text size="xs" c="dimmed">
                          #{po.po_id.slice(0, 8)}
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        {po.lines.map((l) => (
                          <Text key={l.sku} size="sm">
                            {l.name || l.sku}{" "}
                            <Text span c="dimmed" size="xs">
                              {l.sku}
                            </Text>
                          </Text>
                        ))}
                      </Table.Td>
                      <Table.Td ta="right" className="num">
                        {po.lines.map((l) => (
                          <Text key={l.sku} size="sm" fw={600}>
                            {l.qty_received} / {l.qty_ordered}
                          </Text>
                        ))}
                      </Table.Td>
                      <Table.Td>
                        <Badge color={STATUS_COLOR[po.status]} variant="light">
                          {humanize(po.status)}
                        </Badge>
                      </Table.Td>
                      <Table.Td ta="right">
                        {receivable(po) && (
                          <Button size="xs" variant="light" onClick={() => setReceiving(po)}>
                            Receive
                          </Button>
                        )}
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              )}
            </Table>
          </Table.ScrollContainer>
        </Card>
      )}
      {pages > 1 && <Pagination total={pages} value={page} onChange={setPage} />}
      <Modal
        opened={receiving !== null}
        onClose={() => setReceiving(null)}
        title={<Text fw={600}>Receive #{receiving?.po_id.slice(0, 8)}</Text>}
      >
        {receiving && <ReceiveForm branchId={branchId} po={receiving} onDone={() => setReceiving(null)} />}
      </Modal>
    </Stack>
  );
}

function ReceiveForm({ branchId, po, onDone }: { branchId: string; po: PurchaseOrder; onDone: () => void }) {
  const queryClient = useQueryClient();
  const open = po.lines.filter((l) => remaining(l) > 0);
  const [qty, setQty] = useState<Record<string, number | string>>(() =>
    Object.fromEntries(open.map((l) => [l.sku, remaining(l)])),
  );
  const [receiptId] = useState(() => crypto.randomUUID());
  const lines = open
    .map((l) => ({ sku: l.sku, qty: qty[l.sku] }))
    .filter((l): l is { sku: string; qty: number } => typeof l.qty === "number" && l.qty > 0);
  const valid =
    lines.length > 0 &&
    lines.every((l) => Number.isInteger(l.qty) && l.qty <= remaining(open.find((o) => o.sku === l.sku)!));

  const receive = useMutation({
    mutationFn: () =>
      api("/inventory/receipts", {
        method: "POST",
        json: { receipt_id: receiptId, po_id: po.po_id, branch_id: branchId, lines },
      }),
    onSuccess: () => {
      const units = lines.reduce((sum, l) => sum + l.qty, 0);
      notifications.show({ color: "green", message: `Received ${units} units. Stock on hand is updated.` });
      for (const key of ["purchase-orders", "stock", "stock-count", "movements"]) {
        queryClient.invalidateQueries({ queryKey: [key, branchId] });
      }
      onDone();
    },
  });
  const unsure = receive.isError && outcomeUnknown(receive.error);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (valid) receive.mutate();
  }

  return (
    <form onSubmit={onSubmit}>
      <Stack>
        {receive.error &&
          (unsure ? (
            <Alert color="yellow" title="Not sure the receipt was saved">
              {receive.error.message}. Save again to retry. The goods will not be received twice.
            </Alert>
          ) : (
            <Alert color="red">{receive.error.message}</Alert>
          ))}
        <Text size="sm" c="dimmed">
          Enter what arrived. Leave a line at 0 if it hasn't come yet; the order stays open for the rest.
        </Text>
        {open.map((l) => (
          <Group key={l.sku} justify="space-between" wrap="nowrap" align="flex-end">
            <div>
              <Text size="sm" fw={500}>
                {l.name || l.sku}
              </Text>
              <Text size="xs" c="dimmed">
                {remaining(l)} of {l.qty_ordered} still to come
              </Text>
            </div>
            <NumberInput
              aria-label={`Quantity received for ${l.sku}`}
              w={110}
              min={0}
              max={remaining(l)}
              allowDecimal={false}
              disabled={unsure}
              value={qty[l.sku]}
              onChange={(v) => setQty((q) => ({ ...q, [l.sku]: v }))}
            />
          </Group>
        ))}
        <Button type="submit" loading={receive.isPending} disabled={!valid} mt="xs">
          Receive goods
        </Button>
      </Stack>
    </form>
  );
}
