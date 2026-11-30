import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, RefreshCw } from "lucide-react";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { guiInteractionsApi, type GuiInteractionRequest } from "./api";

type GuiComponent = {
  type?: string;
  name?: string;
  text?: string;
  control_id?: string;
  enabled?: boolean;
  selection_state?: string | null;
  children?: GuiComponent[];
};

type GuiControl = {
  control_id: string;
  control_type: "Button" | "CheckBox" | "RadioButton";
  text: string;
  current_state: string;
  enabled: boolean;
};

type ActionChoice = {
  action: "none" | "click" | "set_state" | "select";
  desired_state?: "checked" | "unchecked" | "selected";
};

const EMPTY_CHOICE: ActionChoice = { action: "none" };

function isInteractiveControlType(
  type: string | undefined,
): type is GuiControl["control_type"] {
  return type === "Button" || type === "CheckBox" || type === "RadioButton";
}

function controlsFor(request: GuiInteractionRequest): GuiControl[] {
  const controls: GuiControl[] = [];
  const tree = request.snapshot.component_tree;
  const visit = (component: GuiComponent) => {
    if (isInteractiveControlType(component.type)) {
      controls.push({
        control_id: component.control_id ?? "",
        control_type: component.type,
        text: component.text || component.name || "",
        current_state: component.type === "Button"
          ? component.enabled === true ? "enabled" : "disabled"
          : component.selection_state || "unknown",
        enabled: component.enabled !== false,
      });
    }
    for (const child of component.children ?? []) visit(child);
  };
  if (tree && typeof tree === "object") visit(tree as GuiComponent);
  return controls;
}

function initialChoice(control: GuiControl): ActionChoice {
  if (control.control_type === "Button" && control.enabled) return { action: "none" };
  if (control.control_type === "CheckBox") return { action: "none", desired_state: "checked" };
  if (control.control_type === "RadioButton") return { action: "none", desired_state: "selected" };
  return EMPTY_CHOICE;
}

