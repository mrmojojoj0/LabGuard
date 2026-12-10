import { useEffect, useRef, useState } from "react";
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

export function InventoryUninstallAction({ deviceId, item, disabled = false }: { deviceId: string; item: SoftwareItem; disabled?: boolean }) {
  const { admin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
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

  if (!canSafelyUninstall(item)) return <span className="text-[12px] text-[var(--color-muted)]"
    title="Requires an exact WinGet identity or a supported Registry uninstaller">
    {hasRegistryProvenance(item)
      ? "Unavailable: no supported Registry uninstaller is registered"
      : "Unavailable: no exact supported package identity"}
  </span>;
  if (!canManageLabs(admin?.role)) return <span className="text-[12px] text-[var(--color-muted)]">Uninstall requires lab-admin access</span>;
  return <div className="flex flex-wrap items-center justify-end gap-2">
    {submittedJob && <span role="status" className="text-[12px] text-[var(--color-muted)]">{submittedJob.status}{submittedJob.status === "FAILED"
      ? `: ${submittedJob.error_message || submittedJob.result_code || "Operation failed without details."}${submittedJob.result_summary && submittedJob.result_summary !== submittedJob.error_message ? ` · ${submittedJob.result_summary}` : ""}`
      : `: ${submittedJob.progress_percent}% ${displayJobProgressMessage(submittedJob.status, submittedJob.progress_message) || submittedJob.result_summary || ""}`}</span>}
    {submittedJob && <SoftwareJobCancelButton job={submittedJob} />}
    {jobs.isError && <span role="alert" className="text-[12px] text-red-700">Job status unavailable.</span>}
    <Button className="border-red-200 text-red-700" disabled={disabled || createJob.isPending || Boolean(submittedJob && !["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"].includes(submittedJob.status))} onClick={() => { setUninstallMethod(defaultUninstallMethod(item)); setConfirm(true); }}>Uninstall</Button>
    {confirm && <div className="fixed inset-0 z-[110] grid place-items-center bg-slate-950/45 p-4" role="presentation">
      <section className="w-full max-w-md rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby={`uninstall-title-${item.id}`}>
        <h2 id={`uninstall-title-${item.id}`} className="text-lg font-bold text-[var(--color-foreground)]">Confirm uninstallation</h2>
        {availableMethods.length > 0 && <fieldset className="my-3 rounded-lg border border-[var(--color-border)] p-3">
          <legend className="px-1 text-[11px] font-semibold text-[var(--color-muted)]">Uninstall method</legend>
          <div className="space-y-2 text-[12px] text-[var(--color-foreground)]">
            {availableMethods.map((method) => <label className="flex cursor-pointer items-center gap-2" key={method}>
              <input type="radio" name={`uninstall-method-${item.id}`} value={method}
                checked={uninstallMethod === method} onChange={() => setUninstallMethod(method)} />
              {method === "WINGET" ? <>Use WinGet ({item.package_id})</>
                : <>Silent uninstall ({uninstallMethodDescription})</>}
            </label>)}
          </div>
          {hasSupportedRegistryUninstaller(item) && <p className="mt-2 text-[11px] text-[var(--color-muted)]">
            Leave these options unselected to use the registered GUI uninstaller.
          </p>}
        </fieldset>}
        <p className="my-3 text-[11px] text-[var(--color-muted)]">
          {effectiveMethod === "GUI"
            ? <>Use the registered {uninstallMethodDescription} for <strong>{item.name}</strong> ({item.installation_scope}) in the active Windows session. Review each displayed step before continuing.</>
            : effectiveMethod === "SILENT"
              ? <>Run the registered silent uninstaller for <strong>{item.name}</strong> ({item.installation_scope}) in the background, then verify removal from inventory.</>
              : <>Remove <strong>{item.name}</strong> ({item.installation_scope}) from this device using the exact WinGet package ID <strong>{item.package_id}</strong>.</>}
        </p>
        {createJob.isError && <div role="alert" className="mb-3 text-[12px] text-red-700">{createJob.error.message}</div>}
        <div className="flex justify-end gap-2"><Button disabled={createJob.isPending} onClick={() => setConfirm(false)}>Cancel</Button><Button className="border-red-200 text-red-700" disabled={createJob.isPending} onClick={() => createJob.mutate()}>{createJob.isPending ? "Submitting…" : "Confirm uninstallation"}</Button></div>
      </section>
    </div>}
  </div>;
}
