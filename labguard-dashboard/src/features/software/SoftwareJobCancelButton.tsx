import { useEffect, useId, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, XCircle } from "lucide-react";
import { Button } from "../../components/ui";
import { useToast } from "../../components/Toast";
import type { SoftwareJob } from "../../lib/types";
import { softwareApi } from "./api";

const ACTIVE_JOB_STATES = new Set(["PENDING", "DISPATCHED", "RUNNING"]);

export function SoftwareJobCancelButton({
  job,
  canCancel = true,
}: {
  job: Pick<SoftwareJob, "id" | "device_id" | "action" | "package_id" | "status" | "started_at">;
  canCancel?: boolean;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  const triggerRef = useRef<HTMLSpanElement>(null);
  const dismissRef = useRef<HTMLSpanElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  const cancel = useMutation({
    mutationFn: () => softwareApi.cancelJob(job.id),
    onSuccess: (cancelled) => {
      void queryClient.invalidateQueries({ queryKey: ["software-jobs"] });
      void queryClient.invalidateQueries({ queryKey: ["software-jobs", job.device_id] });
      if (cancelled.cancel_delivered) {
        toast("Cancellation sent to the device.");
      } else if (job.started_at) {
        toast("The job was marked cancelled, but the device did not receive the stop signal.", "error");
      } else {
        toast("Software job cancelled before it started.");
      }
    },
    onError: (error: Error) => toast(`Could not cancel software job. ${error.message}`, "error"),
  });

  const closeConfirm = () => {
    if (cancel.isPending) return;
    setConfirming(false);
    triggerRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
  };

  // Focus the safe "Keep job" action when the dialog opens, and let
  // Escape dismiss it (unless a cancellation is already in flight).
  useEffect(() => {
    if (!confirming) return;
    dismissRef.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !cancel.isPending) {
        setConfirming(false);
        triggerRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [confirming, cancel.isPending]);

  if (!canCancel || cancel.isSuccess || !ACTIVE_JOB_STATES.has(job.status)) return null;
  return <>
    <span ref={triggerRef} className="inline-flex">
      <Button
        className="border-[var(--color-danger)] bg-[var(--color-danger-soft)] text-[var(--color-danger)] transition hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-danger)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60"
        aria-label={`Cancel ${job.action.toLowerCase()} job for ${job.package_id}`}
        aria-haspopup="dialog"
        disabled={cancel.isPending}
        onClick={() => setConfirming(true)}
      >
        {cancel.isPending
          ? <Loader2 size={12} className="motion-safe:animate-spin" aria-hidden="true" />
          : <XCircle size={12} aria-hidden="true" />}
        {cancel.isPending ? "Cancelling…" : "Cancel"}
      </Button>
    </span>
    {confirming && <div
      className="fixed inset-0 z-[130] flex overflow-y-auto bg-slate-950/50 p-4 backdrop-blur-sm"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) closeConfirm();
      }}
    >
      <section
        className="m-auto w-full max-w-md rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
      >
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-[var(--color-danger-soft)] text-[var(--color-danger)]" aria-hidden="true">
            <XCircle size={18} />
          </span>
          <div className="min-w-0">
            <h2 id={titleId} className="break-words text-[15px] font-bold leading-snug text-[var(--color-foreground)]">
              Cancel this {job.action.toLowerCase()} job for {job.package_id}?
            </h2>
            <p id={descriptionId} className="mt-1.5 text-[12px] leading-relaxed text-[var(--color-muted)]">
              {job.started_at
                ? "A stop signal will be sent to the device. If the device does not receive it, the job may keep running there."
                : "This job has not started yet, so it will be cancelled before it runs on the device."}
            </p>
          </div>
        </div>
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <span ref={dismissRef} className="inline-flex">
            <Button
              className="transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={cancel.isPending}
              onClick={closeConfirm}
            >
              Keep job
            </Button>
          </span>
          <Button
            className="border-[var(--color-danger)] bg-[var(--color-danger)] text-white transition hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-danger)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60"
            aria-label={`Confirm cancelling ${job.action.toLowerCase()} job for ${job.package_id}`}
            disabled={cancel.isPending}
            onClick={() => cancel.mutate()}
          >
            {cancel.isPending
              ? <Loader2 size={13} className="motion-safe:animate-spin" aria-hidden="true" />
              : <XCircle size={13} aria-hidden="true" />}
            {cancel.isPending ? "Cancelling…" : "Cancel job"}
          </Button>
        </div>
      </section>
    </div>}
  </>;
}
