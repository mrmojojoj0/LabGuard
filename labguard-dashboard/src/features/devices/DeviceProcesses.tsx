import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Info,
  ListTree,
  Loader2,
  Lock,
  Power,
  RefreshCw,
  Search,
  Shield,
  X,
  Zap,
} from "lucide-react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { devicesApi } from "./api";
import type { DeviceProcessEntry } from "../../lib/types";

function formatBytes(bytes: number | null): string {
  if (bytes === null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = -1;
  do { value /= 1024; unit += 1; } while (value >= 1024 && unit < units.length - 1);
  return `${value.toFixed(1)} ${units[unit]}`;
}

function processResultMessage(code: string | null): string {
  const messages: Record<string, string> = {
    terminated: "Process termination completed.",
    killed: "Force kill completed.",
    process_not_found: "That process has already exited.",
    pid_reused: "The PID now belongs to a different process. Nothing was terminated.",
    access_denied: "Windows denied access to that process.",
    invalid_process_identity: "That process is protected from termination.",
    protected_process: "Windows system processes are protected from termination.",
    terminate_timeout: "The process did not exit before the timeout.",
    kill_timeout: "The process did not exit before the timeout.",
    operation_failed: "Windows could not complete the process operation.",
    process_list_truncated: "Process list reached its 1,000 entry limit.",
    process_list_failed: "The endpoint could not collect the process list.",
    agent_unavailable: "The endpoint disconnected before it handled the request.",
    request_expired: "The request expired before the endpoint completed it.",
    invalid_process_list: "The endpoint returned an invalid process list.",
  };
  return code ? messages[code] ?? `Process operation returned ${code}.` : "Process request completed.";
}

function displayProcessName(name: string) {
  return name
    .replace(/(?:&nbsp;|&#160;|&#x0*a0;|\u00a0)/gi, " ")
    .trim() || "(unknown)";
}

type ConfirmState =
  | { type: "single"; operation: "TERMINATE" | "KILL"; process: DeviceProcessEntry }
  | { type: "group"; processes: DeviceProcessEntry[] };

type GroupProgress = { active: boolean; total: number; completed: number; succeeded: number };

// function barColor(percent: number) {
//   if (percent >= 90) return "bg-[var(--color-danger)]";
//   if (percent >= 80) return "bg-[var(--color-warning)]";
//   return "bg-[var(--color-primary)]";
// }

// function MiniBar({ percent, label }: { percent: number; label: string }) {
//   const clamped = Math.min(100, Math.max(0, percent));
//   return (
//     <span
//       className="mt-1 block h-1 w-16 overflow-hidden rounded-full bg-[var(--color-border)]"
//       role="progressbar"
//       aria-label={label}
//       aria-valuenow={Math.round(clamped)}
//       aria-valuemin={0}
//       aria-valuemax={100}
//     >
//       <span
//         className={`block h-full rounded-full motion-safe:transition-[width] ${barColor(clamped)}`}
//         style={{ width: `${clamped}%` }}
//       />
//     </span>
//   );
// }

export function DeviceProcesses({ deviceId, totalMemoryBytes }: { deviceId: string; totalMemoryBytes?: number }) {
  const toast = useToast();
  const [listRequestId, setListRequestId] = useState<string | null>(null);
  const [actionRequestId, setActionRequestId] = useState<string | null>(null);
  const [sortBy, setSortBy] = useState<"name" | "pid" | "cpu" | "memory" | "username" | "executable">("name");
  const [descending, setDescending] = useState(false);
  const [groupSimilar, setGroupSimilar] = useState(true);
  const [hideSystemProcesses, setHideSystemProcesses] = useState(true);
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(() => new Set());
  const [search, setSearch] = useState("");
  const [confirm, setConfirm] = useState<ConfirmState | null>(null);
  const [copiedPath, setCopiedPath] = useState<string | null>(null);
  const [groupProgress, setGroupProgress] = useState<GroupProgress>({
    active: false, total: 0, completed: 0, succeeded: 0,
  });
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  const groupQueue = useRef<DeviceProcessEntry[]>([]);
  const groupKillState = useRef<GroupProgress>({ active: false, total: 0, completed: 0, succeeded: 0 });
  const handledActionId = useRef<string | null>(null);
  const autoRequestedFor = useRef<string | null>(null);
  const listMutation = useMutation({
    mutationFn: () => devicesApi.requestProcessOperation(deviceId, "LIST"),
    onSuccess: (request) => setListRequestId(request.id),
    onError: (error: Error) => toast(`Could not request process list. ${error.message}`, "error"),
  });
  const actionMutation = useMutation({
    mutationFn: ({ operation, process }: { operation: "TERMINATE" | "KILL"; process: DeviceProcessEntry }) =>
      devicesApi.requestProcessOperation(deviceId, operation, {
        target_pid: process.pid,
        target_created_at_us: process.created_at_us!,
      }),
    onSuccess: (request) => setActionRequestId(request.id),
    onError: (error: Error) => {
      groupQueue.current = [];
      groupKillState.current.active = false;
      setGroupProgress({ ...groupKillState.current });
      toast(`Process request failed. ${error.message}`, "error");
    },
  });
  useEffect(() => {
    if (autoRequestedFor.current === deviceId) return;
    autoRequestedFor.current = deviceId;
    listMutation.mutate();
  }, [deviceId, listMutation.mutate]);
  const processList = useQuery({
    queryKey: ["device-process-request", deviceId, listRequestId],
    queryFn: () => devicesApi.processRequest(deviceId, listRequestId!),
    enabled: Boolean(listRequestId),
    refetchInterval: (query) => query.state.data?.status === "PENDING" ? 750 : false,
    retry: false,
  });
  const processAction = useQuery({
    queryKey: ["device-process-request", deviceId, actionRequestId],
    queryFn: () => devicesApi.processRequest(deviceId, actionRequestId!),
    enabled: Boolean(actionRequestId),
    refetchInterval: (query) => query.state.data?.status === "PENDING" ? 750 : false,
    retry: false,
  });

  useEffect(() => {
    const result = processAction.data;
    if (!result || result.status === "PENDING" || handledActionId.current === result.id) return;
    handledActionId.current = result.id;
    const successful = result.result_code === "terminated" || result.result_code === "killed";
    if (groupKillState.current.active) {
      groupKillState.current.completed += 1;
      if (successful) groupKillState.current.succeeded += 1;
      setGroupProgress({ ...groupKillState.current });
    } else {
      toast(processResultMessage(result.result_code), successful ? "success" : "error");
    }
    const next = groupQueue.current.shift();
    if (next) actionMutation.mutate({ operation: "KILL", process: next });
    else {
      if (groupKillState.current.active) {
        const { total, completed, succeeded } = groupKillState.current;
        groupKillState.current.active = false;
        setGroupProgress({ ...groupKillState.current });
        toast(`Force kill group finished: ${succeeded} of ${completed} process(es) stopped.`, succeeded === total ? "success" : "error");
      }
      if (result.status !== "EXPIRED") listMutation.mutate();
    }
  }, [processAction.data, actionMutation, listMutation, toast]);

  const rows = processList.data?.status === "COMPLETE"
    ? (processList.data.processes ?? []).filter((process) =>
      process.pid !== 0 && process.name.toLocaleLowerCase() !== "system idle process" &&
      !(hideSystemProcesses && process.username?.trim().toLocaleLowerCase().startsWith("nt authority\\")))
    : [];
  const query = search.trim().toLocaleLowerCase();
  const filteredRows = query
    ? rows.filter((process) =>
      displayProcessName(process.name).toLocaleLowerCase().includes(query) ||
      String(process.pid).includes(query) ||
      (process.username ?? "").toLocaleLowerCase().includes(query) ||
      (process.executable_path ?? "").toLocaleLowerCase().includes(query))
    : rows;
  const actionBusy = actionMutation.isPending || processAction.data?.status === "PENDING";
  const requestStatus = processList.data?.status;
  const formatProcessMemory = (bytes: number | null) => {
    if (bytes === null) return "—";
    const percent = totalMemoryBytes && totalMemoryBytes > 0
      ? ` (${((bytes / totalMemoryBytes) * 100).toFixed(1)}% RAM)`
      : "";
    return `${formatBytes(bytes)}${percent}`;
  };

  const groups = useMemo(() => {
    const grouped = new Map<string, DeviceProcessEntry[]>();
    for (const process of filteredRows) {
      const executable = process.executable_path?.split(/[\\/]/).pop() || displayProcessName(process.name);
      const key = executable.trim().toLocaleLowerCase();
      grouped.set(key, [...(grouped.get(key) ?? []), process]);
    }
    const compareValues = (a: DeviceProcessEntry, b: DeviceProcessEntry) => {
      let result = 0;
      if (sortBy === "pid") result = a.pid - b.pid;
      else if (sortBy === "cpu") result = (a.cpu_percent ?? -1) - (b.cpu_percent ?? -1);
      else if (sortBy === "memory") result = (a.memory_bytes ?? -1) - (b.memory_bytes ?? -1);
      else if (sortBy === "username") result = (a.username ?? "").localeCompare(b.username ?? "");
      else if (sortBy === "executable") result = (a.executable_path ?? "").localeCompare(b.executable_path ?? "");
      else result = displayProcessName(a.name).localeCompare(displayProcessName(b.name));
      return descending ? -result : result;
    };
    const result = (groupSimilar
      ? [...grouped.entries()].map(([key, processes]) => ({ key, processes: [...processes].sort(compareValues) }))
      : filteredRows.map((process) => ({ key: `${process.pid}:${process.created_at_us ?? "unknown"}`, processes: [process] })))
      .sort((a, b) => {
        if (sortBy === "cpu") {
          const totalA = a.processes.reduce((sum, process) => sum + (process.cpu_percent ?? 0), 0);
          const totalB = b.processes.reduce((sum, process) => sum + (process.cpu_percent ?? 0), 0);
          return descending ? totalB - totalA : totalA - totalB;
        }
        if (sortBy === "memory") {
          const totalA = a.processes.reduce((sum, process) => sum + (process.memory_bytes ?? 0), 0);
          const totalB = b.processes.reduce((sum, process) => sum + (process.memory_bytes ?? 0), 0);
          return descending ? totalB - totalA : totalA - totalB;
        }
        const firstA = a.processes[0];
        const firstB = b.processes[0];
        if (sortBy === "pid") return descending ? firstB.pid - firstA.pid : firstA.pid - firstB.pid;
        return compareValues(firstA, firstB);
      });
    return result;
    // filteredRows is derived from rows + search each render, matching the
    // original rows dependency behavior.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filteredRows, sortBy, descending, groupSimilar]);

  const totalVisibleCpu = filteredRows.reduce((sum, process) => sum + (process.cpu_percent ?? 0), 0);
  const totalVisibleMemory = filteredRows.reduce((sum, process) => sum + (process.memory_bytes ?? 0), 0);

  const sortByColumn = (column: typeof sortBy) => {
    if (sortBy === column) setDescending((value) => !value);
    else {
      setSortBy(column);
      setDescending(false);
    }
  };
  const sortHeading = (column: typeof sortBy, label: string) => (
    <button
      type="button"
      className="inline-flex items-center gap-1 rounded font-semibold outline-none hover:text-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
      onClick={() => sortByColumn(column)}
      aria-label={`Sort by ${label}`}
    >
      {label}
      {sortBy === column
        ? descending
          ? <ArrowDown size={12} aria-hidden="true" />
          : <ArrowUp size={12} aria-hidden="true" />
        : <ArrowUpDown size={12} className="opacity-40" aria-hidden="true" />}
    </button>
  );
  const ariaSort = (column: typeof sortBy) =>
    sortBy === column ? (descending ? "descending" as const : "ascending" as const) : undefined;

  const runAction = (operation: "TERMINATE" | "KILL", process: DeviceProcessEntry) => {
    if (process.created_at_us === null) return;
    setConfirm({ type: "single", operation, process });
  };

  const runGroupKill = (processes: DeviceProcessEntry[]) => {
    const eligible = processes.filter((process) => process.created_at_us !== null && process.pid !== 0 && process.pid !== 4);
    if (!eligible.length) return;
    setConfirm({ type: "group", processes: eligible });
  };

  const confirmAction = () => {
    if (!confirm) return;
    if (confirm.type === "single") {
      actionMutation.mutate({ operation: confirm.operation, process: confirm.process });
    } else {
      const eligible = confirm.processes;
      groupKillState.current = { active: true, total: eligible.length, completed: 0, succeeded: 0 };
      setGroupProgress({ ...groupKillState.current });
      groupQueue.current = eligible.slice(1);
      actionMutation.mutate({ operation: "KILL", process: eligible[0] });
    }
    setConfirm(null);
  };

  useEffect(() => {
    if (!confirm) return;
    cancelRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !actionBusy) setConfirm(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [confirm, actionBusy]);

  const copyPath = async (path: string) => {
    try {
      await navigator.clipboard.writeText(path);
      setCopiedPath(path);
      window.setTimeout(() => setCopiedPath((current) => (current === path ? null : current)), 1500);
    } catch {
      toast("Could not copy the executable path.", "error");
    }
  };

  const isRowPending = (process: DeviceProcessEntry) =>
    actionBusy &&
    actionMutation.variables?.process.pid === process.pid &&
    actionMutation.variables?.process.created_at_us === process.created_at_us;

  const toggle = (
    label: string,
    checked: boolean,
    onChange: (value: boolean) => void,
  ) => (
    <label className="flex cursor-pointer items-center gap-2 text-[12px] text-[var(--color-muted)]">
      <input
        type="checkbox"
        className="peer sr-only"
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="relative h-5 w-9 shrink-0 rounded-full bg-[var(--color-border)] transition-colors peer-checked:bg-[var(--color-primary)] peer-checked:[&>span]:translate-x-4 peer-focus-visible:ring-2 peer-focus-visible:ring-[var(--color-primary)]">
        <span className="absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white shadow motion-safe:transition-transform" />
      </span>
      {label}
    </label>
  );

  const usernameChip = (username: string | null) => {
    if (!username) return <span className="text-[var(--color-muted)]">—</span>;
    const isSystem = username.trim().toLocaleLowerCase().startsWith("nt authority\\");
    return (
      <span
        className={`inline-flex max-w-full items-center gap-1 truncate rounded-full px-2 py-0.5 text-[11px] font-medium ${
          isSystem
            ? "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"
            : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
        }`}
        title={username}
      >
        {isSystem && <Shield size={11} className="shrink-0" aria-hidden="true" />}
        <span className="truncate">{username.slice(username.indexOf("\\") + 1)}</span>
      </span>
    );
  };

  const pathCell = (path: string | null) => {
    if (!path) return <span className="text-[var(--color-muted)]">—</span>;
    return (
      <span className="flex min-w-0 items-center gap-1">
        <span className="truncate font-mono text-[11px]" title={path}>{path.slice(path.lastIndexOf("\\") + 1).slice(0, 20)}…</span>
        <button
          type="button"
          aria-label={`Copy executable path ${path}`}
          title="Copy path"
          onClick={() => void copyPath(path)}
          className="shrink-0 rounded p-1 text-[var(--color-muted)] outline-none hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
        >
          {copiedPath === path
            ? <Check size={12} className="text-[var(--color-success)]" aria-hidden="true" />
            : <Copy size={12} aria-hidden="true" />}
        </button>
      </span>
    );
  };

  const actionButtons = (process: DeviceProcessEntry) => {
    const unavailable = process.created_at_us === null || process.pid === 0 || process.pid === 4;
    if (unavailable) {
      return (
        <span
          className="inline-flex items-center gap-1 rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[11px] font-medium text-[var(--color-muted)]"
          title={process.pid === 4 ? "Windows system process" : "Process identity unavailable"}
        >
          <Lock size={11} aria-hidden="true" /> Protected
        </span>
      );
    }
    const pending = isRowPending(process);
    return (
      <div className="flex gap-1.5">
        <Button
          className="border-amber-200 text-amber-700 dark:border-amber-900 dark:text-amber-300"
          disabled={actionBusy}
          onClick={() => runAction("TERMINATE", process)}
        >
          <span className="inline-flex items-center gap-1.5">
            {pending && actionMutation.variables?.operation === "TERMINATE"
              ? <Loader2 size={13} className="animate-spin" aria-hidden="true" />
              : <Power size={13} aria-hidden="true" />}
            Terminate
          </span>
        </Button>
        <Button
          className="border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
          disabled={actionBusy}
          onClick={() => runAction("KILL", process)}
        >
          <span className="inline-flex items-center gap-1.5">
            {pending && actionMutation.variables?.operation === "KILL"
              ? <Loader2 size={13} className="animate-spin" aria-hidden="true" />
              : <Zap size={13} aria-hidden="true" />}
            Force Kill
          </span>
        </Button>
      </div>
    );
  };

  const summaryChip = (label: string, value: string) => (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
      {label}
      <strong className="text-[var(--color-foreground)]">{value}</strong>
    </span>
  );

  const alertCard = (tone: "danger" | "warning", message: string) => (
    <p
      role="alert"
      className={`mb-3 flex items-start gap-2 rounded-xl border p-3 text-[12px] ${
        tone === "danger"
          ? "border-red-200 bg-red-50 text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
          : "border-amber-500/40 bg-amber-500/5 text-amber-800 dark:text-amber-200"
      }`}
    >
      <AlertTriangle size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
      <span>{message}</span>
    </p>
  );

  return (
    <Panel>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <span className="grid h-10 w-10 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
            <ListTree size={19} aria-hidden="true" />
          </span>
          <div>
            <PanelTitle>Processes</PanelTitle>
            <p className="text-[11px] text-[var(--color-muted)]">
              Visible to lab admins · actions verify PID + creation time
            </p>
          </div>
        </div>
        <Button disabled={listMutation.isPending || requestStatus === "PENDING" || actionBusy} onClick={() => listMutation.mutate()}>
          <span className="inline-flex items-center gap-1.5">
            <RefreshCw
              size={14}
              className={listMutation.isPending || requestStatus === "PENDING" ? "animate-spin" : ""}
              aria-hidden="true"
            />
            {listMutation.isPending || requestStatus === "PENDING" ? "Refreshing…" : "Refresh process list"}
          </span>
        </Button>
      </div>

      {rows.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {summaryChip("Visible", `${filteredRows.length}${query ? ` of ${rows.length}` : ""} processes`)}
          {groupSimilar && summaryChip("Groups", String(groups.length))}
          {summaryChip("Total CPU", `${totalVisibleCpu.toFixed(1)}%`)}
          {summaryChip("Total memory", formatProcessMemory(totalVisibleMemory))}
        </div>
      )}

      <details className="group mt-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)]">
        <summary className="flex cursor-pointer list-none items-center gap-2 rounded-xl p-3 text-[12px] font-semibold text-[var(--color-foreground)] outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] [&::-webkit-details-marker]:hidden">
          <Info size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
          How CPU/memory are measured — and what Terminate vs Force Kill does
          <ChevronDown size={14} className="ml-auto text-[var(--color-muted)] motion-safe:transition-transform group-open:rotate-180" aria-hidden="true" />
        </summary>
        <p className="px-3 pb-3 text-[12px] leading-relaxed text-[var(--color-muted)]">
          CPU is normalized to total logical processor capacity, so 100% represents all available CPU capacity. Private memory shows resident memory unique to each process as a share of total RAM when telemetry is available; shared pages are not counted repeatedly. The Processes tab in Windows Task Manager may show a different value because it uses a private working-set measure. Process details include usernames and executable paths and are visible to lab admins. Terminate uses the Windows process API; on Windows it can end a process immediately without a save prompt. Force Kill uses the same Windows termination mechanism and is provided as a separate explicit action. Each action checks both PID and process creation time to avoid PID reuse.
        </p>
      </details>
      <p className="my-2 flex items-center gap-1.5 text-[11px] text-[var(--color-muted)]">
        <Shield size={13} className="shrink-0 text-[var(--color-primary)]" aria-hidden="true" />
        Terminate and Force Kill can close a process immediately without saving.
      </p>

      {processList.isError && <QueryError error={processList.error} />}
      {processAction.isError && <QueryError error={processAction.error} />}
      {processList.data?.status === "FAILED" && alertCard("danger", processResultMessage(processList.data.result_code))}
      {processList.data?.status === "EXPIRED" && alertCard("warning", "The process request timed out without a response. Confirm the LabGuard Agent is updated, running, and connected, then refresh the process list.")}
      {requestStatus === "COMPLETE" && processList.data?.result_code === "process_list_truncated" &&
        alertCard("warning", processResultMessage(processList.data.result_code))}

      {groupProgress.active && (
        <div role="status" className="mb-3 rounded-xl border border-red-200 bg-red-50 p-3 dark:border-red-900 dark:bg-red-950/30">
          <p className="flex items-center gap-2 text-[12px] font-semibold text-red-700 dark:text-red-300">
            <Loader2 size={14} className="animate-spin" aria-hidden="true" />
            Force killing group — stopping {Math.min(groupProgress.completed + 1, groupProgress.total)} of {groupProgress.total}
            <span className="font-normal text-[var(--color-muted)]">
              ({groupProgress.succeeded} stopped so far)
            </span>
          </p>
          <span className="mt-2 block h-1.5 overflow-hidden rounded-full bg-[var(--color-border)]">
            <span
              className="block h-full rounded-full bg-[var(--color-danger)] motion-safe:transition-[width]"
              style={{ width: `${groupProgress.total ? (groupProgress.completed / groupProgress.total) * 100 : 0}%` }}
            />
          </span>
        </div>
      )}

      {requestStatus === "PENDING" && (
        <div>
          <Loading label="Collecting process details…" />
          <div className="mt-3 grid gap-2" aria-hidden="true">
            {[0, 1, 2, 3, 4].map((row) => (
              <div key={row} className="h-10 animate-pulse rounded-lg bg-[var(--color-surface-subtle)]" />
            ))}
          </div>
        </div>
      )}

      {rows.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2">
          <div className="relative min-w-[200px] flex-1 sm:max-w-xs">
            <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" aria-hidden="true" />
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search name, PID, user, or path…"
              aria-label="Search processes"
              className="min-h-9 w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] py-1.5 pl-8 pr-8 text-[12px] text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)] focus:ring-2 focus:ring-[var(--color-primary)]"
            />
            {search && (
              <button
                type="button"
                aria-label="Clear search"
                onClick={() => setSearch("")}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-full p-1 text-[var(--color-muted)] outline-none hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
              >
                <X size={13} aria-hidden="true" />
              </button>
            )}
          </div>
          {toggle("Group similar executables", groupSimilar, setGroupSimilar)}
          {toggle("Hide NT AUTHORITY processes", hideSystemProcesses, setHideSystemProcesses)}
          {groupSimilar && (
            <span className="flex gap-1.5">
              <Button onClick={() => setExpandedGroups(new Set(groups.map((group) => group.key)))}>
                Expand all
              </Button>
              <Button onClick={() => setExpandedGroups(new Set())}>
                Collapse all
              </Button>
            </span>
          )}
          {query && (
            <span className="text-[11px] text-[var(--color-muted)]" role="status">
              {filteredRows.length} of {rows.length} match
            </span>
          )}
        </div>
      )}

      {filteredRows.length > 0 && (
        <div className="rounded-2xl border border-[var(--color-border)] p-1">
          <div className="max-h-[640px] overflow-auto scroll-px-1 [scrollbar-width:thin]">
            <table className="w-full min-w-[920px] text-left text-[12px]">
              <thead>
                <tr className="text-[var(--color-muted)]">
                  <th aria-sort={ariaSort("pid")} className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">{sortHeading("pid", "PID")}</th>
                  <th aria-sort={ariaSort("name")} className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">{sortHeading("name", "Name")}</th>
                  <th aria-sort={ariaSort("username")} className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">{sortHeading("username", "Username")}</th>
                  <th aria-sort={ariaSort("cpu")} className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">{sortHeading("cpu", "CPU")}</th>
                  <th aria-sort={ariaSort("memory")} className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">{sortHeading("memory", "Memory")}</th>
                  <th aria-sort={ariaSort("executable")} className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">{sortHeading("executable", "Executable path")}</th>
                  <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2.5">Actions</th>
                </tr>
              </thead>
              <tbody>
                {groups.flatMap((group) => {
                  const expanded = expandedGroups.has(group.key);
                  const cpuValues = group.processes.map((process) => process.cpu_percent).filter((value): value is number => value !== null);
                  const memoryValues = group.processes.map((process) => process.memory_bytes).filter((value): value is number => value !== null);
                  const users = [...new Set(group.processes.map((process) => process.username).filter((value): value is string => Boolean(value)))];
                  const paths = [...new Set(group.processes.map((process) => process.executable_path).filter((value): value is string => Boolean(value)))];
                  const killableProcesses = group.processes.filter((process) => process.created_at_us !== null && process.pid !== 0 && process.pid !== 4);
                  const totalCpu = cpuValues.reduce((total, value) => total + value, 0);
                  const totalMemory = memoryValues.reduce((total, value) => total + value, 0);
                  return [
                    ...(groupSimilar ? [(
                      <tr key={`group:${group.key}`} className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)]/70 motion-safe:transition-colors hover:bg-[var(--color-surface-subtle)]">
                        <td className="p-2.5">
                          <span className="inline-flex items-center rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-primary)]">
                            ×{group.processes.length}
                          </span>
                        </td>
                        <td className="max-w-[200px] p-2.5 font-semibold text-[var(--color-foreground)]">
                          <button
                            type="button"
                            aria-label={`${expanded ? "Collapse" : "Show"} ${group.processes[0].name} processes`}
                            aria-expanded={expanded}
                            className="inline-flex max-w-full items-center gap-1 rounded text-left outline-none hover:text-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                            onClick={() => setExpandedGroups((current) => {
                              const next = new Set(current);
                              if (next.has(group.key)) next.delete(group.key);
                              else next.add(group.key);
                              return next;
                            })}
                          >
                            {expanded
                              ? <ChevronDown size={14} className="shrink-0" aria-hidden="true" />
                              : <ChevronRight size={14} className="shrink-0" aria-hidden="true" />}
                            <span className="truncate" title={displayProcessName(group.processes[0].name)}>
                              {displayProcessName(group.processes[0].name)}
                            </span>
                          </button>
                          <span className="block text-[10px] font-normal text-[var(--color-muted)]">
                            {group.processes.length} process{group.processes.length === 1 ? "" : "es"}
                          </span>
                        </td>
                        <td className="max-w-[180px] p-2.5" title={users.join(", ")}>
                          {users.length === 0
                            ? <span className="text-[var(--color-muted)]">—</span>
                            : users.length === 1
                              ? usernameChip(users[0])
                              : <span className="text-[var(--color-muted)]">{users.length} users</span>}
                        </td>
                        <td className="whitespace-nowrap p-2.5 font-semibold">
                          {cpuValues.length ? (
                            <>
                              {totalCpu.toFixed(1)}%
                              {/* <MiniBar percent={totalCpu} label={`Group CPU ${totalCpu.toFixed(1)} percent`} /> */}
                            </>
                          ) : "—"}
                        </td>
                        <td className="whitespace-nowrap p-2.5 font-semibold">
                          {memoryValues.length ? (
                            <>
                              {formatProcessMemory(totalMemory)}
                              {/* {totalMemoryBytes && totalMemoryBytes > 0 && (
                                <MiniBar
                                  percent={(totalMemory / totalMemoryBytes) * 100}
                                  label={`Group memory ${((totalMemory / totalMemoryBytes) * 100).toFixed(1)} percent of RAM`}
                                />
                              )} */}
                            </>
                          ) : "—"}
                        </td>
                        <td className="max-w-[300px] p-2.5">
                          {paths.length === 1
                            ? pathCell(paths[0])
                            : paths.length > 1
                              ? <span className="text-[var(--color-muted)]" title={paths.join("\n")}>{paths.length} executable paths</span>
                              : <span className="text-[var(--color-muted)]">—</span>}
                        </td>
                        <td className="whitespace-nowrap p-2.5">
                          {killableProcesses.length === 1 && !expanded && (
                            <Button
                              className="border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
                              disabled={actionBusy}
                              onClick={() => runAction("KILL", killableProcesses[0])}
                            >
                              <span className="inline-flex items-center gap-1.5">
                                {isRowPending(killableProcesses[0])
                                  ? <Loader2 size={13} className="animate-spin" aria-hidden="true" />
                                  : <Zap size={13} aria-hidden="true" />}
                                Force Kill
                              </span>
                            </Button>
                          )}
                          {killableProcesses.length > 1 && (
                            <Button
                              className="border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
                              disabled={actionBusy}
                              onClick={() => runGroupKill(killableProcesses)}
                            >
                              <span className="inline-flex items-center gap-1.5">
                                <Zap size={13} aria-hidden="true" />
                                Force kill all ({killableProcesses.length})
                              </span>
                            </Button>
                          )}
                        </td>
                      </tr>
                    )] : []),
                    ...(groupSimilar && !expandedGroups.has(group.key) ? [] : group.processes).map((process) => (
                      <tr
                        key={`${process.pid}:${process.created_at_us ?? "unknown"}`}
                        className="border-b border-[var(--color-border)] last:border-0 motion-safe:transition-colors hover:bg-[var(--color-surface-subtle)]/60"
                      >
                        <td className={`whitespace-nowrap p-2.5 ${groupSimilar ? "border-l-2 border-l-[var(--color-primary-soft)] pl-4" : ""}`}>
                          <span className="rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--color-foreground)] ring-1 ring-[var(--color-border)]">
                            {process.pid}
                          </span>
                        </td>
                        <td className="max-w-[200px] truncate p-2.5 font-medium text-[var(--color-foreground)]" title={displayProcessName(process.name)}>
                          {displayProcessName(process.name)}
                        </td>
                        <td className="max-w-[180px] p-2.5">{usernameChip(process.username)}</td>
                        <td className="whitespace-nowrap p-2.5">
                          {process.cpu_percent === null ? "—" : (
                            <>
                              {process.cpu_percent.toFixed(1)}%
                              {/* <MiniBar percent={process.cpu_percent} label={`CPU ${process.cpu_percent.toFixed(1)} percent`} /> */}
                            </>
                          )}
                        </td>
                        <td className="whitespace-nowrap p-2.5">
                          {formatProcessMemory(process.memory_bytes)}
                          {/* {process.memory_bytes !== null && totalMemoryBytes && totalMemoryBytes > 0 && (
                            <MiniBar
                              percent={(process.memory_bytes / totalMemoryBytes) * 100}
                              label={`Memory ${((process.memory_bytes / totalMemoryBytes) * 100).toFixed(1)} percent of RAM`}
                            />
                          )} */}
                        </td>
                        <td className="max-w-[300px] p-2.5">{pathCell(process.executable_path)}</td>
                        <td className="whitespace-nowrap p-2.5">{actionButtons(process)}</td>
                      </tr>
                    )),
                  ];
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {requestStatus === "COMPLETE" && rows.length > 0 && filteredRows.length === 0 && (
        <div className="flex flex-col items-center gap-2 p-6 text-center">
          <Search size={20} className="text-[var(--color-muted)]" aria-hidden="true" />
          <p className="text-[12px] text-[var(--color-muted)]">
            No processes match “{search}”.
          </p>
          <Button onClick={() => setSearch("")}>Clear search</Button>
        </div>
      )}
      {requestStatus === "COMPLETE" && rows.length === 0 && (
        <div className="flex flex-col items-center gap-2 p-6 text-center">
          <Activity size={20} className="text-[var(--color-muted)]" aria-hidden="true" />
          <p className="text-[12px] text-[var(--color-muted)]">No processes were returned.</p>
        </div>
      )}
      {!listRequestId && (
        <div className="flex flex-col items-center gap-2 p-6 text-center">
          <ListTree size={20} className="text-[var(--color-muted)]" aria-hidden="true" />
          <p className="text-[12px] text-[var(--color-muted)]">Refresh to view processes running on this device.</p>
        </div>
      )}
      {actionBusy && !groupProgress.active && (
        <div role="status" className="mt-3 flex items-center gap-2 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3 text-[12px] text-[var(--color-muted)]">
          <Loader2 size={14} className="animate-spin text-[var(--color-primary)]" aria-hidden="true" />
          Waiting for the endpoint process result…
        </div>
      )}

      {confirm && (() => {
        const isGroup = confirm.type === "group";
        const isKill = isGroup || confirm.operation === "KILL";
        const verb = isGroup ? "Force kill all" : isKill ? "Force kill" : "Terminate";
        const processes = isGroup ? confirm.processes : [confirm.process];
        const name = displayProcessName(processes[0].name);
        const groupCpu = processes.reduce((sum, process) => sum + (process.cpu_percent ?? 0), 0);
        const groupMemory = processes.reduce((sum, process) => sum + (process.memory_bytes ?? 0), 0);
        return (
          <div
            className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4 backdrop-blur-sm"
            role="presentation"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget && !actionBusy) setConfirm(null);
            }}
          >
            <section
              className="w-full max-w-[500px] rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl ring-1 ring-[var(--color-border)]"
              role="alertdialog"
              aria-modal="true"
              aria-labelledby="process-confirm-title"
              aria-describedby="process-confirm-description"
            >
              <span className={`mb-3 grid h-10 w-10 place-items-center rounded-xl ${
                isKill
                  ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"
                  : "bg-amber-100 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300"
              }`}>
                {isKill ? <Zap size={18} aria-hidden="true" /> : <Power size={18} aria-hidden="true" />}
              </span>
              <h2 id="process-confirm-title" className="text-lg font-bold text-[var(--color-foreground)]">
                {isGroup
                  ? `Force kill all ${processes.length} instance(s) of ${name}?`
                  : `${verb} ${name} (PID ${processes[0].pid})?`}
              </h2>
              <p id="process-confirm-description" className="my-3 text-sm leading-relaxed text-[var(--color-muted)]">
                {isGroup
                  ? "Each process will be checked by PID and creation time. Windows may close them immediately without saving."
                  : "Windows may close it immediately without saving."}
              </p>
              <div className="mb-4 grid gap-1.5 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3 text-[12px]">
                {isGroup ? (
                  <>
                    <span className="flex justify-between gap-3">
                      <span className="text-[var(--color-muted)]">Instances</span>
                      <strong className="text-[var(--color-foreground)]">{processes.length}</strong>
                    </span>
                    <span className="flex justify-between gap-3">
                      <span className="text-[var(--color-muted)]">PIDs</span>
                      <strong className="truncate font-mono text-[var(--color-foreground)]" title={processes.map((process) => process.pid).join(", ")}>
                        {processes.slice(0, 5).map((process) => process.pid).join(", ")}
                        {processes.length > 5 ? `, +${processes.length - 5} more` : ""}
                      </strong>
                    </span>
                    <span className="flex justify-between gap-3">
                      <span className="text-[var(--color-muted)]">Total CPU / memory</span>
                      <strong className="text-[var(--color-foreground)]">
                        {groupCpu.toFixed(1)}% · {formatProcessMemory(groupMemory)}
                      </strong>
                    </span>
                  </>
                ) : (
                  <>
                    <span className="flex justify-between gap-3">
                      <span className="text-[var(--color-muted)]">PID</span>
                      <strong className="font-mono text-[var(--color-foreground)]">{processes[0].pid}</strong>
                    </span>
                    <span className="flex justify-between gap-3">
                      <span className="text-[var(--color-muted)]">User</span>
                      <strong className="truncate text-[var(--color-foreground)]">{processes[0].username ?? "—"}</strong>
                    </span>
                    <span className="flex justify-between gap-3">
                      <span className="text-[var(--color-muted)]">CPU / memory</span>
                      <strong className="text-[var(--color-foreground)]">
                        {processes[0].cpu_percent === null ? "—" : `${processes[0].cpu_percent.toFixed(1)}%`}
                        {" · "}
                        {formatProcessMemory(processes[0].memory_bytes)}
                      </strong>
                    </span>
                    <span className="flex justify-between gap-3">
                      <span className="shrink-0 text-[var(--color-muted)]">Path</span>
                      <strong className="truncate max-w-[150px] font-mono text-[11px] text-[var(--color-foreground)]" title={processes[0].executable_path ?? ""}>
                        {processes[0].executable_path ?? "—"}
                      </strong>
                    </span>
                  </>
                )}
              </div>
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  ref={cancelRef}
                  disabled={actionBusy}
                  onClick={() => setConfirm(null)}
                  className="min-h-9 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-[12px] font-medium text-[var(--color-foreground)] outline-none hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
                >
                  Cancel
                </button>
                <Button
                  className={isKill
                    ? "bg-[var(--color-danger)] text-white hover:opacity-90"
                    : "bg-amber-600 text-white hover:bg-amber-700"}
                  disabled={actionBusy}
                  onClick={confirmAction}
                >
                  <span className="inline-flex items-center gap-1.5">
                    {isKill ? <Zap size={14} aria-hidden="true" /> : <Power size={14} aria-hidden="true" />}
                    {isGroup ? `Force kill all (${processes.length})` : verb}
                  </span>
                </Button>
              </div>
            </section>
          </div>
        );
      })()}
    </Panel>
  );
}
