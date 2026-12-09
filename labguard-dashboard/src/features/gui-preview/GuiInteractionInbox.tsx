import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertCircle, Image as ImageIcon, Minus, Package, RefreshCw, Square, X } from "lucide-react";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { guiInteractionsApi, type GuiInteractionRequest } from "./api";

type GuiComponent = {
  type?: string;
  name?: string;
  text?: string;
  value?: string;
  control_id?: string;
  automation_id?: string;
  class_name?: string;
  is_password?: boolean;
  bounds?: { left?: number; top?: number; right?: number; bottom?: number; width?: number; height?: number } | null;
  progress?: { current?: number; minimum?: number; maximum?: number } | null;
  enabled?: boolean | string;
  visible?: boolean | string;
  selection_state?: string | number | boolean | null;
  children?: GuiComponent[];
};

type GuiEntry = {
  component: GuiComponent;
  radioGroup: string;
  depth: number;
};

type GuiControl = {
  control_id: string;
  control_type: "Button" | "CheckBox" | "RadioButton" | "Edit";
  text: string;
  current_state: string;
  enabled: boolean;
  visible: boolean;
  radio_group: string;
  window_action: "minimize" | "maximize" | "close" | null;
};

type ActionChoice = {
  action: "none" | "click" | "set_state" | "select" | "set_text";
  desired_state?: "checked" | "unchecked" | "selected";
  text_value?: string;
};

const EMPTY_CHOICE: ActionChoice = { action: "none" };

function isInteractiveControlType(
  type: string | undefined,
): type is GuiControl["control_type"] {
  return type === "Button" || type === "CheckBox" || type === "RadioButton" || type === "Edit";
}

function isVisible(component: GuiComponent): boolean {
  return component.visible !== false && component.visible !== "false";
}

function componentLabel(component: GuiComponent): string {
  return component.text?.trim() || component.name?.trim() || component.value?.trim() || "";
}

function compareSourcePosition(left: GuiComponent, right: GuiComponent): number {
  const a = left.bounds;
  const b = right.bounds;
  if (!a || !b || typeof a.top !== "number" || typeof b.top !== "number") return 0;
  return (a.top - b.top) || ((a.left ?? 0) - (b.left ?? 0));
}

function editFieldLabel(component: GuiComponent, entries: GuiEntry[], index: number): string {
  const field = component.bounds;
  if (field && typeof field.left === "number" && typeof field.top === "number") {
    const fieldRight = field.right ?? field.left + (field.width ?? 0);
    const fieldBottom = field.bottom ?? field.top + (field.height ?? 0);
    const fieldCenterY = (field.top + fieldBottom) / 2;
    const fieldCenterX = (field.left + fieldRight) / 2;
    const candidates = entries.flatMap(({ component: candidate }) => {
      const label = candidate.type === "Text" ? componentLabel(candidate) : "";
      const bounds = candidate.bounds;
      if (!label || !bounds || typeof bounds.left !== "number" || typeof bounds.top !== "number") return [];
      const right = bounds.right ?? bounds.left + (bounds.width ?? 0);
      const bottom = bounds.bottom ?? bounds.top + (bounds.height ?? 0);
      const centerY = (bounds.top + bottom) / 2;
      const centerX = (bounds.left + right) / 2;
      const horizontalGap = field.left - right;
      const verticalDistance = Math.abs(fieldCenterY - centerY);
      if (horizontalGap >= -12 && horizontalGap <= 240
        && verticalDistance <= Math.max(18, (field.height ?? 0) * 1.25)) {
        return [{ label, score: Math.max(0, horizontalGap) + verticalDistance * 4 }];
      }
      const verticalGap = field.top - bottom;
      const horizontalOverlap = Math.min(fieldRight, right) - Math.max(field.left, bounds.left);
      if (verticalGap >= -4 && verticalGap <= 36 && horizontalOverlap > 0) {
        return [{ label, score: 240 + Math.max(0, verticalGap) + Math.abs(fieldCenterX - centerX) }];
      }
      return [];
    });
    candidates.sort((a, b) => a.score - b.score);
    if (candidates[0]) return candidates[0].label;
  }
  return component.automation_id || (component.is_password === true
    ? `Password field ${index + 1}`
    : component.is_password === false
      ? `Text field ${index + 1}`
      : `Protected text field ${index + 1}`);
}

