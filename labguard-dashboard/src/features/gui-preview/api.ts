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
    operation?: "INSTALL" | "UNINSTALL";
    package_id?: string;
    display_name?: string;
    publisher?: string | null;
    version?: string | null;
    filename?: string;
    sha256?: string;
    entry_key?: string;
    architecture?: string;
    installation_scope?: string;
    uninstaller_type?: "MSI" | "EXE";
  };
  snapshot: {
    title?: string;
    window_title?: string;
    component_count?: number;
    component_limit_reached?: boolean;
    component_data_compacted?: boolean;
    component_tree?: unknown;
  };
  status: string;
  created_at: string;
  expires_at: string;
  answered_at: string | null;
};

type GuiInteractionDecision = {
  schema_version: 1 | 2;
  request_id: string;
  job_id: string;
  session_id: string;
  capture_id: string;
  ui_signature: string;
  interaction_sequence: Array<{
    sequence: number;
    control_id: string;
    control_type: "Button" | "CheckBox" | "RadioButton" | "Edit";
    text: string;
    current_state: string;
    action: "none" | "click" | "set_state" | "select" | "set_text";
    desired_state?: "checked" | "unchecked" | "selected";
    text_value?: string;
  }>;
  expected_transition: boolean;
  status: "approved" | "manual" | "ignored";
};

export type GuiCacheAction = {
  sequence: number;
  control_id: string;
  control_type: "Button" | "CheckBox" | "RadioButton";
  text: string;
  current_state: string;
  action: "none" | "click" | "set_state" | "select";
  desired_state?: "checked" | "unchecked" | "selected" | null;
};

export type GuiCacheEntry = {
  fingerprint: string;
  installer_identity?: Record<string, string | null> | null;
  // Stored entries can predate the current cache schema or contain incomplete
  // data, so consumers must validate the action before editing it.
  action?: {
    schema_version?: number;
    status?: string;
    ui_signature?: string;
    expected_transition?: boolean;
    interaction_sequence?: unknown;
  } | null;
  validation_status: "VALID" | "INVALID" | string;
  success_count: number;
  failure_count: number;
  created_at: string;
  last_used_at: string | null;
  valid_until: string | null;
};

export type GuiCacheUpdate = {
  schema_version: 1;
  status: "approved";
  ui_signature: string;
  expected_transition: boolean;
  interaction_sequence: GuiCacheAction[];
};

export const guiInteractionsApi = {
  list: () => api<{ items: GuiInteractionRequest[] }>("/software/gui/interactions"),
  decide: (requestId: string, decision: GuiInteractionDecision) =>
    api<GuiInteractionRequest & { dispatched: boolean }>(
      `/software/gui/interactions/${requestId}/decision`,
      json("POST", decision),
    ),
};

export const guiCacheApi = {
  list: (limit = 100, offset = 0, search = "") => {
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (search.trim()) params.set("search", search.trim());
    return api<{ items: GuiCacheEntry[]; total: number; all_total: number }>(
      `/software/gui/cache?${params.toString()}`,
    );
  },
  update: (fingerprint: string, action: GuiCacheUpdate) =>
    api<GuiCacheEntry>(
      `/software/gui/cache/${fingerprint}`,
      json("PUT", action),
    ),
  remove: (fingerprint: string) => api<{ deleted: number }>(
    `/software/gui/cache/${fingerprint}`,
    json("DELETE"),
  ),
  clear: () => api<{ deleted: number }>(
    "/software/gui/cache",
    json("DELETE"),
  ),
};
