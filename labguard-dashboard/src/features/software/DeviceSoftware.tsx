import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckSquare,
  ChevronLeft,
  ChevronRight,
  Loader2,
  Package,
  RefreshCw,
  Square,
  Trash2,
  WifiOff,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  Button,
  Empty,
  Loading,
  Panel,
  PanelTitle,
  QueryError,
} from "../../components/ui";
import { useToast } from "../../components/Toast";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import type { SoftwareItem, SoftwareJob } from "../../lib/types";
import { softwareApi } from "./api";
import {
  canBulkSafelyUninstall,
  InventoryUninstallAction,
} from "./InventoryUninstallAction";
import { DeviceSoftwareInstaller } from "./DeviceSoftwareInstaller";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";

const TERMINAL_JOB_STATES = new Set([
  "SUCCEEDED",
  "FAILED",
  "CANCELLED",
  "EXPIRED",
]);
const ACTIVE_JOB_STATES = new Set(["PENDING", "DISPATCHED", "RUNNING"]);
const delay = (ms: number) =>
  new Promise((resolve) => window.setTimeout(resolve, ms));

const badgeClass =
  "inline-flex items-center rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]";
const focusRingClass =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1";
const checkboxClass = `h-4 w-4 shrink-0 cursor-pointer accent-[var(--color-primary)] disabled:cursor-not-allowed ${focusRingClass}`;

/** Human-friendly relative time, e.g. "just now", "5m ago", "2d ago". */
const relativeTime = (value: string | null | undefined): string => {
  if (!value) return "Never";
  const time = new Date(value).getTime();
  if (!Number.isFinite(time)) return new Date(value).toLocaleString();
  const diff = Date.now() - time;
  const abs = Math.abs(diff);
  const suffix = diff >= 0 ? "ago" : "from now";
  if (abs < 60_000) return diff >= 0 ? "just now" : "in under a minute";
  const minutes = Math.round(abs / 60_000);
  if (minutes < 60) return `${minutes}m ${suffix}`;
  const hours = Math.round(abs / 3_600_000);
  if (hours < 24) return `${hours}h ${suffix}`;
  const days = Math.round(abs / 86_400_000);
  if (days < 30) return `${days}d ${suffix}`;
  const months = Math.round(days / 30);
  if (months < 12) return `${months}mo ${suffix}`;
  return `${Math.round(months / 12)}y ${suffix}`;
};

