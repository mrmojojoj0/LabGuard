import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  BadgeCheck,
  Ban,
  CheckCircle2,
  Clock3,
  Loader2,
  Package,
  PackagePlus,
  PackageSearch,
  Search,
  ShieldCheck,
  X,
  XCircle,
} from "lucide-react";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { useAuth } from "../auth/AuthProvider";
import { softwareApi } from "./api";

const inputClass =
  "h-9 w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-[12px] text-[var(--color-foreground)] shadow-sm outline-none transition placeholder:text-[var(--color-muted)] focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary-soft)] disabled:cursor-not-allowed disabled:opacity-60 motion-safe:duration-150";
const labelClass = "grid content-start gap-1 text-[12px] font-medium text-[var(--color-foreground)]";
const helpClass = "text-[11px] font-normal leading-snug text-[var(--color-muted)]";
const dangerButtonClass =
  "border-[color-mix(in_srgb,var(--color-danger)_40%,transparent)] text-[var(--color-danger)] hover:bg-[var(--color-danger-soft)]";

function Spinner() {
  return <Loader2 size={13} aria-hidden="true" className="shrink-0 motion-safe:animate-spin" />;
}

function IconChip({ children }: { children: React.ReactNode }) {
  return (
    <span
      aria-hidden="true"
      className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
    >
      {children}
    </span>
  );
}