export function GuiInteractionInbox() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [choices, setChoices] = useState<Record<string, Record<string, ActionChoice>>>({});
  const requests = useQuery({
    queryKey: ["gui-interactions", "PENDING"],
    queryFn: () => guiInteractionsApi.list(),
    refetchInterval: 3000,
  });
  const submit = useMutation({
    mutationFn: ({ request, status }: { request: GuiInteractionRequest; status: "approved" | "manual" }) => {
      const controls = controlsFor(request);
      const selected = choices[request.id] ?? {};
      const interaction_sequence = controls.map((control, index) => {
        const choice = status === "manual"
          ? EMPTY_CHOICE
          : selected[control.control_id] ?? initialChoice(control);
        return {
          sequence: index + 1,
          control_id: control.control_id,
          control_type: control.control_type,
          text: control.text,
          current_state: control.current_state,
          action: choice.action,
          ...(choice.action === "set_state" || choice.action === "select"
            ? { desired_state: choice.desired_state }
            : {}),
        };
      });
      return guiInteractionsApi.decide(request.id, {
        schema_version: 1,
        request_id: request.id,
        job_id: request.job_id,
        session_id: request.session_id,
        capture_id: request.capture_id,
        ui_signature: request.ui_signature,
        interaction_sequence,
        expected_transition: status === "approved" && interaction_sequence.some(
          (action) => action.control_type === "Button" && action.action === "click",
        ),
        status,
      });
    },
    onSuccess: async (result) => {
      setChoices((current) => {
        const next = { ...current };
        delete next[result.id];
        return next;
      });
      await queryClient.invalidateQueries({ queryKey: ["gui-interactions"] });
      toast(result.dispatched
        ? "Installer decision sent to the device."
        : "Decision saved; it will be delivered when the device reconnects.");
    },
    onError: (error: Error) => toast(`Could not submit installer decision. ${error.message}`, "error"),
  });

  const updateChoice = (requestId: string, controlId: string, choice: ActionChoice) => {
    setChoices((current) => ({
      ...current,
      [requestId]: { ...current[requestId], [controlId]: choice },
    }));
  };

  return (
    <Panel className="mb-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <PanelTitle>Installer interaction requests</PanelTitle>
          <p className="mb-0 mt-1 text-[10px] text-[var(--color-muted)]">
            Review the live captured controls. Decisions are tied to this exact installer page and run in tree order.
          </p>
        </div>
        <Button className="gap-2" onClick={() => void requests.refetch()} disabled={requests.isFetching}>
          <RefreshCw size={13} className={requests.isFetching ? "animate-spin" : ""} /> Refresh
        </Button>
      </div>
      {requests.isError && <div className="mt-3"><QueryError error={requests.error} /></div>}
      {requests.isLoading ? <Loading label="Loading pending installer requests..." /> : null}
      {requests.data?.items.length === 0 && (
        <p className="mb-0 mt-3 text-[10px] text-[var(--color-muted)]">No installer decisions are waiting.</p>
      )}
      <div className="mt-3 space-y-3">
        {requests.data?.items.map((request) => {
          const controls = controlsFor(request);
          const selected = choices[request.id] ?? {};
          const actionable = controls.filter((control) =>
            (selected[control.control_id] ?? initialChoice(control)).action !== "none",
          );
          const buttonPosition = actionable.findIndex((control) => control.control_type === "Button");
          const invalidOrder = buttonPosition >= 0 && buttonPosition !== actionable.length - 1;
          const missingIds = controls.some((control) => !control.control_id);
          return (
            <section key={request.id} className="rounded-lg border border-[var(--color-border)] p-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <strong className="text-[11px] text-[var(--color-foreground)]">
                    {request.snapshot.window_title || request.installer_identity.filename}
                  </strong>
                  <p className="mb-0 mt-1 text-[9px] text-[var(--color-muted)]">
                    {request.installer_identity.filename} · {request.reason.replaceAll("_", " ")} · capture {request.capture_id}
                  </p>
                </div>
                <span className="rounded bg-[var(--color-warning-soft)] px-2 py-1 text-[9px] font-semibold text-[var(--color-warning)]">
                  {request.status}
                </span>
              </div>
              {controls.length === 0 ? (
                <div className="mt-3 flex items-start gap-2 text-[10px] text-[var(--color-warning)]">
                  <AlertCircle size={14} className="mt-0.5 shrink-0" />
                  No buttons, checkboxes, or radio buttons were captured. Request manual interaction instead.
                </div>
              ) : (
                <ol className="mt-3 space-y-2">
                  {controls.map((control, index) => {
                    const choice = selected[control.control_id] ?? initialChoice(control);
                    return (
                      <li key={`${index}-${control.control_id}`} className="grid gap-2 rounded border border-[var(--color-border)] p-2 sm:grid-cols-[minmax(0,1fr)_140px_130px] sm:items-center">
                        <div className="min-w-0">
                          <span className="mr-2 text-[9px] text-[var(--color-muted)]">{index + 1}.</span>
                          <strong className="break-words text-[10px] text-[var(--color-foreground)]">{control.text || control.control_type}</strong>
                          <span className="ml-2 text-[9px] text-[var(--color-muted)]">{control.control_type} · {control.current_state}</span>
                        </div>
                        <select
                          aria-label={`${control.control_type} action ${index + 1}`}
                          className="h-8 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[9px] text-[var(--color-foreground)]"
                          value={choice.action}
                          disabled={!control.enabled || !control.control_id || submit.isPending}
                          onChange={(event) => {
                            const action = event.target.value as ActionChoice["action"];
                            updateChoice(request.id, control.control_id, {
                              action,
                              ...(action === "set_state"
                                ? { desired_state: choice.desired_state === "unchecked" ? "unchecked" : "checked" }
                                : action === "select" ? { desired_state: "selected" } : {}),
                            });
                          }}
                        >
                          <option value="none">No action</option>
                          {control.control_type === "Button" && <option value="click">Click</option>}
                          {control.control_type === "CheckBox" && <option value="set_state">Set state</option>}
                          {control.control_type === "RadioButton" && <option value="select">Select</option>}
                        </select>
                        {choice.action === "set_state" ? (
                          <select
                            aria-label={`Desired checkbox state ${index + 1}`}
                            className="h-8 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[9px] text-[var(--color-foreground)]"
                            value={choice.desired_state === "unchecked" ? "unchecked" : "checked"}
                            disabled={submit.isPending}
                            onChange={(event) => updateChoice(request.id, control.control_id, {
                              action: "set_state",
                              desired_state: event.target.value as "checked" | "unchecked",
                            })}
                          >
                            <option value="checked">Set checked</option>
                            <option value="unchecked">Set unchecked</option>
                          </select>
                        ) : <span className="text-[9px] text-[var(--color-muted)]">{choice.action === "select" ? "Desired: selected" : `ID ${control.control_id || "missing"}`}</span>}
                      </li>
                    );
                  })}
                </ol>
              )}
              {invalidOrder && (
                <p className="mb-0 mt-2 text-[9px] text-[var(--color-warning)]">
                  A button click must be the last selected action in the captured order.
                </p>
              )}
              {missingIds && (
                <p className="mb-0 mt-2 text-[9px] text-[var(--color-danger)]">
                  A control has no stable identifier. Automated approval is disabled for this capture.
                </p>
              )}
              <div className="mt-3 flex flex-wrap justify-end gap-2">
                <Button
                  disabled={submit.isPending}
                  onClick={() => submit.mutate({ request, status: "manual" })}
                >
                  Request manual interaction
                </Button>
                <Button
                  className="bg-[var(--color-primary)] text-white"
                  disabled={submit.isPending || controls.length === 0 || missingIds || invalidOrder || actionable.length === 0}
                  onClick={() => submit.mutate({ request, status: "approved" })}
                >
                  Approve selected actions
                </Button>
              </div>
            </section>
          );
        })}
      </div>
    </Panel>
  );
}
