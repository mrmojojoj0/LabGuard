import { useMutation, useQueryClient } from "@tanstack/react-query";
import { XCircle } from "lucide-react";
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

  if (!canCancel || cancel.isSuccess || !ACTIVE_JOB_STATES.has(job.status)) return null;
  return <Button
    className="border-red-200 text-red-700"
    aria-label={`Cancel ${job.action.toLowerCase()} job for ${job.package_id}`}
    disabled={cancel.isPending}
    onClick={() => {
      if (window.confirm(`Cancel this ${job.action.toLowerCase()} job for ${job.package_id}?`)) {
        cancel.mutate();
      }
    }}
  >
    <XCircle size={12} />{cancel.isPending ? "Cancelling…" : "Cancel"}
  </Button>;
}