function ApprovalBadge({ status }: { status: string }) {
  const normalized = status.toUpperCase();
  const tone =
    normalized === "APPROVED"
      ? "bg-[var(--color-success-soft)] text-[var(--color-success)]"
      : normalized === "REJECTED"
        ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"
        : normalized === "PENDING"
          ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"
          : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
  const Icon =
    normalized === "APPROVED"
      ? CheckCircle2
      : normalized === "REJECTED"
        ? XCircle
        : normalized === "PENDING"
          ? Clock3
          : ShieldCheck;
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${tone}`}
    >
      <Icon size={11} aria-hidden="true" />
      {status}
    </span>
  );
}

function MetaChip({ children }: { children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-muted)]">
      {children}
    </span>
  );
}

export function SoftwareCatalogAdmin() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [displayName, setDisplayName] = useState("");
  const [packageId, setPackageId] = useState("");
  const [publisher, setPublisher] = useState("");
  const [description, setDescription] = useState("");
  const [policy, setPolicy] = useState<"LATEST" | "PINNED" | "SELECTABLE">("LATEST");
  const [version, setVersion] = useState("");
  const [scopes, setScopes] = useState<Array<"MACHINE" | "USER">>(["MACHINE"]);
  const [search, setSearch] = useState("");
  const [repositorySearch, setRepositorySearch] = useState("");
  const [repositorySource, setRepositorySource] = useState("winget");
  const [managerFilter, setManagerFilter] = useState<"ALL" | "WINGET" | "GUI">("ALL");
  const catalog = useQuery({ queryKey: ["software-catalog", "all", search, managerFilter], queryFn: () => softwareApi.catalog({ search, ...(managerFilter === "ALL" ? {} : { package_manager: managerFilter }) }) });
  const wingetStatus = useQuery({ queryKey: ["winget-discovery-status"], queryFn: softwareApi.wingetDiscoveryStatus });
  const wingetSources = useQuery({ queryKey: ["winget-discovery-sources"], queryFn: softwareApi.wingetSources });
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["software-catalog"] });
    void qc.invalidateQueries({ queryKey: ["software-jobs"] });
  };
  const create = useMutation({
    mutationFn: () => softwareApi.createCatalogPackage({
      display_name: displayName.trim(), package_id: packageId.trim(), package_manager: "WINGET",
      publisher: publisher.trim() || undefined, description: description.trim() || undefined,
      version_policy: policy, approved_version: policy === "PINNED" ? version.trim() || undefined : undefined,
      supported_scopes: scopes,
    }),
    onSuccess: () => { setDisplayName(""); setPackageId(""); setPublisher(""); setDescription(""); setVersion(""); invalidate(); toast("Package added for Super Admin review."); },
    onError: (error: Error) => toast(`Catalog entry was not saved. ${error.message}`, "error"),
  });
  const approve = useMutation({ mutationFn: softwareApi.approveCatalogPackage, onSuccess: () => { invalidate(); toast("Package approved."); }, onError: (error: Error) => toast(error.message, "error") });
  const revoke = useMutation({ mutationFn: softwareApi.revokeCatalogPackage, onSuccess: () => { invalidate(); toast("Package approval revoked."); }, onError: (error: Error) => toast(error.message, "error") });
  const reject = useMutation({ mutationFn: softwareApi.rejectCatalogPackage, onSuccess: () => { invalidate(); toast("Package rejected and kept out of the deployment catalog."); }, onError: (error: Error) => toast(error.message, "error") });
  const discover = useMutation({ mutationFn: ({ query, source }: { query: string; source: string }) => softwareApi.searchWingetRepository(query, source), onError: (error: Error) => toast(`WinGet search failed. ${error.message}`, "error") });
  const importDiscovered = useMutation({
    mutationFn: ({ package_id, source, discovery_id }: { package_id: string; source: string; discovery_id: string }) =>
      softwareApi.importWingetPackage({ package_id, source, discovery_id, supported_scopes: ["MACHINE"] }),
    onSuccess: (result) => { invalidate(); toast(result.created ? "WinGet package added for approval." : "This WinGet package is already in the catalog."); },
    onError: (error: Error) => toast(`Package could not be added. ${error.message}`, "error"),
  });
  if (admin?.role !== "SUPER_ADMIN") return null;
  const toggleScope = (value: "MACHINE" | "USER") => setScopes((current) => current.includes(value) ? current.filter((item) => item !== value) : [...current, value]);
  const entries = catalog.data ?? [];
  const approvedCount = entries.filter((pkg) => pkg.approved).length;
  const pendingCount = entries.filter((pkg) => pkg.approval_status.toUpperCase() === "PENDING").length;
  return <>
    <Panel className="mb-4">
      <PanelTitle>Discover available WinGet packages</PanelTitle>
      <p className="mt-1 max-w-3xl text-[12px] leading-relaxed text-[var(--color-muted)]">Search WinGet from an online Windows client, then add selected packages as pending catalog entries. Client inventory remains locally collected.</p>
      {wingetStatus.data && (
        <p
          role="status"
          className={`mt-3 inline-flex max-w-full items-start gap-1.5 rounded-lg px-2.5 py-1.5 text-[12px] font-medium ${wingetStatus.data.available ? "bg-[var(--color-success-soft)] text-[var(--color-success)]" : "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"}`}
        >
          {wingetStatus.data.available ? <CheckCircle2 size={13} aria-hidden="true" className="mt-px shrink-0" /> : <AlertTriangle size={13} aria-hidden="true" className="mt-px shrink-0" />}
          <span>{wingetStatus.data.available ? "An online Windows client is connected; WinGet availability is checked when searching." : `WinGet discovery unavailable: ${wingetStatus.data.error?.message ?? "No online Windows client is connected."}`}</span>
        </p>
      )}
      {wingetStatus.isError && <QueryError error={wingetStatus.error} />}
      {wingetSources.data && (
        <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[12px] text-[var(--color-muted)]">
          <span>Configured WinGet sources:</span>
          {wingetSources.data.sources.length
            ? wingetSources.data.sources.map((item) => <MetaChip key={item.name}>{item.name}</MetaChip>)
            : <span>none</span>}
        </div>
      )}
      {wingetSources.isError && <QueryError error={wingetSources.error} />}
      <form className="mt-3 flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); discover.mutate({ query: repositorySearch.trim(), source: repositorySource }); }}>
        <label className={`${labelClass} min-w-56 flex-1`}>
          Search WinGet repository
          <span className="relative block">
            <Search size={14} aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" />
            <input className={`${inputClass} pl-8`} aria-label="Search WinGet repository" placeholder="Search available packages" value={repositorySearch} onChange={(event) => setRepositorySearch(event.target.value)} maxLength={128} required />
          </span>
        </label>
        <label className={labelClass}>
          WinGet source
          <select className={`${inputClass} w-auto min-w-32`} aria-label="WinGet source" value={repositorySource} onChange={(event) => setRepositorySource(event.target.value)} disabled={!wingetSources.data?.sources.length}>{(wingetSources.data?.sources.length ? wingetSources.data.sources : [{ name: "winget" }]).map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select>
        </label>
        <Button disabled={!repositorySearch.trim() || discover.isPending || wingetStatus.data?.available === false}>
          {discover.isPending ? <><Spinner />Searching…</> : <><PackageSearch size={13} aria-hidden="true" />Search WinGet repository</>}
        </Button>
      </form>
      {discover.isError && <QueryError error={discover.error} />}
      {discover.data && <div className="mt-4">
        <p className="text-[12px] text-[var(--color-muted)]" aria-live="polite"><strong className="font-semibold text-[var(--color-foreground)]">{discover.data.results.length}</strong> result(s) from {discover.data.source} · WinGet {discover.data.winget_version}</p>
        {discover.data.results.length === 0 ? (
          <div className="mt-3 grid place-items-center gap-1 rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-4 py-6 text-center">
            <PackageSearch size={20} aria-hidden="true" className="text-[var(--color-muted)]" />
            <p className="text-[12px] font-medium text-[var(--color-foreground)]">No available packages matched that search.</p>
            <p className="text-[11px] text-[var(--color-muted)]">Try a shorter name or the exact package ID.</p>
          </div>
        ) : <div className="mt-2 divide-y divide-[var(--color-border)]">{discover.data.results.map((result) => {
          const existing = catalog.data?.find((pkg) => pkg.package_manager === "WINGET" && pkg.package_id.toLowerCase() === result.package_id.toLowerCase());
          const importingThis = importDiscovered.isPending && importDiscovered.variables?.package_id === result.package_id && importDiscovered.variables?.source === result.source;
          return <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg px-2 py-2.5 transition hover:bg-[var(--color-surface-subtle)] motion-safe:duration-150" key={`${result.source}:${result.package_id}`}>
            <div className="flex min-w-0 items-center gap-3">
              <IconChip><Package size={16} /></IconChip>
              <div className="min-w-0">
                <strong className="block truncate text-[12px] text-[var(--color-foreground)]">{result.name}</strong>
                <span className="block break-all text-[12px] text-[var(--color-muted)]">{result.package_id}</span>
                <span className="mt-1 flex flex-wrap gap-1">
                  <MetaChip>{result.version ?? "Version unavailable"}</MetaChip>
                  <MetaChip>{result.source}</MetaChip>
                </span>
              </div>
            </div>
            {existing || result.catalog_status ? (
              <span className="inline-flex items-center gap-1.5 text-[12px] text-[var(--color-muted)]">
                In catalog
                <ApprovalBadge status={existing?.approval_status ?? result.catalog_status ?? ""} />
              </span>
            ) : result.source.toLowerCase() !== "winget" ? (
              <span className="inline-flex max-w-64 items-start gap-1.5 text-[12px] text-[var(--color-muted)]">
                <Ban size={13} aria-hidden="true" className="mt-px shrink-0" />
                Search only · client deployment currently uses the winget source
              </span>
            ) : (
              <Button disabled={importDiscovered.isPending} onClick={() => importDiscovered.mutate({ package_id: result.package_id, source: result.source, discovery_id: result.discovery_id })}>
                {importingThis ? <><Spinner />Adding…</> : <><PackagePlus size={13} aria-hidden="true" />Add for approval</>}
              </Button>
            )}
          </div>;
        })}</div>}
      </div>}
    </Panel>
    <Panel className="mb-4">
      <PanelTitle>Software approval catalog</PanelTitle>
      <p className="mt-1 max-w-3xl text-[12px] leading-relaxed text-[var(--color-muted)]">Only reviewed package identifiers can be deployed. Adding a package does not approve it.</p>
      <form className="mt-4 grid items-start gap-3 sm:grid-cols-2 xl:grid-cols-4" onSubmit={(event) => { event.preventDefault(); create.mutate(); }}>
        <label className={labelClass}>
          Application name
          <input className={inputClass} aria-label="Application name" placeholder="Application name" value={displayName} onChange={(event) => setDisplayName(event.target.value)} required />
        </label>
        <label className={labelClass}>
          Exact package ID
          <input className={inputClass} aria-label="Exact package ID" placeholder="Exact package ID" value={packageId} onChange={(event) => setPackageId(event.target.value)} required />
          <span className={helpClass}>The exact WinGet ID, copied character for character.</span>
        </label>
        <div className={labelClass}>
          <span id="catalog-package-manager-label">Package manager</span>
          <span className={`${inputClass} flex items-center gap-1.5 bg-[var(--color-surface-subtle)] font-medium`} aria-label="Package manager" aria-labelledby="catalog-package-manager-label">
            <Package size={13} aria-hidden="true" className="text-[var(--color-muted)]" />
            WinGet Community
          </span>
        </div>
        <label className={labelClass}>
          Publisher <span className="font-normal text-[var(--color-muted)]">(optional)</span>
          <input className={inputClass} aria-label="Publisher" placeholder="Publisher (optional)" value={publisher} onChange={(event) => setPublisher(event.target.value)} />
        </label>
        <label className={`${labelClass} sm:col-span-2`}>
          Description <span className="font-normal text-[var(--color-muted)]">(optional)</span>
          <input className={inputClass} aria-label="Description" placeholder="Description (optional)" value={description} onChange={(event) => setDescription(event.target.value)} />
        </label>
        <label className={labelClass}>
          Version policy
          <select className={inputClass} aria-label="Version policy" value={policy} onChange={(event) => setPolicy(event.target.value as typeof policy)}><option value="LATEST">Latest</option><option value="PINNED">Pinned</option><option value="SELECTABLE">Selectable</option></select>
          {policy === "LATEST" && <span className={helpClass}>Always installs the newest available version.</span>}
          {policy === "PINNED" && <span className={helpClass}>Only the approved version below can be deployed.</span>}
        </label>
        {policy === "PINNED" && (
          <label className={labelClass}>
            Pinned version
            <input className={inputClass} aria-label="Pinned version" placeholder="Pinned version" value={version} onChange={(event) => setVersion(event.target.value)} required />
          </label>
        )}
        {policy === "SELECTABLE" && <p className="self-center rounded-lg bg-[var(--color-primary-soft)] px-2.5 py-2 text-[12px] text-[var(--color-foreground)]">Administrators choose a validated version when creating each install job.</p>}
        <fieldset className="grid content-start gap-1">
          <legend className="text-[12px] font-medium text-[var(--color-foreground)]">Supported scope</legend>
          <div className="flex flex-wrap gap-1.5 pt-0.5">
            {(["MACHINE", "USER"] as const).map((value) => {
              const checked = scopes.includes(value);
              return (
                <label
                  key={value}
                  className={`flex cursor-pointer items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] font-medium transition has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-[var(--color-primary-soft)] motion-safe:duration-150 ${checked ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]" : "border-[var(--color-border)] bg-[var(--color-surface)] text-[var(--color-muted)] hover:border-[var(--color-primary)]"}`}
                >
                  <input type="checkbox" className="h-3.5 w-3.5 accent-[var(--color-primary)]" checked={checked} onChange={() => toggleScope(value)} />
                  {value}
                </label>
              );
            })}
          </div>
          {!scopes.length && <span className="text-[11px] font-medium text-[var(--color-danger)]">Select at least one scope.</span>}
        </fieldset>
        <div className="self-end">
          <Button className="bg-[var(--color-primary)] text-white hover:opacity-90" disabled={create.isPending || !scopes.length || (policy === "PINNED" && !version.trim())}>
            {create.isPending ? <><Spinner />Adding…</> : <><PackagePlus size={13} aria-hidden="true" />Add for review</>}
          </Button>
        </div>
      </form>
      {create.isError && <QueryError error={create.error} />}
    </Panel>
    <Panel className="mb-4">
      <PanelTitle aside={catalog.data ? (
        <span className="flex flex-wrap items-center gap-1.5 text-[12px] font-normal text-[var(--color-muted)]">
          <MetaChip>{entries.length} shown</MetaChip>
          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--color-success-soft)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-success)]"><BadgeCheck size={11} aria-hidden="true" />{approvedCount} approved</span>
          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--color-warning-soft)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-warning)]"><Clock3 size={11} aria-hidden="true" />{pendingCount} pending</span>
        </span>
      ) : undefined}>Catalog entries</PanelTitle>
      <div className="my-3 flex flex-wrap items-end gap-2">
        <label className={`${labelClass} min-w-56 flex-1 sm:max-w-sm`}>
          Search catalog entries
          <span className="relative block">
            <Search size={14} aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" />
            <input className={`${inputClass} pl-8 pr-8`} aria-label="Search catalog entries" placeholder="Search name or package ID" value={search} onChange={(event) => setSearch(event.target.value)} />
            {search && (
              <button
                type="button"
                aria-label="Clear catalog search"
                onClick={() => setSearch("")}
                className="absolute right-1.5 top-1/2 grid h-6 w-6 -translate-y-1/2 place-items-center rounded-md text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary-soft)] motion-safe:duration-150"
              >
                <X size={13} aria-hidden="true" />
              </button>
            )}
          </span>
        </label>
        <label className={labelClass}>
          Package manager
          <select className={`${inputClass} w-auto min-w-36`} aria-label="Filter catalog manager" value={managerFilter} onChange={(event) => setManagerFilter(event.target.value as typeof managerFilter)}><option value="ALL">All managers</option><option value="WINGET">WinGet</option><option value="GUI">GUI installer</option></select>
        </label>
      </div>
      {catalog.isError && <QueryError error={catalog.error} />}
      {catalog.isLoading ? <Loading label="Loading package catalog…" /> : entries.length === 0 ? (
        <div className="grid place-items-center gap-1 rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-4 py-8 text-center">
          <PackageSearch size={22} aria-hidden="true" className="text-[var(--color-muted)]" />
          <p className="text-[12px] font-medium text-[var(--color-foreground)]">No catalog entries found.</p>
          <p className="max-w-sm text-[11px] text-[var(--color-muted)]">{search || managerFilter !== "ALL" ? "Nothing matches the current search and filter. Clear them to see every entry." : "Discover a WinGet package above or add one manually to start the approval catalog."}</p>
          {(search || managerFilter !== "ALL") && (
            <button
              type="button"
              onClick={() => { setSearch(""); setManagerFilter("ALL"); }}
              className="mt-1 rounded-lg px-2 py-1 text-[12px] font-semibold text-[var(--color-primary)] outline-none transition hover:bg-[var(--color-primary-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary-soft)] motion-safe:duration-150"
            >
              Clear search and filter
            </button>
          )}
        </div>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {entries.map((pkg) => {
            const approvingThis = approve.isPending && approve.variables === pkg.id;
            const revokingThis = revoke.isPending && revoke.variables === pkg.id;
            const rejectingThis = reject.isPending && reject.variables === pkg.id;
            return (
              <article
                key={pkg.id}
                className="flex min-w-0 flex-col gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3.5 shadow-sm transition hover:border-[color-mix(in_srgb,var(--color-primary)_45%,var(--color-border))] hover:shadow motion-safe:duration-150"
              >
                <div className="flex min-w-0 items-start gap-3">
                  <IconChip><Package size={16} /></IconChip>
                  <div className="min-w-0 flex-1">
                    <strong className="block truncate text-[13px] text-[var(--color-foreground)]" title={pkg.display_name}>{pkg.display_name}</strong>
                    <span className="block break-all text-[12px] text-[var(--color-muted)]">{pkg.package_id}</span>
                  </div>
                  <ApprovalBadge status={pkg.approval_status} />
                </div>
                <div className="flex flex-wrap gap-1">
                  <MetaChip>{pkg.package_manager}</MetaChip>
                  <MetaChip>{pkg.source}</MetaChip>
                  <MetaChip>{pkg.version_policy}{pkg.approved_version ? ` ${pkg.approved_version}` : ""}</MetaChip>
                  {pkg.supported_scopes.map((scope) => <MetaChip key={scope}>{scope}</MetaChip>)}
                </div>
                <div className="grid gap-1 text-[12px] text-[var(--color-muted)]">
                  <span>{pkg.publisher || "Publisher unavailable"} · Scopes: {pkg.supported_scopes.join(", ")}</span>
                  {pkg.description && <span className="leading-relaxed">{pkg.description}</span>}
                  <span className="font-semibold">Review status: {pkg.approval_status}</span>
                </div>
                <div className="mt-auto flex flex-wrap gap-2 border-t border-[var(--color-border)] pt-3">
                  {pkg.approved ? (
                    <Button className={dangerButtonClass} disabled={revoke.isPending} onClick={() => revoke.mutate(pkg.id)}>
                      {revokingThis ? <><Spinner />Revoking…</> : <><Ban size={13} aria-hidden="true" />Revoke approval</>}
                    </Button>
                  ) : pkg.package_manager !== "WINGET" ? (
                    <span className="inline-flex items-start gap-1.5 text-[12px] text-[var(--color-muted)]">
                      <Ban size={13} aria-hidden="true" className="mt-px shrink-0" />
                      This package manager is not available for new deployments.
                    </span>
                  ) : (
                    <>
                      <Button className="bg-[var(--color-primary)] text-white hover:opacity-90" disabled={approve.isPending} onClick={() => approve.mutate(pkg.id)}>
                        {approvingThis ? <><Spinner />Approving…</> : <><BadgeCheck size={13} aria-hidden="true" />Approve package</>}
                      </Button>
                      {pkg.approval_status !== "REJECTED" && (
                        <Button className={dangerButtonClass} disabled={reject.isPending} onClick={() => reject.mutate(pkg.id)}>
                          {rejectingThis ? <><Spinner />Rejecting…</> : <><XCircle size={13} aria-hidden="true" />Reject</>}
                        </Button>
                      )}
                    </>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
      {(approve.isError || revoke.isError || reject.isError) && (
        <p role="alert" className="mt-3 flex items-start gap-1.5 rounded-lg bg-[var(--color-danger-soft)] px-2.5 py-2 text-[12px] font-medium text-[var(--color-danger)]">
          <AlertTriangle size={13} aria-hidden="true" className="mt-px shrink-0" />
          <span>{approve.error?.message ?? revoke.error?.message ?? reject.error?.message}</span>
        </p>
      )}
    </Panel>
  </>;
}
