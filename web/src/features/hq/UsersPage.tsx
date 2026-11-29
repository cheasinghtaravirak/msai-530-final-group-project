import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Modal,
  PasswordInput,
  Select,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import { IconPlus, IconSearch, IconUsers, IconX } from "@tabler/icons-react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { api } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { EmptyState, ErrorState, humanize, PageHeader, TableSkeleton } from "../../ui";
import { useBranches } from "./BranchesPage";

type RoleCode = "HQ_ADMIN" | "BRANCH_MANAGER" | "CASHIER";

interface Grant {
  grant_id: string;
  role_code: RoleCode;
  branch_id: string | null;
  granted_at: string;
}

interface User {
  user_id: string;
  email: string;
  full_name: string;
  status: "ACTIVE" | "DISABLED";
  roles: Grant[];
  created_at: string;
}

const COLUMNS = ["Name", "Roles", "Status", ""];
const ROLE_OPTIONS: { value: RoleCode; label: string }[] = [
  { value: "CASHIER", label: "Cashier" },
  { value: "BRANCH_MANAGER", label: "Branch manager" },
  { value: "HQ_ADMIN", label: "Head office admin" },
];
const roleLabel = (g: Grant) =>
  `${ROLE_OPTIONS.find((o) => o.value === g.role_code)?.label ?? humanize(g.role_code)}${g.branch_id ? ` · ${g.branch_id}` : ""}`;

/** One modal at a time: what it is for, and for whom. */
type Dialog =
  | { kind: "new" }
  | { kind: "role"; user: User }
  | { kind: "revoke"; user: User; grant: Grant }
  | { kind: "disable"; user: User };

function useInvalidateUsers() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: ["users"] });
}