export function DeviceSoftware({
  id,
  isOnline,
}: {
  id: string;
  isOnline: boolean;
}) {
  const qc = useQueryClient();
  const { admin } = useAuth();
  const toast = useToast();
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [showBulkConfirm, setShowBulkConfirm] = useState(false);
  const [bulkRunning, setBulkRunning] = useState(false);
  const [bulkProgress, setBulkProgress] = useState<{
    index: number;
    total: number;
    name: string;
  } | null>(null);
  const [activeBulkJob, setActiveBulkJob] = useState<SoftwareJob | null>(null);
  const [page, setPage] = useState(0);
  const [refreshRequestedAt, setRefreshRequestedAt] = useState<number | null>(
    null,
  );
  const cancelButtonRef = useRef<HTMLSpanElement>(null);
  const pageSize = 100;
  const queryKey = ["device-software", id, page];
  const result = useQuery({
    queryKey,
    queryFn: () =>
      softwareApi.device(id, { offset: page * pageSize, limit: pageSize }),
    enabled: isOnline,
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchInterval: (query) => {
      if (!isOnline) return false;
      const collecting = query.state.data?.collection.status === "IN_PROGRESS";
      const awaitingRefresh =
        refreshRequestedAt !== null &&
        Date.now() - refreshRequestedAt < 2 * 60 * 1000;
      return collecting || awaitingRefresh ? 3000 : false;
    },
  });
  const refresh = useMutation({
    mutationFn: () => softwareApi.refresh(id),
    onSuccess: () => {
      setRefreshRequestedAt(Date.now());
      toast("Inventory refresh requested.");
      void qc.invalidateQueries({ queryKey });
    },
    onError: (error: Error) =>
      toast(`Inventory refresh failed. ${error.message}`, "error"),
  });
  const collection = result.isError ? undefined : result.data?.collection;
  const successfulAt = collection?.last_successful_at;
  const stale = collection?.stale;
  const items = result.isError ? [] : (result.data?.items ?? []);
  const total = result.isError ? 0 : (result.data?.total ?? 0);
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  useEffect(() => {
    if (result.data && page >= pageCount) {
      setSelectedIds(new Set());
      setPage(pageCount - 1);
    }
  }, [result.data, page, pageCount]);

  // Escape closes the bulk-uninstall confirmation dialog.
  useEffect(() => {
    if (!showBulkConfirm) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setShowBulkConfirm(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [showBulkConfirm]);

  // Default focus to the safe action when the confirmation dialog opens.
  useEffect(() => {
    if (showBulkConfirm)
      cancelButtonRef.current?.querySelector("button")?.focus();
  }, [showBulkConfirm]);

  const supportedItems = items.filter(canBulkSafelyUninstall);
  const visibleItems = items;
  const selectedItems = visibleItems.filter((item) => selectedIds.has(item.id));
  const allSupportedSelected =
    supportedItems.length > 0 &&
    supportedItems.every((item) => selectedIds.has(item.id));

  if (!isOnline)
    return (
      <Panel>
        <PanelTitle>Installed software</PanelTitle>
        <div className="flex flex-col items-center gap-3 p-6 text-center">
          <span
            className="grid h-12 w-12 place-items-center rounded-2xl bg-[var(--color-surface-subtle)] text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]"
            aria-hidden="true"
          >
            <WifiOff size={22} />
          </span>
          <p className="m-0 max-w-md text-[12px] leading-relaxed text-[var(--color-muted)]">
            Installed software is available while the device is online.
            Inventory is kept in memory for the active session.
          </p>
        </div>
      </Panel>
    );

  const toggleSelected = (item: SoftwareItem) =>
    setSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(item.id)) next.delete(item.id);
      else if (canBulkSafelyUninstall(item)) next.add(item.id);
      return next;
    });
  const toggleAllSupported = () =>
    setSelectedIds(
      allSupportedSelected
        ? new Set()
        : new Set(supportedItems.map((item) => item.id)),
    );

  const changePage = (nextPage: number) => {
    setSelectedIds(new Set());
    setPage(Math.max(0, Math.min(nextPage, pageCount - 1)));
  };

  const runBulkUninstall = async () => {
    if (!selectedItems.length || bulkRunning) return;
    setBulkRunning(true);
    setShowBulkConfirm(false);
    const failures: string[] = [];
    let completed = 0;
    let stoppedEarly = false;
    try {
      for (const [index, item] of selectedItems.entries()) {
        setBulkProgress({
          index: index + 1,
          total: selectedItems.length,
          name: item.name,
        });
        try {
          // Only one software job can be active for a device at a time.
          const queueDeadline = Date.now() + 30 * 60 * 1000;
          while (true) {
            const page = await softwareApi.jobs(id);
            if (!page.items.some((job) => ACTIVE_JOB_STATES.has(job.status)))
              break;
            if (Date.now() >= queueDeadline)
              throw new Error(
                "Another software job is still active; bulk uninstall stopped.",
              );
            await delay(2000);
          }
          const created = await softwareApi.createJob(id, {
            action: "UNINSTALL",
            inventory_item_id: item.id,
          });
          setActiveBulkJob(created);
          const jobDeadline = Math.min(
            new Date(created.expires_at).getTime() + 60_000,
            Date.now() + 31 * 60 * 1000,
          );
          let finishedJob:
            | Awaited<ReturnType<typeof softwareApi.jobs>>["items"][number]
            | undefined;
          while (Date.now() < jobDeadline) {
            const page = await softwareApi.jobs(id);
            finishedJob = page.items.find((job) => job.id === created.id);
            if (finishedJob && TERMINAL_JOB_STATES.has(finishedJob.status))
              break;
            await delay(2000);
          }
          if (!finishedJob || !TERMINAL_JOB_STATES.has(finishedJob.status)) {
            failures.push(`${item.name}: timed out waiting for agent result`);
            stoppedEarly = true;
            break;
          }
          if (finishedJob.status !== "SUCCEEDED") {
            failures.push(
              `${item.name}: ${finishedJob.error_message || finishedJob.result_code || finishedJob.status}${finishedJob.result_summary && finishedJob.result_summary !== finishedJob.error_message ? ` · ${finishedJob.result_summary}` : ""}`,
            );
            if (finishedJob.status === "CANCELLED") {
              stoppedEarly = true;
              break;
            }
          } else completed += 1;
          setActiveBulkJob(null);
        } catch (error) {
          const message =
            error instanceof Error ? error.message : "request failed";
          failures.push(`${item.name}: ${message}`);
          if (message.includes("still active")) {
            stoppedEarly = true;
            break;
          }
        }
      }
    } finally {
      setBulkRunning(false);
      setBulkProgress(null);
      setActiveBulkJob(null);
      setSelectedIds(new Set());
      void qc.invalidateQueries({ queryKey: ["device-software", id] });
      void qc.invalidateQueries({ queryKey: ["software-jobs", id] });
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
      if (failures.length)
        toast(
          `Bulk uninstall finished: ${completed}/${selectedItems.length} removed. ${stoppedEarly ? "Stopped because a job did not finish." : `${failures.length} failed.`} ${failures.slice(0, 3).join("; ")}`,
          "error",
        );
      else
        toast(
          `Bulk uninstall finished: ${completed}/${selectedItems.length} removed.`,
        );
    }
  };

  const bulkPercent = bulkProgress
    ? Math.round((bulkProgress.index / bulkProgress.total) * 100)
    : 0;
  const freshnessLabel = result.isError
    ? "Live inventory unavailable"
    : stale
      ? "Stale inventory"
      : collection?.status === "NEVER"
        ? "No inventory yet"
        : collection?.status === "FAILED"
          ? "Latest attempt failed"
          : collection?.status === "PARTIAL"
            ? "Current partial inventory"
            : "Current";
  const statusTone =
    result.isError || collection?.status === "FAILED"
      ? {
          badge:
            "bg-[var(--color-danger-soft)] text-[var(--color-danger)] ring-[var(--color-danger)]",
          dot: "bg-[var(--color-danger)]",
        }
      : stale || collection?.status === "PARTIAL"
        ? {
            badge:
              "bg-[var(--color-warning-soft)] text-[var(--color-warning)] ring-[var(--color-warning)]",
            dot: "bg-[var(--color-warning)]",
          }
        : collection?.status === "IN_PROGRESS"
          ? {
              badge:
                "bg-[var(--color-primary-soft)] text-[var(--color-primary)] ring-[var(--color-primary)]",
              dot: "bg-[var(--color-primary)] motion-safe:animate-pulse",
            }
          : !collection || collection.status === "NEVER"
            ? {
                badge:
                  "bg-[var(--color-surface)] text-[var(--color-muted)] ring-[var(--color-border)]",
                dot: "bg-[var(--color-muted)]",
              }
            : {
                badge:
                  "bg-[var(--color-success-soft)] text-[var(--color-success)] ring-[var(--color-success)]",
                dot: "bg-[var(--color-success)]",
              };
  const collectionTimes: Array<{
    label: string;
    value: string | null | undefined;
  }> = [
    { label: "Last attempt", value: collection?.last_attempt_at },
    { label: "Last successful", value: successfulAt },
    { label: "Last complete", value: collection?.last_complete_at },
  ];

  return (
    <>
      {canManageLabs(admin?.role) && <DeviceSoftwareInstaller deviceId={id} />}
      <Panel>
        <PanelTitle
          aside={
            canManageLabs(admin?.role) ? (
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  className={focusRingClass}
                  disabled={!supportedItems.length || bulkRunning}
                  onClick={toggleAllSupported}
                >
                  {allSupportedSelected ? (
                    <CheckSquare size={13} aria-hidden="true" />
                  ) : (
                    <Square size={13} aria-hidden="true" />
                  )}
                  Select supported
                </Button>
                <Button
                  className={`border-[var(--color-danger)] bg-[var(--color-danger-soft)] font-semibold text-[var(--color-danger)] motion-safe:transition hover:opacity-90 ${focusRingClass}`}
                  disabled={!selectedItems.length || bulkRunning}
                  onClick={() => setShowBulkConfirm(true)}
                >
                  <Trash2 size={13} aria-hidden="true" />
                  Uninstall selected
                  <span className="grid h-5 min-w-5 place-items-center rounded-full bg-[var(--color-danger)] px-1 text-[11px] font-bold text-white">
                    {selectedItems.length}
                  </span>
                </Button>
                <Button
                  className={`bg-[var(--color-primary)] font-semibold text-white shadow-sm motion-safe:transition hover:opacity-90 ${focusRingClass}`}
                  disabled={refresh.isPending || bulkRunning}
                  onClick={() => refresh.mutate()}
                >
                  <RefreshCw
                    size={13}
                    aria-hidden="true"
                    className={
                      refresh.isPending ? "motion-safe:animate-spin" : ""
                    }
                  />
                  {refresh.isPending ? "Requesting…" : "Refresh inventory"}
                </Button>
              </div>
            ) : undefined
          }
        >
          Installed software
        </PanelTitle>
        {bulkProgress && (
          <div
            className="my-3 rounded-xl border border-[var(--color-warning)] bg-[var(--color-warning-soft)] p-3 text-[12px] text-[var(--color-foreground)]"
            role="status"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-2">
                <Loader2
                  size={14}
                  className="shrink-0 text-[var(--color-warning)] motion-safe:animate-spin"
                  aria-hidden="true"
                />
                <span>
                  Uninstalling {bulkProgress.index} of {bulkProgress.total}:{" "}
                  <strong>{bulkProgress.name}</strong>. Keep this page open
                  while the agent processes each package.
                </span>
              </span>
              {activeBulkJob && <SoftwareJobCancelButton job={activeBulkJob} />}
            </div>
            <div className="mt-2.5 flex items-center gap-2">
              <div
                className="h-2 flex-1 overflow-hidden rounded-full bg-[var(--color-surface)] ring-1 ring-inset ring-[var(--color-border)]"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={bulkPercent}
                aria-label="Bulk uninstall progress"
              >
                <div
                  className="h-full rounded-full bg-[var(--color-warning)] motion-safe:transition-all motion-safe:duration-500"
                  style={{ width: `${bulkPercent}%` }}
                />
              </div>
              <span className="shrink-0 font-bold text-[var(--color-warning)]">
                {bulkPercent}%
              </span>
            </div>
          </div>
        )}
        <div className="my-3 rounded-xl bg-[var(--color-surface-subtle)] p-3 ring-1 ring-inset ring-[var(--color-border)]">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[12px]">
            <span className="font-semibold text-[var(--color-foreground)]">
              Collection:
            </span>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold ring-1 ring-inset ${statusTone.badge}`}
            >
              <span
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusTone.dot}`}
                aria-hidden="true"
              />
              {result.isError
                ? "Unavailable"
                : (collection?.status ?? "Loading")}
            </span>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ring-1 ring-inset ${statusTone.badge}`}
            >
              <span
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusTone.dot}`}
                aria-hidden="true"
              />
              {freshnessLabel}
            </span>
          </div>
          <dl className="mb-0 mt-3 grid gap-3 text-[12px] sm:grid-cols-3">
            {collectionTimes.map(({ label, value }) => (
              <div key={label}>
                <dt className="font-semibold text-[var(--color-foreground)]">
                  {label}
                </dt>
                <dd className="m-0 mt-0.5 text-[var(--color-muted)]">
                  {value ? (
                    <span title={new Date(value).toLocaleString()}>
                      {relativeTime(value)}
                    </span>
                  ) : (
                    "Never"
                  )}
                </dd>
              </div>
            ))}
          </dl>
        </div>
        {Boolean(collection?.errors.length) && (
          <div
            className="my-3 flex items-start gap-2 rounded-xl border border-[var(--color-warning)] bg-[var(--color-warning-soft)] p-3 text-[12px] leading-relaxed text-[var(--color-foreground)]"
            role="alert"
          >
            <AlertTriangle
              size={15}
              className="mt-0.5 shrink-0 text-[var(--color-warning)]"
              aria-hidden="true"
            />
            <span>Partial collection: {collection?.errors.join(", ")}</span>
          </div>
        )}
        {result.isError && <QueryError error={result.error} />}
        {!result.isLoading && total > 0 && (
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[12px] text-[var(--color-muted)]">
            <span>
              {visibleItems.length} entries shown on page {page + 1} of{" "}
              {pageCount} · {total} inventory entries
            </span>
            {pageCount > 1 && (
              <div className="flex items-center gap-2">
                <Button
                  className={focusRingClass}
                  disabled={page === 0}
                  onClick={() => changePage(page - 1)}
                >
                  <ChevronLeft size={13} aria-hidden="true" />
                  Previous
                </Button>
                <span>
                  Page {page + 1} of {pageCount}
                </span>
                <Button
                  className={focusRingClass}
                  disabled={page + 1 >= pageCount}
                  onClick={() => changePage(page + 1)}
                >
                  Next
                  <ChevronRight size={13} aria-hidden="true" />
                </Button>
              </div>
            )}
          </div>
        )}
        {result.isLoading ? (
          <Loading label="Loading device software…" />
        ) : result.isError ? null : !visibleItems.length ? (
          <Empty
            title={
              total
                ? "No inventory entries on this page"
                : "No installed software reported"
            }
            detail={
              total
                ? "Use individual GUI Uninstall actions for registry entries; bulk uninstall supports WinGet."
                : "The agent reports inventory after authentication and on its configured schedule."
            }
          />
        ) : (
          <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-1">
            <div className="max-h-[70vh] overflow-auto scroll-px-1 scroll-py-1 rounded-lg">
              <table className="w-full  text-left text-[12px]">
                <thead>
                  <tr className="text-[var(--color-muted)]">
                    <th className="sticky top-0 z-10 w-9 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-2.5">
                      <input
                        aria-label="Select all supported software"
                        type="checkbox"
                        className={checkboxClass}
                        disabled={!supportedItems.length || bulkRunning}
                        checked={allSupportedSelected}
                        onChange={toggleAllSupported}
                      />
                    </th>
                    {[
                      "Application",
                      "Scope / sources",
                      "Action",
                    ].map((item) => (
                      <th
                        className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-2.5 font-semibold"
                        key={item}
                      >
                        {item}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {visibleItems.map((item) => {
                    const isChecked = selectedIds.has(item.id);
                    return (
                      <tr
                        className={`border-b border-[var(--color-border)] motion-safe:transition-colors last:border-0 ${isChecked ? "bg-[var(--color-primary-soft)]" : "hover:bg-[var(--color-surface-subtle)]"}`}
                        key={item.id}
                      >
                        <td className="px-3 py-3">
                          <input
                            aria-label={`Select ${item.name} for uninstall`}
                            type="checkbox"
                            className={checkboxClass}
                            disabled={
                              bulkRunning ||
                              !canManageLabs(admin?.role) ||
                              !canBulkSafelyUninstall(item)
                            }
                            checked={isChecked}
                            onChange={() => toggleSelected(item)}
                          />
                        </td>
                        <td className="px-3 py-3 font-semibold text-[var(--color-foreground)]">
                          <span className="flex items-center gap-2.5">
                            <span
                              className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                              aria-hidden="true"
                            >
                              <Package size={14} />
                            </span>
                            <div className="flex flex-col gap-0.25 min-w-0">
                              <span className="max-w-[20ch]">{item.name.length>25 ? `${item.name.slice(0, 22)}\n${item.name.slice(22)}` : item.name}</span>
                              <span className="block text-[var(--color-muted)]">
                                {item.version || "—"} {" | "}
                                {item.architecture == "UNKNOWN"
                                  ? ""
                                  : `(${item.architecture})`}{" | "}
                                {item.install_date || "—"}
                              </span>
                              {/* <span className="block text-[var(--color-muted)]"> </span> */}
                            </div>
                          </span>
                        </td>
                        {/* <td className="px-3 py-3 text-[var(--color-muted)]">{item.version || "—"}</td> */}
                        {/* <td className="px-3 py-3 text-[var(--color-muted)]">
                          {item.publisher || "—"}
                        </td> */}
                        {/* <td className="px-3 py-3 text-[var(--color-muted)]">{item.architecture}</td> */}
                        {/* <td className="px-3 py-3 min-w-[13ch] text-[var(--color-muted)]">
                          {item.install_date || "—"}
                        </td> */}
                        <td className="px-3 py-3">
                          <span className="flex flex-wrap items-center gap-1.5">
                            <span className={badgeClass}>
                              {item.installation_scope}
                            </span>
                            {(item.discovery_sources ?? [item.source]).map(
                              (sourceName) => (
                                <span className={badgeClass} key={sourceName}>
                                  {sourceName == "WINDOWS_REGISTRY"
                                    ? "REGISTRY"
                                    : sourceName}
                                </span>
                              ),
                            )}
                          </span>
                        </td>
                        <td className="px-3 py-3">
                          <InventoryUninstallAction
                            deviceId={id}
                            item={item}
                            disabled={bulkRunning}
                          />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
        {collection?.status === "IN_PROGRESS" && (
          <div
            className="mt-3 flex items-center gap-2.5 rounded-xl border border-[var(--color-primary)] bg-[var(--color-primary-soft)] p-3 text-[12px] text-[var(--color-foreground)]"
            role="status"
          >
            <Loader2
              size={15}
              className="shrink-0 text-[var(--color-primary)] motion-safe:animate-spin"
              aria-hidden="true"
            />
            <span>
              A scan is still running. The list updates when the collection
              completes.
            </span>
          </div>
        )}
      </Panel>
      {showBulkConfirm && (
        <div
          className="fixed inset-0 z-[120] grid place-items-center bg-slate-950/45 p-4 backdrop-blur-sm"
          role="presentation"
        >
          <section
            className="max-h-[85vh] w-full max-w-xl overflow-y-auto scroll-py-1 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="bulk-uninstall-title"
          >
            <div className="flex items-start gap-3">
              <span
                className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-[var(--color-danger-soft)] text-[var(--color-danger)] ring-1 ring-inset ring-[var(--color-danger)]"
                aria-hidden="true"
              >
                <Trash2 size={20} />
              </span>
              <div className="min-w-0">
                <h2
                  id="bulk-uninstall-title"
                  className="m-0 text-lg font-bold text-[var(--color-foreground)]"
                >
                  Confirm bulk uninstall
                </h2>
                <p className="mb-0 mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">
                  LabGuard will uninstall these {selectedItems.length}{" "}
                  applications from this device, one at a time, using their
                  supported package managers.
                </p>
              </div>
            </div>
            <div className="mt-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-1">
              <ul className="m-0 max-h-56 list-none divide-y divide-[var(--color-border)] overflow-y-auto scroll-px-1 scroll-py-1 rounded-lg px-2 py-0 text-[12px]">
                {selectedItems.map((item) => (
                  <li key={item.id} className="flex items-center gap-2.5 py-2">
                    <span
                      className="grid h-7 w-7 shrink-0 place-items-center rounded-md bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                      aria-hidden="true"
                    >
                      <Package size={13} />
                    </span>
                    <span className="min-w-0">
                      <span className="font-semibold text-[var(--color-foreground)]">
                        {item.name}
                      </span>{" "}
                      <span className="text-[var(--color-muted)]">
                        ({item.source} · {item.package_id} ·{" "}
                        {item.installation_scope})
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
            <p className="my-4 flex items-start gap-2 rounded-xl border border-[var(--color-warning)] bg-[var(--color-warning-soft)] p-3 text-[12px] leading-relaxed text-[var(--color-foreground)]">
              <AlertTriangle
                size={15}
                className="mt-0.5 shrink-0 text-[var(--color-warning)]"
                aria-hidden="true"
              />
              <span>
                Uninstalling software can remove data or disrupt this device.
                Review the list before continuing.
              </span>
            </p>
            <div className="flex flex-wrap justify-end gap-2">
              <span ref={cancelButtonRef} className="inline-flex">
                <Button
                  className={focusRingClass}
                  onClick={() => setShowBulkConfirm(false)}
                >
                  Cancel
                </Button>
              </span>
              <Button
                className={`border-[var(--color-danger)] bg-[var(--color-danger-soft)] font-semibold text-[var(--color-danger)] motion-safe:transition hover:opacity-90 ${focusRingClass}`}
                onClick={() => void runBulkUninstall()}
              >
                <Trash2 size={13} aria-hidden="true" />
                Confirm and uninstall
              </Button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