function windowActionFor(label: string): GuiControl["window_action"] {
  const normalized = label.trim().toLowerCase();
  if (/\bminimi[sz]e\b/.test(normalized)) return "minimize";
  if (/\b(maximi[sz]e|restore(?: down)?)\b/.test(normalized)) return "maximize";
  if (/\bclose\b/.test(normalized)) return "close";
  return null;
}

function collectEntries(request: GuiInteractionRequest): GuiEntry[] {
  const entries: GuiEntry[] = [];
  let groupNumber = 0;
  const tree = request.snapshot.component_tree;
  const visit = (component: GuiComponent, radioGroup: string, depth: number) => {
    const type = component.type || "Unknown";
    const nextGroup = ["Group", "RadioGroup"].includes(type)
      ? component.control_id || `group-${++groupNumber}`
      : radioGroup;
    entries.push({ component, radioGroup: nextGroup, depth });
    for (const child of component.children ?? []) {
      visit(child, nextGroup, depth + 1);
    }
  };
  if (tree && typeof tree === "object") visit(tree as GuiComponent, "root", 0);
  return entries;
}

function controlsFor(entries: GuiEntry[]): GuiControl[] {
  return entries.flatMap(({ component, radioGroup }) => {
    if (!isInteractiveControlType(component.type)) return [];
    const text = component.type === "Edit" ? "" : component.text || component.name || "";
    return [{
      control_id: component.control_id ?? "",
      control_type: component.type,
      text,
      current_state: component.type === "Button" || component.type === "Edit"
        ? component.enabled === true ? "enabled" : "disabled"
        : normalizeSelectionState(component.type, component.selection_state),
      enabled: component.type === "Edit"
        ? component.enabled === true
        : component.enabled !== false && component.enabled !== "false",
      visible: isVisible(component),
      radio_group: radioGroup,
      window_action: component.type === "Button" ? windowActionFor(text) : null,
    }];
  });
}

function normalizeSelectionState(
  controlType: "CheckBox" | "RadioButton",
  value: string | number | boolean | null | undefined,
): string {
  const kind = controlType === "CheckBox" ? "checkbox" : "radio";
  if (typeof value === "boolean") {
    return kind === "checkbox"
      ? value ? "checked" : "unchecked"
      : value ? "selected" : "not selected";
  }
  if (typeof value === "number") {
    if (value === 0) return kind === "checkbox" ? "unchecked" : "not selected";
    if (value === 1) return kind === "checkbox" ? "checked" : "selected";
    if (value === 2) return "indeterminate";
    return "unknown";
  }
  if (value == null) return "unknown";

  let state = value.trim().toLowerCase().replace(/[_.]+/g, " ").replace(/\s+/g, " ");
  state = state.replace(/\s*\(\s*[012]\s*\)\s*$/, "");
  state = state.replace(/^(?:toggle state|togglestate|togglepattern|selection item state)\s*/, "");
  if (["0", "false", "off", "unchecked", "not selected", "unselected"].includes(state)) {
    return kind === "checkbox" ? "unchecked" : "not selected";
  }
  if (["1", "true", "on", "checked", "selected"].includes(state)) {
    return kind === "checkbox" ? "checked" : "selected";
  }
  return ["2", "mixed", "indeterminate"].includes(state) ? "indeterminate" : "unknown";
}

function currentSelection(control: GuiControl): boolean {
  return ["checked", "selected", "on"].includes(control.current_state.toLowerCase());
}

function currentStateLabel(control: GuiControl): string {
  const state = control.current_state.trim().toLowerCase();
  if (control.control_type === "CheckBox") {
    if (["checked", "on", "selected"].includes(state)) return "Checked";
    if (["unchecked", "off", "not selected"].includes(state)) return "Unchecked";
    if (state === "indeterminate") return "Indeterminate";
  } else if (control.control_type === "RadioButton") {
    if (["selected", "checked", "on"].includes(state)) return "Selected";
    if (["not selected", "unchecked", "off"].includes(state)) return "Not selected";
  }
  return "Unknown";
}

function requestedStateLabel(control: GuiControl, choice: ActionChoice): string | null {
  if (control.control_type === "CheckBox" && choice.action === "set_state") {
    return choice.desired_state === "checked" ? "Checked" : "Unchecked";
  }
  if (control.control_type === "RadioButton" && choice.action === "select") {
    return "Selected";
  }
  return null;
}

