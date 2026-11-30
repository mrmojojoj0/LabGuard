import { api, json } from "../../lib/api";

export type GuiInteractionRequest = {
  id: string;
  job_id: string;
  device_id: string;
  session_id: string;
  capture_id: string;
  ui_signature: string;
  reason: string;
  installer_identity: {
    filename: string;
    sha256: string;
  };
  snapshot: {
    window_title?: string;
    component_tree?: unknown;
  };
  status: string;
  created_at: string;
  expires_at: string;
  answered_at: string | null;
};

type GuiInteractionDecision = {
  schema_version: 1;
  request_id: string;
  job_id: string;
  session_id: string;
  capture_id: string;
  ui_signature: string;
  interaction_sequence: Array<{
    sequence: number;
    control_id: string;
    control_type: "Button" | "CheckBox" | "RadioButton";
    text: string;
    current_state: string;
    action: "none" | "click" | "set_state" | "select";
    desired_state?: "checked" | "unchecked" | "selected";
  }>;
  expected_transition: boolean;
  status: "approved" | "manual";
};

export const guiInteractionsApi = {
  list: () => api<{ items: GuiInteractionRequest[] }>("/software/gui/interactions"),
  decide: (requestId: string, decision: GuiInteractionDecision) =>
    api<GuiInteractionRequest & { dispatched: boolean }>(
      `/software/gui/interactions/${requestId}/decision`,
      json("POST", decision),
    ),
};
