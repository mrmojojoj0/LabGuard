import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clipboard,
  Copy,
  KeyRound,
  Loader2,
  Lock,
  Monitor,
  Search,
  ShieldAlert,
  UserRoundCheck,
  X,
} from "lucide-react";
import { enrollmentApi } from "./api";
import {
  Button,
  PageHeader,
  Panel,
  PanelTitle,
  QueryError,
  Skeleton,
} from "../../components/ui";
import { canManageLabs } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import { useToast } from "../../components/Toast";

export function EnrollmentPage() {
  const { admin } = useAuth();
  const toast = useToast();
  const allowed = canManageLabs(admin?.role);
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["enrollment"],
    queryFn: enrollmentApi.pending,
  });
  const [confirm, setConfirm] = useState<{
    id: string;
    name: string;
    action: "approve" | "reject";
  } | null>(null);
  const [assigned, setAssigned] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [messageKind, setMessageKind] = useState<"success" | "error">(
    "success",
  );
  const [copied, setCopied] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [confirmHideCode, setConfirmHideCode] = useState(false);
  const [search, setSearch] = useState("");
  const cancelRef = useRef<HTMLButtonElement | null>(null);

  const pendingCount = query.data?.length ?? 0;
  const visibleDevices = (query.data ?? []).filter((device) => {
    const term = search.trim().toLowerCase();
    if (!term) return true;
    return (
      device.hostname.toLowerCase().includes(term) ||
      device.id.toLowerCase().includes(term)
    );
  });
  const confirmDevice = confirm
    ? query.data?.find((device) => device.id === confirm.id)
    : undefined;

  const refresh = () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: ["enrollment"] }),
      qc.invalidateQueries({ queryKey: ["devices"] }),
    ]);

  const decide = useMutation({
    mutationFn: () =>
      confirm?.action === "approve"
        ? enrollmentApi.approve(confirm.id, assigned)
        : enrollmentApi.reject(confirm!.id),
    onSuccess: async () => {
      const text =
        confirm?.action === "approve"
          ? "Device approved."
          : "Enrollment request rejected.";
      setMessageKind("success");
      setMessage(text);
      toast(text);
      setConfirm(null);
      setAssigned("");
      await refresh();
    },
    onError: (e: Error) => {
      setMessageKind("error");
      setMessage(e.message);
      toast(e.message, "error");
    },
  });

  const makeCode = useMutation({
    mutationFn: enrollmentApi.createCode,
    onSuccess: (result) => {
      setCode(result.code);
      setCopied(false);
      setConfirmHideCode(false);
      setMessageKind("success");
      setMessage(
        "Enrollment code created. Copy it now; the server only reveals it once.",
      );
    },
    onError: (e: Error) => {
      setMessageKind("error");
      setMessage(e.message);
      toast(e.message, "error");
    },
  });

  // Success banners clear themselves; errors stay until dismissed.
  useEffect(() => {
    if (!message || messageKind !== "success") return;
    const timer = window.setTimeout(() => setMessage(""), 6000);
    return () => window.clearTimeout(timer);
  }, [message, messageKind]);

  // "Copied" feedback resets so the button never looks stuck.
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  useEffect(() => {
    if (!copiedId) return;
    const timer = window.setTimeout(() => setCopiedId(null), 2000);
    return () => window.clearTimeout(timer);
  }, [copiedId]);

  // Reject focuses Cancel (safe default); approve focuses the name input
  // via autoFocus on the input itself.
  useEffect(() => {
    if (confirm?.action === "reject") cancelRef.current?.focus();
  }, [confirm]);

  useEffect(() => {
    if (!confirm) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !decide.isPending) setConfirm(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirm, decide.isPending]);

  const copyText = async (text: string, onCopied: () => void) => {
    try {
      await navigator.clipboard.writeText(text);
      onCopied();
    } catch {
      toast("Could not copy. Select the text and copy it manually.", "error");
    }
  };

  const submitConfirm = (event: FormEvent) => {
    event.preventDefault();
    if (decide.isPending) return;
    if (confirm?.action === "approve" && !assigned.trim()) return;
    decide.mutate();
  };

  const hideCode = () => {
    setCode(null);
    setCopied(false);
    setConfirmHideCode(false);
  };

  return (
    <>
      <PageHeader
        eyebrow="DEVICE ONBOARDING"
        title="Enrollment requests"
        description="New computers waiting for your approval before they can join a lab."
        action={
          <div className="flex flex-wrap items-center gap-2">
            {!query.isLoading && (
              <span
                className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-semibold ${
                  pendingCount > 0
                    ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"
                    : "bg-[var(--color-success-soft)] text-[var(--color-success)]"
                }`}
              >
                <span className="h-2 w-2 rounded-full bg-current" />
                {pendingCount === 0
                  ? "Nothing waiting"
                  : `${pendingCount} waiting for approval`}
              </span>
            )}
            {allowed && (
              <span
                title={
                  code
                    ? "Generating a new code replaces the one shown below"
                    : undefined
                }
              >
                <Button
                  className="bg-[var(--color-primary)] text-white hover:brightness-110"
                  disabled={makeCode.isPending}
                  onClick={() => makeCode.mutate()}
                >
                  {makeCode.isPending ? (
                    <Loader2
                      size={16}
                      className="motion-safe:animate-spin"
                      aria-hidden="true"
                    />
                  ) : (
                    <KeyRound size={16} aria-hidden="true" />
                  )}
                  {makeCode.isPending
                    ? "Creating…"
                    : code
                      ? "New code"
                      : "Generate code"}
                </Button>
              </span>
            )}
          </div>
        }
      />

      {query.isError && <QueryError error={query.error} />}

      {!allowed && !query.isLoading && (
        <div className="mb-3.5 flex items-center gap-2.5 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3.5 py-3 text-[12px] text-[var(--color-muted)]">
          <Lock size={15} className="shrink-0" aria-hidden="true" />
          <span>
            You can see who's waiting, but approving or rejecting needs Lab
            Admin access.
          </span>
        </div>
      )}

      {message && (
        <div
          className={`mb-3.5 flex items-start gap-2.5 rounded-xl border px-3.5 py-3 text-[12px] leading-relaxed ${
            messageKind === "error"
              ? "border-red-200 bg-red-50 text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
              : "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300"
          }`}
          role={messageKind === "error" ? "alert" : "status"}
        >
          {messageKind === "error" ? (
            <AlertTriangle
              size={15}
              className="mt-0.5 shrink-0"
              aria-hidden="true"
            />
          ) : (
            <CheckCircle2
              size={15}
              className="mt-0.5 shrink-0"
              aria-hidden="true"
            />
          )}
          <span className="min-w-0 flex-1">{message}</span>
          <button
            type="button"
            className="grid h-6 w-6 shrink-0 place-items-center rounded-md border-0 bg-transparent text-inherit hover:bg-black/5 dark:hover:bg-white/10"
            onClick={() => setMessage("")}
            aria-label="Dismiss message"
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      )}

      {code && (
        <Panel className="mb-3.5 border-2 border-dashed border-[var(--color-primary)] bg-[var(--color-primary-soft)]">
          <div className="flex flex-wrap items-center gap-4">
            <div className="grid h-11 w-11 shrink-0 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
              <KeyRound size={21} aria-hidden="true" />
            </div>
            <div className="min-w-0 flex-1">
              <strong className="block text-[13px] font-semibold text-[var(--color-foreground)]">
                One-time enrollment code
              </strong>
              <p className="my-1 select-all break-all font-mono text-xl font-bold tracking-[0.18em] text-[var(--color-foreground)]">
                {code}
              </p>
              <small className="flex items-center gap-1.5 text-[12px] font-medium text-[var(--color-warning)]">
                <AlertTriangle size={13} aria-hidden="true" />
                Shown once — copy it before closing. Share it securely with
                the device operator.
              </small>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button
                className={
                  copied
                    ? "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300"
                    : "bg-[var(--color-primary)] text-white hover:brightness-110"
                }
                onClick={() => void copyText(code, () => setCopied(true))}
              >
                {copied ? (
                  <Check size={15} aria-hidden="true" />
                ) : (
                  <Clipboard size={15} aria-hidden="true" />
                )}
                {copied ? "Copied" : "Copy code"}
              </Button>
              <button
                type="button"
                className="grid h-9 w-9 place-items-center rounded-lg border-0 bg-transparent text-[var(--color-muted)] hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)]"
                onClick={() =>
                  copied ? hideCode() : setConfirmHideCode(true)
                }
                aria-label="Hide code"
                title="Hide code"
              >
                <X size={17} aria-hidden="true" />
              </button>
            </div>
          </div>
          {confirmHideCode && (
            <div
              className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-[12px] text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200"
              role="alert"
            >
              <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />
              <span className="min-w-0 flex-1">
                Hide without copying? This code can't be shown again.
              </span>
              <Button onClick={() => setConfirmHideCode(false)}>
                Keep showing
              </Button>
              <Button
                className="border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
                onClick={hideCode}
              >
                Hide anyway
              </Button>
            </div>
          )}
        </Panel>
      )}

      <Panel>
        <PanelTitle
          aside={
            <span className="rounded-full bg-[var(--color-primary-soft)] px-2 py-1 text-[12px] font-semibold text-[var(--color-primary)]">
              {pendingCount} pending
            </span>
          }
        >
          Waiting for approval
        </PanelTitle>

        {query.isLoading ? (
          <Skeleton rows={4} />
        ) : pendingCount ? (
          <>
            {pendingCount > 6 && (
              <label className="relative mb-3 block max-w-sm">
                <Search
                  size={15}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--color-muted)]"
                  aria-hidden="true"
                />
                <input
                  className="h-9 w-full rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-surface)] pl-9 pr-8 text-[13px] text-[var(--color-foreground)] outline-none focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary)]/25"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Search by computer name or ID…"
                  aria-label="Search waiting devices"
                />
                {search && (
                  <button
                    type="button"
                    className="absolute right-1.5 top-1/2 grid h-6 w-6 -translate-y-1/2 place-items-center rounded-md border-0 bg-transparent text-[var(--color-muted)] hover:bg-[var(--color-surface-subtle)]"
                    onClick={() => setSearch("")}
                    aria-label="Clear search"
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                )}
              </label>
            )}

            {visibleDevices.length ? (
              <ul className="divide-y divide-[var(--color-border)]">
                {visibleDevices.map((device) => (
                  <li
                    key={device.id}
                    className="flex flex-wrap items-center gap-3 py-3 first:pt-1 last:pb-1"
                  >
                    <span className="relative grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                      <Monitor size={19} aria-hidden="true" />
                      <span
                        className="absolute -bottom-0.5 -right-0.5 h-3 w-3 rounded-full border-2 border-[var(--color-surface)] bg-slate-400"
                        title="Waiting for approval"
                      />
                      <span className="sr-only">Waiting for approval</span>
                    </span>
                    <div className="min-w-0 flex-1">
                      <strong className="block truncate text-[13px] font-semibold text-[var(--color-foreground)]">
                        {device.hostname}
                      </strong>
                      <span className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-[var(--color-muted)]">
                        <span>
                          {device.agent_version
                            ? `Version ${device.agent_version}`
                            : "Version unknown"}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span className="inline-flex items-center gap-1 font-mono">
                          ID {device.id.slice(0, 8)}…
                          <button
                            type="button"
                            className="grid h-5 w-5 place-items-center rounded border-0 bg-transparent text-[var(--color-muted)] hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-primary)]"
                            onClick={() =>
                              void copyText(device.id, () =>
                                setCopiedId(device.id),
                              )
                            }
                            aria-label={`Copy device ID for ${device.hostname}`}
                            title="Copy full device ID"
                          >
                            {copiedId === device.id ? (
                              <Check
                                size={12}
                                className="text-[var(--color-success)]"
                                aria-hidden="true"
                              />
                            ) : (
                              <Copy size={12} aria-hidden="true" />
                            )}
                          </button>
                        </span>
                      </span>
                    </div>
                    {allowed && (
                      <div className="flex shrink-0 gap-2">
                        <Button
                          className="bg-emerald-600 text-white hover:bg-emerald-500"
                          onClick={() => {
                            setConfirm({
                              id: device.id,
                              name: device.hostname,
                              action: "approve",
                            });
                            setAssigned(device.hostname);
                          }}
                        >
                          <Check size={14} aria-hidden="true" /> Approve
                        </Button>
                        <Button
                          className="border-transparent text-red-600 hover:border-red-200 hover:bg-red-50 dark:text-red-400 dark:hover:border-red-900 dark:hover:bg-red-950/30"
                          onClick={() =>
                            setConfirm({
                              id: device.id,
                              name: device.hostname,
                              action: "reject",
                            })
                          }
                        >
                          <X size={14} aria-hidden="true" /> Reject
                        </Button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <div className="flex flex-col items-center gap-2 p-8 text-center">
                <span className="grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-surface-subtle)] text-[var(--color-muted)]">
                  <Search size={20} aria-hidden="true" />
                </span>
                <strong className="text-[13px] text-[var(--color-foreground)]">
                  No matches for “{search.trim()}”
                </strong>
                <span className="text-[12px] text-[var(--color-muted)]">
                  Try a different computer name or ID.
                </span>
                <Button onClick={() => setSearch("")}>Clear search</Button>
              </div>
            )}
          </>
        ) : (
          <div className="flex flex-col items-center gap-2 p-10 text-center">
            <span className="grid h-12 w-12 place-items-center rounded-full bg-[var(--color-success-soft)] text-[var(--color-success)]">
              <UserRoundCheck size={22} aria-hidden="true" />
            </span>
            <strong className="text-sm text-[var(--color-foreground)]">
              All caught up
            </strong>
            <span className="max-w-sm text-[12px] leading-relaxed text-[var(--color-muted)]">
              No computers are waiting for approval. New requests will appear
              here.
            </span>
          </div>
        )}
      </Panel>

      {confirm && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4 backdrop-blur-sm"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !decide.isPending)
              setConfirm(null);
          }}
        >
          <section
            className="w-full max-w-[440px] rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="confirm-title"
            aria-describedby="confirm-description"
          >
            <span
              className={`mb-3 grid h-10 w-10 place-items-center rounded-xl ${
                confirm.action === "reject"
                  ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"
                  : "bg-[var(--color-success-soft)] text-[var(--color-success)]"
              }`}
            >
              {confirm.action === "reject" ? (
                <ShieldAlert size={21} aria-hidden="true" />
              ) : (
                <UserRoundCheck size={21} aria-hidden="true" />
              )}
            </span>
            <h2
              id="confirm-title"
              className="text-lg font-bold text-[var(--color-foreground)]"
            >
              {confirm.action === "approve"
                ? "Approve this computer?"
                : "Reject this request?"}
            </h2>
            <div className="mt-3 inline-flex max-w-full items-center gap-2 rounded-full border border-[var(--color-border)] bg-[var(--color-surface-subtle)] py-1 pl-1.5 pr-3 text-[12px] text-[var(--color-muted)]">
              <span className="relative grid h-6 w-6 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                <Monitor size={14} aria-hidden="true" />
                <span className="absolute -bottom-0.5 -right-0.5 h-2 w-2 rounded-full border border-[var(--color-surface)] bg-slate-400" />
              </span>
              <strong className="truncate font-semibold text-[var(--color-foreground)]">
                {confirm.name}
              </strong>
              {confirmDevice?.agent_version && (
                <span className="shrink-0">
                  · Version {confirmDevice.agent_version}
                </span>
              )}
            </div>
            <p
              id="confirm-description"
              className="my-3 text-sm leading-relaxed text-[var(--color-muted)]"
            >
              {confirm.action === "approve"
                ? "Give it a name, then it can join a lab and be managed from LabGuard."
                : "This computer won't be allowed to join. This can't be undone — it would need to request approval again."}
            </p>
            <form onSubmit={submitConfirm}>
              {confirm.action === "approve" && (
                <label className="flex flex-col gap-1.5 text-xs font-semibold text-[var(--color-muted)]">
                  Computer name
                  <input
                    className="h-10 rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-3 text-sm font-normal text-[var(--color-foreground)] outline-none focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary)]/25"
                    autoFocus
                    value={assigned}
                    onChange={(e) => setAssigned(e.target.value)}
                    maxLength={100}
                    placeholder="e.g. Lab 2 · PC 14"
                  />
                  <span className="font-normal leading-relaxed">
                    This is the name shown for the computer across LabGuard.
                  </span>
                </label>
              )}
              <div className="mt-5 flex justify-end gap-2">
                <button
                  ref={cancelRef}
                  type="button"
                  className="inline-flex h-9 items-center rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-3.5 text-[13px] font-semibold text-[var(--color-foreground)] hover:bg-[var(--color-surface-subtle)] disabled:opacity-50"
                  disabled={decide.isPending}
                  onClick={() => setConfirm(null)}
                >
                  Cancel
                </button>
                <Button
                  type="submit"
                  className={
                    confirm.action === "reject"
                      ? "bg-[var(--color-danger)] text-white hover:brightness-110"
                      : "bg-emerald-600 text-white hover:bg-emerald-500"
                  }
                  disabled={
                    decide.isPending ||
                    (confirm.action === "approve" && !assigned.trim())
                  }
                >
                  {decide.isPending ? (
                    <Loader2
                      size={15}
                      className="motion-safe:animate-spin"
                      aria-hidden="true"
                    />
                  ) : confirm.action === "approve" ? (
                    <Check size={15} aria-hidden="true" />
                  ) : (
                    <X size={15} aria-hidden="true" />
                  )}
                  {decide.isPending
                    ? "Saving…"
                    : confirm.action === "approve"
                      ? "Approve computer"
                      : "Reject request"}
                </Button>
              </div>
            </form>
          </section>
        </div>
      )}
    </>
  );
}