function readableProductName(title: string, fallback: string): string {
  const cleaned = title
    .replace(/^\s*(?:setup|installer)\s*[-:]\s*/i, "")
    .replace(/\b(?:setup|installer|installation wizard)\b/gi, "")
    .replace(/\s{2,}/g, " ")
    .trim();
  return cleaned || fallback.replace(/\.(exe|msi|msix)$/i, "").replace(/[_-]+/g, " ") || "Installer";
}

function displayTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function progressValue(component: GuiComponent): number | null {
  const range = component.progress;
  if (range && typeof range.current === "number") {
    const minimum = range.minimum ?? 0;
    const maximum = range.maximum ?? 100;
    if (maximum > minimum) {
      return Math.max(0, Math.min(100, ((range.current - minimum) / (maximum - minimum)) * 100));
    }
  }
  const match = (component.value || component.text || "").match(/^\s*(\d+(?:\.\d+)?)\s*%?\s*$/);
  if (!match) return null;
  const parsed = Number(match[1]);
  return parsed >= 0 && parsed <= 100 ? parsed : null;
}

function controlChecked(
  control: GuiControl,
  allControls: GuiControl[],
  selected: Record<string, ActionChoice>,
): boolean {
  if (control.control_type === "CheckBox") {
    const choice = selected[control.control_id] ?? EMPTY_CHOICE;
    if (choice.action === "set_state") return choice.desired_state === "checked";
    return currentSelection(control);
  }
  if (control.control_type !== "RadioButton") return false;

  const selectedRadio = allControls.find((candidate) =>
    candidate.control_type === "RadioButton" &&
    candidate.radio_group === control.radio_group &&
    selected[candidate.control_id]?.action === "select",
  );
  return selectedRadio
    ? selectedRadio.control_id === control.control_id
    : currentSelection(control);
}