export function UsersPage() {
  const { user: me } = useAuth();
  const [search, setSearch] = useState("");
  const [q] = useDebouncedValue(search.trim(), 300);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const close = () => setDialog(null);
  const invalidate = useInvalidateUsers();
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["users", q],
    queryFn: () => api<{ results: User[]; count: number }>(`/admin/users?${new URLSearchParams({ q })}`),
    placeholderData: keepPreviousData,
  });
  const enable = useMutation({
    mutationFn: (u: User) => api<User>(`/admin/users/${u.user_id}`, { method: "PATCH", json: { status: "ACTIVE" } }),
    onSuccess: (u) => {
      notifications.show({ color: "green", message: `${u.full_name} can sign in again` });
      invalidate();
    },
    onError: (e) => notifications.show({ color: "red", message: e.message }),
  });

  return (
    <Stack gap="xl">
      <PageHeader
        title="Users"
        description="Staff accounts and what each person may do, at which branch."
        actions={
          <Button leftSection={<IconPlus size={16} stroke={2} />} onClick={() => setDialog({ kind: "new" })}>
            New user
          </Button>
        }
      />
      <TextInput
        aria-label="Search users"
        placeholder="Search by name or email"
        leftSection={<IconSearch size={16} />}
        maw={360}
        value={search}
        onChange={(e) => setSearch(e.currentTarget.value)}
      />
      {error && <ErrorState error={error} onRetry={() => refetch()} />}
      {data?.count === 0 ? (
        <Card>
          <EmptyState icon={IconUsers} title={q ? "No matching users" : "No users yet"}>
            {q ? "Nobody's name or email contains that text." : "Users you create with New user appear here."}
          </EmptyState>
        </Card>
      ) : (
        <Card padding={0}>
          <Table.ScrollContainer minWidth={640} type="native">
            <Table highlightOnHover>
              <Table.Thead className="table-head">
                <Table.Tr>
                  {COLUMNS.map((c, i) => (
                    <Table.Th key={i}>{c}</Table.Th>
                  ))}
                </Table.Tr>
              </Table.Thead>
              {isLoading ? (
                <TableSkeleton columns={COLUMNS.length} />
              ) : (
                <Table.Tbody>
                  {data?.results.map((u) => {
                    const self = u.user_id === me?.user_id;
                    return (
                      <Table.Tr key={u.user_id}>
                        <Table.Td>
                          <Text size="sm" fw={600}>
                            {u.full_name}
                            {self && (
                              <Text span c="dimmed" size="xs">
                                {" "}
                                (you)
                              </Text>
                            )}
                          </Text>
                          <Text size="xs" c="dimmed">
                            {u.email}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Group gap={6}>
                            {u.roles.length === 0 && (
                              <Text size="sm" c="dimmed">
                                No roles: can't use the app
                              </Text>
                            )}
                            {u.roles.map((g) => (
                              <Badge
                                key={g.grant_id}
                                variant="light"
                                color={g.role_code === "HQ_ADMIN" ? "violet" : "accent"}
                                rightSection={
                                  !(self && g.role_code === "HQ_ADMIN") && (
                                    <ActionIcon
                                      size="xs"
                                      variant="transparent"
                                      color="gray"
                                      aria-label={`Remove ${roleLabel(g)} from ${u.full_name}`}
                                      onClick={() => setDialog({ kind: "revoke", user: u, grant: g })}
                                    >
                                      <IconX size={12} />
                                    </ActionIcon>
                                  )
                                }
                              >
                                {roleLabel(g)}
                              </Badge>
                            ))}
                          </Group>
                        </Table.Td>
                        <Table.Td>
                          <Badge color={u.status === "ACTIVE" ? "green" : "gray"}>{humanize(u.status)}</Badge>
                        </Table.Td>
                        <Table.Td ta="right">
                          <Group gap={4} justify="flex-end" wrap="nowrap">
                            <Button size="xs" variant="subtle" onClick={() => setDialog({ kind: "role", user: u })}>
                              Add role
                            </Button>
                            {u.status === "ACTIVE" ? (
                              !self && (
                                <Button
                                  size="xs"
                                  variant="subtle"
                                  color="red"
                                  onClick={() => setDialog({ kind: "disable", user: u })}
                                >
                                  Disable
                                </Button>
                              )
                            ) : (
                              <Button
                                size="xs"
                                variant="subtle"
                                loading={enable.isPending && enable.variables?.user_id === u.user_id}
                                onClick={() => enable.mutate(u)}
                              >
                                Enable
                              </Button>
                            )}
                          </Group>
                        </Table.Td>
                      </Table.Tr>
                    );
                  })}
                </Table.Tbody>
              )}
            </Table>
          </Table.ScrollContainer>
        </Card>
      )}
      <Modal opened={dialog?.kind === "new"} onClose={close} title={<Text fw={600}>New user</Text>}>
        <NewUserForm onDone={close} />
      </Modal>
      <Modal
        opened={dialog?.kind === "role"}
        onClose={close}
        title={<Text fw={600}>Add a role{dialog?.kind === "role" && ` for ${dialog.user.full_name}`}</Text>}
      >
        {dialog?.kind === "role" && <AddRoleForm user={dialog.user} onDone={close} />}
      </Modal>
      <Modal opened={dialog?.kind === "revoke"} onClose={close} title={<Text fw={600}>Remove role</Text>}>
        {dialog?.kind === "revoke" && <RevokeConfirm user={dialog.user} grant={dialog.grant} onDone={close} />}
      </Modal>
      <Modal opened={dialog?.kind === "disable"} onClose={close} title={<Text fw={600}>Disable user</Text>}>
        {dialog?.kind === "disable" && <DisableConfirm user={dialog.user} onDone={close} />}
      </Modal>
    </Stack>
  );
}

