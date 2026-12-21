import { Fragment, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import type { SoftwareItem } from "../../lib/types";
import { softwareApi } from "./api";
import { displayJobProgressMessage } from "./jobProgress";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";

function hasExactWingetIdentity(item: SoftwareItem) {
  return item.source === "WINGET"
    && typeof item.package_id === "string"
    && /^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$/.test(item.package_id);
}

function hasSupportedWingetUninstaller(item: SoftwareItem) {
  return hasExactWingetIdentity(item)
    && (item.installation_scope === "MACHINE" || item.installation_scope === "USER");
}

function hasRegistryProvenance(item: SoftwareItem) {
  return item.source === "WINDOWS_REGISTRY"
    || item.discovery_sources?.includes("WINDOWS_REGISTRY") === true;
}

function hasSupportedRegistryUninstaller(item: SoftwareItem) {
  return hasRegistryProvenance(item)
    && (item.uninstaller_type === "MSI" || item.uninstaller_type === "EXE")
    && (item.installation_scope === "MACHINE" || item.installation_scope === "USER");
}

function hasSupportedSilentUninstaller(item: SoftwareItem) {
  return hasSupportedRegistryUninstaller(item)
    && item.silent_uninstaller_available === true
    && item.installation_scope === "MACHINE";
}

type UninstallMethod = "WINGET" | "SILENT" | "GUI";

function supportedUninstallMethods(item: SoftwareItem): UninstallMethod[] {
  return [
    ...(hasSupportedWingetUninstaller(item) ? ["WINGET" as const] : []),
    ...(hasSupportedSilentUninstaller(item) ? ["SILENT" as const] : []),
  ];
}

function defaultUninstallMethod(item: SoftwareItem): UninstallMethod | null {
  if (hasSupportedRegistryUninstaller(item)) return null;
  return supportedUninstallMethods(item)[0] ?? null;
}

function effectiveUninstallMethod(item: SoftwareItem, selected: UninstallMethod | null): UninstallMethod {
  if (selected) return selected;
  if (hasSupportedRegistryUninstaller(item)) return "GUI";
  return supportedUninstallMethods(item)[0] ?? "GUI";
}

export function canSafelyUninstall(item: SoftwareItem) {
  return supportedUninstallMethods(item).length > 0 || hasSupportedRegistryUninstaller(item);
}

export function canBulkSafelyUninstall(item: SoftwareItem) {
  return hasSupportedWingetUninstaller(item);
}

function Spinner() {
  return <svg aria-hidden="true" className="h-3.5 w-3.5 shrink-0 motion-safe:animate-spin" viewBox="0 0 24 24" fill="none">
    <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" className="opacity-25" />
    <path d="M22 12a10 10 0 0 0-10-10v3a7 7 0 0 1 7 7h3Z" fill="currentColor" className="opacity-90" />
  </svg>;
}

function Icon({ d, className = "h-4 w-4" }: { d: string; className?: string }) {
  return <svg aria-hidden="true" className={`${className} shrink-0`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>;
}

const ICONS = {
  trash: "M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2m3 0-1 13a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1L6 7m4 4v6m4-6v6",
  alert: "M12 3 2 20h20L12 3Zm0 7v4m0 3.5v.5",
  lock: "M6 11V8a6 6 0 0 1 12 0v3M5 11h14a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1Zm7 4v3",
  ban: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM5.5 5.5l13 13",
  package: "M21 8 12 3 3 8v8l9 5 9-5V8ZM3 8l9 5 9-5M12 13v8",
  monitor: "M3 5a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5ZM9 21h6m-3-4v4",
  zap: "M13 2 4 14h6l-1 8 9-12h-6l1-8Z",
  check: "m5 13 4 4L19 7",
};

function statusTone(status: string) {
  if (status === "SUCCEEDED") return "border-[var(--color-success)]/30 bg-[var(--color-success-soft)] text-[var(--color-success)]";
  if (status === "FAILED" || status === "EXPIRED") return "border-[var(--color-danger)]/30 bg-[var(--color-danger-soft)] text-[var(--color-danger)]";
  if (status === "CANCELLED") return "border-[var(--color-border)] bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
  return "border-[var(--color-warning)]/30 bg-[var(--color-warning-soft)] text-[var(--color-warning)]";
}

export function InventoryUninstallAction({ deviceId, item, disabled = false }: { deviceId: string; item: SoftwareItem; disabled?: boolean }) {
  const { admin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const cancelWrapRef = useRef<HTMLSpanElement>(null);
  const [confirm, setConfirm] = useState(false);
  const [uninstallMethod, setUninstallMethod] = useState<UninstallMethod | null>(null);
  const [submittedJobId, setSubmittedJobId] = useState<string | null>(null);
  const refreshHandled = useRef(false);
  const jobs = useQuery({ queryKey: ["software-jobs", deviceId], queryFn: () => softwareApi.jobs(deviceId), refetchInterval: 3000 });
  const availableMethods = supportedUninstallMethods(item);
  const effectiveMethod = effectiveUninstallMethod(item, uninstallMethod);
  const uninstallMethodDescription = item.uninstaller_type === "MSI"
    ? "Windows Installer (MSI)" : "registered EXE uninstaller";
  const createJob = useMutation({
    mutationFn: () => softwareApi.createJob(deviceId, {
      action: "UNINSTALL", inventory_item_id: item.id, uninstall_method: effectiveMethod,
    }),
    onSuccess: (job) => {
      refreshHandled.current = false;
      setConfirm(false);
      setSubmittedJobId(job.id);
      toast("Uninstallation queued.");
      void qc.invalidateQueries({ queryKey: ["software-jobs", deviceId] });
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
    },
    onError: (error: Error) => toast("Uninstallation was not queued. " + error.message, "error"),
  });
  const submittedJob = jobs.data?.items.find((job) => job.id === submittedJobId);
  useEffect(() => {
    if (submittedJob?.status === "SUCCEEDED" && !refreshHandled.current) {
      refreshHandled.current = true;
      void qc.invalidateQueries({ queryKey: ["device-software", deviceId] });
      toast("Uninstallation verified; installed software inventory refreshed.");
    }
  }, [submittedJob?.status, deviceId, item.id, qc, toast]);

  useEffect(() => {
    if (!confirm) return;
    cancelWrapRef.current?.querySelector<HTMLElement>("button")?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !createJob.isPending) setConfirm(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [confirm, createJob.isPending]);

  if (!canSafelyUninstall(item)) return <span
    className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-medium leading-snug text-[var(--color-muted)]"
    title="Requires an exact WinGet identity or a supported Registry uninstaller">
    <Icon d={ICONS.ban} className="h-3.5 w-3.5" />
    <span>{hasRegistryProvenance(item)
      ? "Unavailable"
      : "Unavailable"}</span>
  </span>;
  if (!canManageLabs(admin?.role)) return <span className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-medium leading-snug text-[var(--color-muted)]">
    <Icon d={ICONS.lock} className="h-3.5 w-3.5" />
    <span>Uninstall requires lab-admin access</span>
  </span>;

  const jobActive = Boolean(submittedJob && !["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"].includes(submittedJob.status));
  const itemDetails: [string, string][] = [
    ["Name", item.name],
    ...(item.package_id ? [["Package ID", item.package_id] as [string, string]] : []),
    ["Source", item.source],
    ["Scope", item.installation_scope],
    ...(item.uninstaller_type ? [["Uninstaller", uninstallMethodDescription] as [string, string]] : []),
  ];

  return <div className="flex flex-wrap items-center justify-end gap-2">
    {submittedJob && <span role="status" className={`inline-flex max-w-full items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium leading-snug ${statusTone(submittedJob.status)}`}>
      <span aria-hidden="true" className={`h-1.5 w-1.5 shrink-0 rounded-full bg-current ${jobActive ? "motion-safe:animate-pulse" : ""}`} />
      <span className="min-w-0">{submittedJob.status}{submittedJob.status === "FAILED"
        ? `: ${submittedJob.error_message || submittedJob.result_code || "Operation failed without details."}${submittedJob.result_summary && submittedJob.result_summary !== submittedJob.error_message ? ` · ${submittedJob.result_summary}` : ""}`
        : `: ${submittedJob.progress_percent}% ${displayJobProgressMessage(submittedJob.status, submittedJob.progress_message) || submittedJob.result_summary || ""}`}</span>
    </span>}
    {submittedJob && <SoftwareJobCancelButton job={submittedJob} />}
    {jobs.isError && <span role="alert" className="inline-flex items-center gap-1.5 rounded-full border border-[var(--color-danger)]/30 bg-[var(--color-danger-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--color-danger)]">
      <Icon d={ICONS.alert} className="h-3.5 w-3.5" />Job status unavailable.
    </span>}
    <Button
      className="border-[var(--color-danger)]/40 bg-[var(--color-danger-soft)] font-semibold text-[var(--color-danger)] shadow-sm transition hover:border-[var(--color-danger)] hover:bg-[var(--color-danger)] hover:text-white disabled:opacity-60 disabled:hover:bg-[var(--color-danger-soft)] disabled:hover:text-[var(--color-danger)]"
      disabled={disabled || createJob.isPending || Boolean(submittedJob && !["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"].includes(submittedJob.status))}
      onClick={() => { setUninstallMethod(defaultUninstallMethod(item)); setConfirm(true); }}>
      <span className="inline-flex items-center gap-1.5">
        {createJob.isPending ? <Spinner /> : <Icon d={ICONS.trash} className="h-3.5 w-3.5" />}
        Uninstall
      </span>
    </Button>

    {confirm && <div className="fixed inset-0 z-[110] grid place-items-center overflow-y-auto bg-slate-950/45 p-4 backdrop-blur-sm" role="presentation">
      <section className="w-full max-w-md rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby={`uninstall-title-${item.id}`} aria-describedby={`uninstall-description-${item.id}`}>
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-danger-soft)] text-[var(--color-danger)]"><Icon d={ICONS.trash} className="h-5 w-5" /></span>
          <div className="min-w-0">
            <h2 id={`uninstall-title-${item.id}`} className="text-lg font-bold leading-tight text-[var(--color-foreground)]">Confirm uninstallation</h2>
            <p className="mt-0.5 text-[12px] leading-relaxed text-[var(--color-muted)]">This removes the software from this device. Review the details and method below.</p>
          </div>
        </div>

        <div className="mt-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3.5">
          <p className="flex items-center gap-2 truncate text-[14px] font-semibold text-[var(--color-foreground)]" title={item.name}>
            <Icon d={ICONS.package} className="h-4 w-4 text-[var(--color-muted)]" />
            <span className="truncate">{item.name}</span>
          </p>
          <dl className="mt-2.5 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[12px]">
            {itemDetails.slice(1).map(([label, value]) => <Fragment key={label}>
              <dt className="font-medium text-[var(--color-muted)]">{label}</dt>
              <dd className="min-w-0 truncate font-medium text-[var(--color-foreground)]" title={value}>{value}</dd>
            </Fragment>)}
          </dl>
        </div>

        {availableMethods.length > 0 && <fieldset className="mt-4">
          <legend className="mb-2 text-[12px] font-semibold text-[var(--color-foreground)]">Uninstall method</legend>
          <div className="space-y-2">
            {availableMethods.map((method) => {
              const checked = uninstallMethod === method;
              return <label key={method}
                className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 shadow-sm transition has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-[var(--color-primary)] ${checked
                  ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)]"
                  : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"}`}>
                <input type="radio" name={`uninstall-method-${item.id}`} value={method}
                  className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--color-primary)]"
                  checked={checked} onChange={() => setUninstallMethod(method)} />
                <span className={`grid h-8 w-8 shrink-0 place-items-center rounded-lg ${checked ? "bg-[var(--color-primary)] text-white" : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`}>
                  <Icon d={method === "WINGET" ? ICONS.package : ICONS.zap} className="h-4 w-4" />
                </span>
                <span className="min-w-0 text-[12px] leading-relaxed text-[var(--color-foreground)]">
                  <span className="block font-semibold">
                    {method === "WINGET" ? <>Use WinGet ({item.package_id})</>
                      : <>Silent uninstall ({uninstallMethodDescription})</>}
                  </span>
                  <span className="mt-0.5 block text-[11px] text-[var(--color-muted)]">
                    {method === "WINGET"
                      ? "Removes the exact package by its WinGet ID, then verifies removal."
                      : "Runs in the background with no installer screens, then verifies removal."}
                  </span>
                </span>
                {checked && <Icon d={ICONS.check} className="ml-auto mt-1 h-4 w-4 text-[var(--color-primary)]" />}
              </label>;
            })}
          </div>
          {hasSupportedRegistryUninstaller(item) && <p className="mt-2 flex items-start gap-1.5 text-[11px] leading-relaxed text-[var(--color-muted)]">
            <Icon d={ICONS.monitor} className="mt-0.5 h-3.5 w-3.5" />
            <span>Leave these options unselected to use the registered GUI uninstaller.</span>
          </p>}
        </fieldset>}

        <p id={`uninstall-description-${item.id}`} className="mt-4 flex items-start gap-2 rounded-xl border border-[var(--color-warning)]/30 bg-[var(--color-warning-soft)] px-3 py-2.5 text-[12px] leading-relaxed text-[var(--color-warning)]">
          <Icon d={ICONS.alert} className="mt-0.5 h-4 w-4" />
          <span>
            {effectiveMethod === "GUI"
              ? <>Use the registered {uninstallMethodDescription} for <strong>{item.name}</strong> ({item.installation_scope}) in the active Windows session. Review each displayed step before continuing.</>
              : effectiveMethod === "SILENT"
                ? <>Run the registered silent uninstaller for <strong>{item.name}</strong> ({item.installation_scope}) in the background, then verify removal from inventory.</>
                : <>Remove <strong>{item.name}</strong> ({item.installation_scope}) from this device using the exact WinGet package ID <strong>{item.package_id}</strong>.</>}
          </span>
        </p>

        {createJob.isError && <div role="alert" className="mt-3 flex items-start gap-2 rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger-soft)] px-3 py-2.5 text-[12px] leading-relaxed text-[var(--color-danger)]">
          <Icon d={ICONS.alert} className="mt-0.5 h-4 w-4" /><span>{createJob.error.message}</span>
        </div>}
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <span ref={cancelWrapRef}><Button disabled={createJob.isPending} onClick={() => setConfirm(false)}>Cancel</Button></span>
          <Button
            className="border-[var(--color-danger)] bg-[var(--color-danger)] font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-60"
            disabled={createJob.isPending} onClick={() => createJob.mutate()}>
            <span className="inline-flex items-center gap-1.5">
              {createJob.isPending ? <Spinner /> : <Icon d={ICONS.trash} className="h-3.5 w-3.5" />}
              {createJob.isPending ? "Submitting…" : "Confirm uninstallation"}
            </span>
          </Button>
        </div>
      </section>
    </div>}
  </div>;
}