function InstallerRequestWindow({
  request,
  controls,
  entries,
  selected,
  submitPending,
  canApprove,
  onChoose,
  onManual,
  onIgnore,
  onApprove,
}: {
  request: GuiInteractionRequest;
  controls: GuiControl[];
  entries: GuiEntry[];
  selected: Record<string, ActionChoice>;
  submitPending: boolean;
  canApprove: boolean;
  onChoose: (control: GuiControl, choice: ActionChoice) => void;
  onManual: () => void;
  onIgnore: () => void;
  onApprove: () => void;
}) {
  const fallbackName = request.installer_identity.display_name
    || request.installer_identity.filename || "Selected software";
  const operationLabel = request.installer_identity.operation === "UNINSTALL" ? "uninstaller" : "installer";
  const title = request.snapshot.window_title || request.snapshot.title || fallbackName;
  const productName = readableProductName(title, fallbackName);
  const visibleEntries = entries.filter(({ component }) => isVisible(component));
  const contentTexts = visibleEntries
    .filter(({ component }) => component.type === "Text")
    .map(({ component }) => componentLabel(component))
    .filter((text, index, all) => text && text !== title && all.indexOf(text) === index);
  const heading = contentTexts[0] || title;
  const description = contentTexts[1] || `Captured ${operationLabel} screen preview.`;
  const detailTexts = contentTexts.slice(2);
  const docs = visibleEntries.filter(({ component }) => component.type === "Document");
  const edits = visibleEntries
    .filter(({ component }) => component.type === "Edit")
    .sort((left, right) => compareSourcePosition(left.component, right.component));
  const combos = visibleEntries.filter(({ component }) => component.type === "ComboBox");
  const listItems = visibleEntries
    .filter(({ component }) => ["ListItem", "TreeItem", "TabItem"].includes(component.type ?? ""));
  const progressBars = visibleEntries.filter(({ component }) => component.type === "ProgressBar");
  const links = visibleEntries.filter(({ component }) => component.type === "Hyperlink");
  const images = visibleEntries.filter(({ component }) => component.type === "Image");
  const visibleControls = controls.filter((control) => control.visible);
  const buttons = visibleControls.filter((control) =>
    control.control_type === "Button" && control.window_action === null,
  );
  const windowActions = visibleControls.filter((control) => control.window_action !== null);
  const choices = visibleControls.filter((control) =>
    control.control_type === "CheckBox" || control.control_type === "RadioButton",
  );
  const componentCount = request.snapshot.component_count ?? entries.length;

  return (
    <section className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.65fr)_minmax(300px,0.75fr)]">
      <div className="min-w-0 overflow-hidden rounded-xl border border-[#30465d] bg-[#0d1927] p-3 shadow-lg">
      <div className="overflow-hidden rounded-lg border border-[#3b5067] bg-[#182433]">
        <div className="flex h-11 items-center justify-between border-b border-[#3b5067] bg-[#202e3e] px-3 text-[#e7eef7]">
          <div className="flex min-w-0 items-center gap-2">
            <span className="grid h-6 w-6 shrink-0 place-items-center rounded bg-[#16749a] text-white"><Package size={13} /></span>
            <span className="truncate text-[12px] font-semibold">{title}</span>
          </div>
          <div className="flex shrink-0 items-center gap-1 text-[#b4c1cf]">
            {(["minimize", "maximize", "close"] as const).map((action) => {
              const control = windowActions.find((candidate) => candidate.window_action === action);
              const Icon = action === "minimize" ? Minus : action === "maximize" ? Square : X;
              const label = action === "minimize" ? "Minimize window" : action === "maximize" ? "Maximize window" : "Close window";
              const choice = control ? selected[control.control_id] ?? EMPTY_CHOICE : EMPTY_CHOICE;
              return (
                <button
                  type="button"
                  aria-label={label}
                  aria-pressed={choice.action === "click"}
                  disabled={!control || !control.enabled || !control.control_id || submitPending}
                  className={`grid h-7 w-7 place-items-center rounded text-[#b4c1cf] transition hover:bg-[#34475b] hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#65c9f1] ${choice.action === "click" ? "bg-[#34475b] text-white ring-1 ring-inset ring-[#65c9f1]" : ""} disabled:cursor-default disabled:opacity-60`}
                  title={control ? (choice.action === "click" ? "Selected for approval" : `Select ${label.toLowerCase()}`) : `${label}: no matching captured control`}
                  onClick={() => control && onChoose(control, choice.action === "click" ? EMPTY_CHOICE : { action: "click" })}
                  key={action}
                >
                  <Icon size={action === "maximize" ? 10 : 13} />
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid min-h-[400px] md:grid-cols-[180px_minmax(0,1fr)]">
          <aside className="relative flex min-h-32 flex-col justify-between overflow-hidden bg-gradient-to-br from-[#087b98] via-[#075c7d] to-[#12304c] p-5 text-white md:min-h-0">
            <div className="absolute -right-12 top-28 h-40 w-40 rounded-full border border-white/10" />
            <div className="absolute -right-7 top-32 h-28 w-28 rounded-full border border-white/10" />
            <div className="relative">
              <p className="m-0 text-[12px] font-bold tracking-[1.6px] text-white/65">INSTALLER PREVIEW</p>
              <h2 className="mb-2 mt-3 break-words text-sm font-bold leading-snug">{productName}</h2>
              <div className="h-1 w-9 rounded-full bg-white/60" />
              <span className="mt-4 inline-flex rounded bg-black/15 px-2 py-1 text-[12px] font-semibold uppercase tracking-wide text-white/85">{request.status}</span>
            </div>
            <div className="relative hidden break-words text-[12px] leading-relaxed text-white/65 md:block">
              Installer interaction<br />{request.reason.replaceAll("_", " ")}<br />Capture {request.capture_id}<br />{displayTime(request.created_at)}
            </div>
          </aside>

          <div className="flex min-w-0 flex-col p-5 sm:p-7">
            <div className="mb-5 border-b border-[#34475b] pb-4">
              <h2 className="m-0 break-words text-[17px] font-bold text-[#e7eef7]">{heading}</h2>
              <p className="mb-0 mt-1 text-[11px] leading-relaxed text-[#a7b6c7]">{description}</p>
            </div>

            <div className="min-h-[180px] flex-1 space-y-3 text-[11px] text-[#d5dfeb]">
              {detailTexts.map((text, index) => <p className="m-0 leading-relaxed" key={`${index}-${text.slice(0, 24)}`}>{text}</p>)}

              {docs.map(({ component }, index) => (
                <div className="max-h-36 overflow-y-auto rounded border border-[#344b62] bg-[#101c29] p-3 text-[12px] leading-relaxed text-[#c2cfdd]" key={`doc-${index}`}>
                  {componentLabel(component) || "Document content is unavailable."}
                </div>
              ))}

              {edits.map(({ component }, index) => (
                <label className="block text-[12px] font-semibold text-[#a7b6c7]" key={`edit-${index}`}>
                  {editFieldLabel(component, visibleEntries, index)}
                  <input
                    className="mt-1 block h-9 w-full rounded border border-[#40546a] bg-[#111b28] px-2.5 text-[12px] font-normal text-[#e7eef7]"
                    type={component.is_password === false ? "text" : "password"}
                    value={component.control_id && selected[component.control_id]?.action === "set_text"
                      ? selected[component.control_id]?.text_value ?? ""
                      : component.is_password === false ? component.value ?? "" : ""}
                    maxLength={2048}
                    autoComplete={component.is_password === false ? "off" : "new-password"}
                    spellCheck={false}
                    placeholder="Type text for this installer field"
                    disabled={submitPending || component.enabled !== true || !component.control_id}
                    onChange={(event) => {
                      const control = controls.find((candidate) => candidate.control_id === component.control_id);
                      if (control) onChoose(control, { action: "set_text", text_value: event.currentTarget.value });
                    }}
                  />
                </label>
              ))}
              {combos.map(({ component }, index) => (
                <label className="block text-[12px] font-semibold text-[#a7b6c7]" key={`combo-${index}`}>
                  {component.name || `Selection ${index + 1}`}
                  <select className="mt-1 block h-9 w-full rounded border border-[#40546a] bg-[#111b28] px-2.5 text-[12px] font-normal text-[#e7eef7]" disabled value={component.value || component.text || ""}>
                    <option>{component.value || component.text || "Captured selection"}</option>
                  </select>
                </label>
              ))}

              {choices.length > 0 && (
                <div className="space-y-2 rounded border border-[#34475b] p-3" role="group" aria-label="Installer choices">
                  {choices.map((control, index) => {
                    const choice = selected[control.control_id] ?? EMPTY_CHOICE;
                    const checked = controlChecked(control, controls, selected);
                    const requestedState = requestedStateLabel(control, choice);
                    const inputId = `${request.id}-${control.control_id || `${control.control_type}-${index}`}`;
                    return (
                      <label className={`flex items-center gap-2 text-[12px] ${control.enabled && control.control_id ? "cursor-pointer" : "cursor-not-allowed opacity-60"}`} key={`${index}-${control.control_id}`} htmlFor={inputId}>
                        <input
                          id={inputId}
                          type={control.control_type === "RadioButton" ? "radio" : "checkbox"}
                          name={control.control_type === "RadioButton" ? `${request.id}-${control.radio_group}` : undefined}
                          checked={checked}
                          ref={(input) => {
                            if (input) {
                              input.indeterminate = control.control_type === "CheckBox"
                                && choice.action !== "set_state"
                                && control.current_state === "indeterminate";
                            }
                          }}
                          disabled={!control.enabled || !control.control_id || submitPending}
                          onChange={(event) => {
                            if (control.control_type === "CheckBox") {
                              onChoose(control, {
                                action: "set_state",
                                desired_state: event.currentTarget.checked ? "checked" : "unchecked",
                              });
                            } else if (control.control_type === "RadioButton") {
                              onChoose(control, { action: "select", desired_state: "selected" });
                            }
                          }}
                          className="h-3.5 w-3.5 accent-[#1683b6]"
                        />
                        <span className="min-w-0 break-words">{control.text || control.control_type}</span>
                        <span className="ml-auto shrink-0 rounded bg-[#202d3c] px-1.5 py-0.5 text-[12px] font-semibold text-[#b9c7d6]">
                          Current: {currentStateLabel(control)}
                        </span>
                        {requestedState && (
                          <span className="shrink-0 rounded bg-[#1c4860] px-1.5 py-0.5 text-[12px] font-semibold text-[#a9e0f4]">
                            Set to: {requestedState}
                          </span>
                        )}
                      </label>
                    );
                  })}
                </div>
              )}

              {listItems.length > 0 && (
                <div className="divide-y divide-[#34475b] rounded border border-[#34475b] px-3">
                  {listItems.map(({ component }, index) => <div className="py-2 text-[12px]" key={`list-${index}`}>{componentLabel(component) || component.type}</div>)}
                </div>
              )}

              {progressBars.map(({ component }, index) => {
                const value = progressValue(component);
                return (
                  <div className="rounded border border-[#34475b] bg-[#111b28] p-3" key={`progress-${index}`}>
                    <div className="mb-2 flex justify-between gap-2 text-[12px] text-[#a7b6c7]">
                      <span>{component.name || "Progress"}</span>
                      <span>{value === null ? "Current value unavailable" : `${Math.round(value)}%`}</span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-[#26384b]">
                      {value === null
                        ? <div className="h-full w-1/3 animate-pulse rounded-full bg-[#1683b6]" />
                        : <div className="h-full rounded-full bg-[#1683b6]" style={{ width: `${value}%` }} />}
                    </div>
                  </div>
                );
              })}

              {links.length > 0 && (
                <div className="flex flex-wrap gap-x-3 gap-y-1">
                  {links.map(({ component }, index) => <span className="break-all text-[12px] text-[#78a9ff] underline" key={`link-${index}`}>{componentLabel(component) || "Link"}</span>)}
                </div>
              )}

              {images.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {images.map(({ component }, index) => (
                    <span className="grid h-10 min-w-10 place-items-center rounded border border-[#34475b] bg-[#111b28] px-2 text-[#94a4b8]" title={componentLabel(component) || "Captured image"} key={`image-${index}`}>
                      <ImageIcon size={15} />
                      {componentLabel(component) && <span className="ml-1 text-[12px]">{componentLabel(component)}</span>}
                    </span>
                  ))}
                </div>
              )}

              {visibleEntries.every(({ component }) => component.type === "Window" || component.type === "TitleBar" || component.type === "MenuBar" || component.type === "MenuItem") && (
                <div className="rounded-lg border border-dashed border-[#40546a] p-5 text-center text-[12px] text-[#94a4b8]">This screen has no additional captured content.</div>
              )}

              {controls.some((control) => !control.visible) && (
                <p className="mb-0 text-[12px] text-[#94a4b8]">Some captured controls are hidden; they remain unchanged in this decision.</p>
              )}
            </div>

            <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-[#34475b] pt-4">
              <span className="text-[12px] text-[#94a4b8]">{componentCount} captured components</span>
              <div className="flex flex-wrap justify-end gap-2">
                {buttons.map((control, index) => {
                  const choice = selected[control.control_id] ?? EMPTY_CHOICE;
                  const primary = /^(next|install|finish|ok|continue|done)$/i.test(control.text.trim());
                  const selectedStyle = choice.action === "click" ? "ring-2 ring-[#65c9f1] ring-offset-1 ring-offset-[#182433]" : "";
                  return (
                    <button
                      type="button"
                      aria-pressed={choice.action === "click"}
                      disabled={!control.enabled || !control.control_id || submitPending}
                      className={`rounded-md border px-3 py-2 text-[12px] font-semibold transition ${primary ? "border-[#1675ac] bg-[#1879b9] text-white hover:bg-[#2189c8]" : "border-[#40546a] bg-[#202d3c] text-[#d5dfeb] hover:bg-[#2a3b4d]"} ${selectedStyle} disabled:cursor-not-allowed disabled:opacity-50`}
                      title={choice.action === "click" ? "Selected for approval" : "Select this captured button action"}
                      key={`${index}-${control.control_id}`}
                      onClick={() => onChoose(control, choice.action === "click" ? EMPTY_CHOICE : { action: "click" })}
                    >
                      {control.text || `Button ${index + 1}`}
                    </button>
                  );
                })}
                {buttons.length === 0 && <span className="text-[12px] text-[#718096]">No captured buttons</span>}
              </div>
            </div>
          </div>
        </div>
      </div>

      {controls.length === 0 && (
        <div className="mt-3 flex items-start gap-2 rounded-md border border-[#775d31] bg-[#382f20] px-3 py-2 text-[12px] text-[#f0cd82]">
          <AlertCircle size={14} className="mt-0.5 shrink-0" />
          No buttons, checkboxes, radio buttons, or editable fields were captured. Request manual interaction instead.
        </div>
      )}
      {controls.some((control) => !control.control_id) && (
        <p className="mb-0 mt-2 text-[12px] text-[#f0a4aa]">A control has no stable identifier. Automated approval is disabled for this capture.</p>
      )}

      <div className="mt-3 flex flex-wrap justify-end gap-2">
        <Button disabled={submitPending} onClick={onManual}>Request manual interaction</Button>
        <Button disabled={submitPending} onClick={onIgnore}>Ignore</Button>
        <Button
          className="border-[#1675ac] bg-[#1879b9] text-white hover:bg-[#2189c8]"
          disabled={submitPending || !canApprove}
          onClick={onApprove}
        >
          Approve selected actions
        </Button>
      </div>
      </div>

      <aside className="overflow-hidden rounded-xl border border-[#30465d] bg-[#111b28]">
        <div className="p-4 pb-0">
          <h3 className="m-0 text-[12px] font-semibold text-[#e7eef7]">Captured component tree</h3>
          <p className="mb-3 mt-1 text-[12px] leading-relaxed text-[#94a4b8]">
            Accessibility data sent by the client. Source coordinates are shown for reference; the preview does not use them for layout.
          </p>
        </div>
        <div className="max-h-[540px] divide-y divide-[#34475b] overflow-y-auto px-4 pb-2">
          {entries.map(({ component, depth }, index) => {
            const label = componentLabel(component) || "(unnamed)";
            const bounds = component.bounds;
            const boundsText = bounds
              ? `Source bounds: ${bounds.left ?? "?"}, ${bounds.top ?? "?"}, ${bounds.right ?? "?"}, ${bounds.bottom ?? "?"}`
              : undefined;
            return (
              <div className="flex items-start gap-2 py-2" style={{ paddingLeft: Math.min(depth, 5) * 8 }} title={boundsText} key={`${component.type}-${component.automation_id}-${index}`}>
                <span className="mt-0.5 shrink-0 rounded bg-[#1c4860] px-1.5 py-1 text-[12px] font-bold text-[#a9e0f4]">{component.type || "Unknown"}</span>
                <span className="min-w-0 flex-1">
                  <span className="block break-words text-[12px] text-[#d5dfeb]">{label}</span>
                  {component.name && component.name !== component.text && <span className="block break-words text-[12px] text-[#94a4b8]">Name: {component.name}</span>}
                  {component.text && component.text !== component.name && <span className="block break-words text-[12px] text-[#94a4b8]">Text: {component.text}</span>}
                  {component.control_id && <span className="block break-all text-[12px] text-[#94a4b8]">Control ID: {component.control_id}</span>}
                  {(component.automation_id || component.class_name) && (
                    <span className="block break-all text-[12px] text-[#94a4b8]">
                      {component.automation_id ? `ID ${component.automation_id}` : ""}{component.automation_id && component.class_name ? " / " : ""}{component.class_name || ""}
                    </span>
                  )}
                  {component.value && component.value !== label && (
                    <span className="block break-words text-[12px] text-[#94a4b8]">Value: {component.value}</span>
                  )}
                  {bounds && <span className="block text-[12px] text-[#94a4b8]">Bounds: {bounds.left ?? "?"}, {bounds.top ?? "?"} · {bounds.width ?? "?"} × {bounds.height ?? "?"}</span>}
                  {component.progress && <span className="block text-[12px] text-[#94a4b8]">Progress: {component.progress.current ?? "?"} ({component.progress.minimum ?? "?"}–{component.progress.maximum ?? "?"})</span>}
                  {(component.enabled !== undefined || component.visible !== undefined) && (
                    <span className="block text-[12px] text-[#94a4b8]">Enabled: {String(component.enabled ?? "unknown")} · Visible: {String(component.visible ?? "unknown")}</span>
                  )}
                </span>
                {component.selection_state && <span className="shrink-0 rounded bg-[#202d3c] px-1.5 py-1 text-[12px] text-[#94a4b8]">{component.selection_state}</span>}
              </div>
            );
          })}
          {entries.length === 0 && <p className="py-5 text-center text-[12px] text-[#94a4b8]">No component tree was captured.</p>}
        </div>
        <div className="border-t border-[#34475b] px-4 py-3 text-[12px] text-[#94a4b8]">
          {componentCount} components · {entries.length} received
          {request.snapshot.component_limit_reached && <p className="mb-0 mt-1 text-[#f0cd82]">The client reached its component capture limit; additional components may be missing.</p>}
          {request.snapshot.component_data_compacted && <p className="mb-0 mt-1 text-[#f0cd82]">Some text and values were shortened to fit the transport size limit.</p>}
        </div>
      </aside>
    </section>
  );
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
    mutationFn: ({ request, status }: { request: GuiInteractionRequest; status: "approved" | "manual" | "ignored" }) => {
      const controls = controlsFor(collectEntries(request));
      const selected = choices[request.id] ?? {};
      const interaction_sequence = controls.map((control, index) => {
        const choice = status === "approved" ? selected[control.control_id] ?? EMPTY_CHOICE : EMPTY_CHOICE;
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
          ...(choice.action === "set_text" ? { text_value: choice.text_value ?? "" } : {}),
        };
      });
      return guiInteractionsApi.decide(request.id, {
        schema_version: controls.some((control) => control.control_type === "Edit") ? 2 : 1,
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
    onSuccess: async (result, { status }) => {
      setChoices((current) => {
        const next = { ...current };
        delete next[result.id];
        return next;
      });
      await queryClient.invalidateQueries({ queryKey: ["gui-interactions"] });
      toast(status === "ignored"
        ? "Installer page ignored; the client will leave it unchanged."
        : result.dispatched
          ? "Installer decision sent to the device."
          : "Decision saved; it will be delivered when the device reconnects.");
    },
    onError: (error: Error) => toast(`Could not submit software decision. ${error.message}`, "error"),
  });

  const updateChoice = (
    requestId: string,
    control: GuiControl,
    choice: ActionChoice,
    allControls: GuiControl[],
  ) => {
    setChoices((current) => {
      const requestChoices = { ...current[requestId] };
      if (control.control_type === "Button" && choice.action === "click") {
        for (const [controlId, previous] of Object.entries(requestChoices)) {
          if (previous.action === "click") requestChoices[controlId] = EMPTY_CHOICE;
        }
      }
      if (control.control_type === "RadioButton" && choice.action === "select") {
        for (const candidate of allControls) {
          if (candidate.control_type === "RadioButton" && candidate.radio_group === control.radio_group) {
            requestChoices[candidate.control_id] = EMPTY_CHOICE;
          }
        }
      }
      requestChoices[control.control_id] = choice;
      return { ...current, [requestId]: requestChoices };
    });
  };

  return (
    <Panel className="mb-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <PanelTitle>Software interaction requests</PanelTitle>
          <p className="mb-0 mt-1 text-[12px] text-[var(--color-muted)]">
            Review the installer or uninstaller screen, enter text for editable fields, and select controls. Password and unclassified fields are masked. Entered text is sent to the connected client for this decision and is not saved in the automation cache. State changes and text entry run before one optional button click.
          </p>
        </div>
        <Button className="gap-2" onClick={() => void requests.refetch()} disabled={requests.isFetching}>
          <RefreshCw size={13} className={requests.isFetching ? "animate-spin" : ""} /> Refresh
        </Button>
      </div>
      {requests.isError && <div className="mt-3"><QueryError error={requests.error} /></div>}
      {requests.isLoading ? <Loading label="Loading pending software requests..." /> : null}
      {requests.data?.items.length === 0 && (
        <p className="mb-0 mt-3 text-[12px] text-[var(--color-muted)]">No software decisions are waiting.</p>
      )}
      <div className="mt-3 space-y-4">
        {requests.data?.items.map((request) => {
          const entries = collectEntries(request);
          const controls = controlsFor(entries);
          const selected = choices[request.id] ?? {};
          const actionable = controls.filter((control) =>
            (selected[control.control_id] ?? EMPTY_CHOICE).action !== "none",
          );
          const buttonClickCount = actionable.filter((control) => control.control_type === "Button").length;
          const invalidButtonSelection = buttonClickCount > 1;
          return (
            <div key={request.id}>
              <InstallerRequestWindow
                request={request}
                controls={controls}
                entries={entries}
                selected={selected}
                submitPending={submit.isPending}
                canApprove={controls.length > 0 && actionable.length > 0 && !invalidButtonSelection && !controls.some((control) => !control.control_id)}
                onChoose={(control, choice) => updateChoice(request.id, control, choice, controls)}
                onManual={() => submit.mutate({ request, status: "manual" })}
                onIgnore={() => submit.mutate({ request, status: "ignored" })}
                onApprove={() => submit.mutate({ request, status: "approved" })}
              />
              {invalidButtonSelection && (
                <p className="mb-0 mt-2 text-[12px] text-[var(--color-warning)]">
                  Select only one button click. The client runs it after the other selected actions.
                </p>
              )}
            </div>
          );
        })}
      </div>
    </Panel>
  );
}