function NewUserForm({ onDone }: { onDone: () => void }) {
  const invalidate = useInvalidateUsers();
  const [form, setForm] = useState({ email: "", full_name: "", password: "" });
  const create = useMutation({
    mutationFn: () => api<User>("/admin/users", { method: "POST", json: form }),
    onSuccess: (u) => {
      notifications.show({ color: "green", message: `${u.full_name} created. Add a role so they can use the app.` });
      invalidate();
      onDone();
    },
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    create.mutate();
  }

  return (
    <form onSubmit={onSubmit}>
      <Stack>
        {create.error && <Alert color="red">{create.error.message}</Alert>}
        <TextInput
          label="Full name"
          required
          value={form.full_name}
          onChange={(e) => setForm({ ...form, full_name: e.currentTarget.value })}
        />
        <TextInput
          label="Email"
          type="email"
          required
          value={form.email}
          onChange={(e) => setForm({ ...form, email: e.currentTarget.value })}
        />
        <PasswordInput
          label="Password"
          description="At least 8 characters. Give it to the person yourself."
          required
          minLength={8}
          autoComplete="new-password"
          value={form.password}
          onChange={(e) => setForm({ ...form, password: e.currentTarget.value })}
        />
        <Button type="submit" loading={create.isPending} mt="xs">
          Create user
        </Button>
      </Stack>
    </form>
  );
}

function AddRoleForm({ user, onDone }: { user: User; onDone: () => void }) {
  const invalidate = useInvalidateUsers();
  const branches = useBranches();
  const openBranches = (branches.data ?? [])
    .filter((b) => b.status === "OPEN")
    .map((b) => ({ value: b.branch_id, label: `${b.branch_id} ${b.name}` }));
  const [role, setRole] = useState<RoleCode>("CASHIER");
  const [branchId, setBranchId] = useState<string | null>(null);
  const needsBranch = role !== "HQ_ADMIN";
  const grant = useMutation({
    mutationFn: () =>
      api<Grant>(`/admin/users/${user.user_id}/roles`, {
        method: "POST",
        json: { role_code: role, branch_id: needsBranch ? branchId : null },
      }),
    onSuccess: (g) => {
      notifications.show({ color: "green", message: `${user.full_name} is now ${roleLabel(g)}` });
      invalidate();
      onDone();
    },
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!needsBranch || branchId) grant.mutate();
  }

  return (
    <form onSubmit={onSubmit}>
      <Stack>
        {grant.error && <Alert color="red">{grant.error.message}</Alert>}
        <Select
          label="Role"
          data={ROLE_OPTIONS}
          value={role}
          allowDeselect={false}
          onChange={(v) => v && setRole(v as RoleCode)}
        />
        {needsBranch ? (
          <Select
            label="Branch"
            placeholder={branches.isLoading ? "Loading branches…" : "Pick an open branch"}
            data={openBranches}
            value={branchId}
            searchable
            required
            onChange={setBranchId}
          />
        ) : (
          <Text size="sm" c="dimmed">
            Head office admins see and change every branch.
          </Text>
        )}
        <Button type="submit" loading={grant.isPending} disabled={needsBranch && !branchId} mt="xs">
          Add role
        </Button>
      </Stack>
    </form>
  );
}

const SIGN_IN_NOTE = "Anyone already signed in keeps that access until their sign-in runs out, up to 8 hours later.";

function RevokeConfirm({ user, grant, onDone }: { user: User; grant: Grant; onDone: () => void }) {
  const invalidate = useInvalidateUsers();
  const revoke = useMutation({
    mutationFn: () => api(`/admin/users/${user.user_id}/roles/${grant.grant_id}`, { method: "DELETE" }),
    onSuccess: () => {
      notifications.show({ color: "green", message: `Removed ${roleLabel(grant)} from ${user.full_name}` });
      invalidate();
      onDone();
    },
  });

  return (
    <Stack>
      {revoke.error && <Alert color="red">{revoke.error.message}</Alert>}
      <Text>
        Remove {roleLabel(grant)} from {user.full_name}? {SIGN_IN_NOTE}
      </Text>
      <Group justify="flex-end" gap="xs">
        <Button variant="default" onClick={onDone}>
          Cancel
        </Button>
        <Button color="red" loading={revoke.isPending} onClick={() => revoke.mutate()}>
          Remove role
        </Button>
      </Group>
    </Stack>
  );
}

function DisableConfirm({ user, onDone }: { user: User; onDone: () => void }) {
  const invalidate = useInvalidateUsers();
  const disable = useMutation({
    mutationFn: () => api<User>(`/admin/users/${user.user_id}`, { method: "PATCH", json: { status: "DISABLED" } }),
    onSuccess: () => {
      notifications.show({ color: "green", message: `${user.full_name} can no longer sign in` });
      invalidate();
      onDone();
    },
  });

  return (
    <Stack>
      {disable.error && <Alert color="red">{disable.error.message}</Alert>}
      <Text>
        Disable {user.full_name}? They can't sign in again until you enable them. Their roles are kept. {SIGN_IN_NOTE}
      </Text>
      <Group justify="flex-end" gap="xs">
        <Button variant="default" onClick={onDone}>
          Cancel
        </Button>
        <Button color="red" loading={disable.isPending} onClick={() => disable.mutate()}>
          Disable user
        </Button>
      </Group>
    </Stack>
  );
}
