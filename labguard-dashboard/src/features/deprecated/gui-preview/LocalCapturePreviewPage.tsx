// import { useEffect, useState, type ChangeEvent } from "react";
// import {
//   ArrowDown,
//   ArrowLeft,
//   ArrowRight,
//   ArrowUp,
//   AlertCircle,
//   FileJson2,
//   Image as ImageIcon,
//   LoaderCircle,
//   Minus,
//   Monitor,
//   Package,
//   RefreshCw,
//   Square,
//   Upload,
//   X,
// } from "lucide-react";
// import { Button, PageHeader, Panel, PanelTitle } from "../../../components/ui";

// const GUI_CAPTURE_URL = `${import.meta.env.BASE_URL}gui_components.json`;
// const INSPECTOR_LIMIT = 300;

// type GuiComponent = {
//   type?: string;
//   name?: string;
//   text?: string;
//   value?: string;
//   selection_state?: string | null;
//   automation_id?: string;
//   class_name?: string;
//   visible?: boolean | string;
//   enabled?: boolean | string;
//   children?: GuiComponent[];
// };

// type CapturedWindow = {
//   title?: string;
//   process_id?: number | null;
//   component_count?: number;
//   component_tree?: GuiComponent | null;
// };

// type Capture = {
//   capture_number?: number;
//   captured_at?: string;
//   status?: string;
//   message?: string;
//   selection_method?: string;
//   window_count?: number;
//   windows?: CapturedWindow[];
//   error?: { type?: string; message?: string };
// };

// type CaptureSession = {
//   session_number?: number;
//   started_at?: string;
//   installer?: { name?: string; path?: string };
//   captures?: Capture[];
// };

// type CaptureReport = {
//   format: "labguard.gui-capture";
//   schema_version: number;
//   sessions: CaptureSession[];
// };

// type ComponentEntry = {
//   component: GuiComponent;
//   depth: number;
//   ancestors: string[];
// };

// function isRecord(value: unknown): value is Record<string, unknown> {
//   return typeof value === "object" && value !== null && !Array.isArray(value);
// }

// function parseReport(value: unknown): CaptureReport {
//   if (!isRecord(value) || value.format !== "labguard.gui-capture" || !Array.isArray(value.sessions)) {
//     throw new Error("This file is not a LabGuard GUI capture report.");
//   }
//   if (typeof value.schema_version !== "number") {
//     throw new Error("The capture report has no schema version.");
//   }
//   return value as unknown as CaptureReport;
// }

// function flattenTree(root: GuiComponent | null | undefined): ComponentEntry[] {
//   const entries: ComponentEntry[] = [];
//   const visit = (component: GuiComponent, depth: number, ancestors: string[]) => {
//     if (component.visible === false || component.visible === "false") return;
//     entries.push({ component, depth, ancestors });
//     const type = component.type || "Unknown";
//     for (const child of component.children ?? []) {
//       visit(child, depth + 1, [...ancestors, type]);
//     }
//   };
//   if (root) visit(root, 0, []);
//   return entries;
// }

// function componentLabel(component: GuiComponent): string {
//   return component.text?.trim() || component.name?.trim() || component.value?.trim() || "";
// }

// function readableProductName(title: string, fallback: string): string {
//   const cleaned = title
//     .replace(/^\s*(?:setup|installer)\s*[-:]\s*/i, "")
//     .replace(/\b(?:setup|installer|installation wizard)\b/gi, "")
//     .replace(/\s{2,}/g, " ")
//     .trim();
//   return cleaned || fallback.replace(/\.(exe|msi|msix)$/i, "").replace(/[_-]+/g, " ") || "Installer";
// }

// function displayTime(value?: string): string {
//   if (!value) return "Time unavailable";
//   const date = new Date(value);
//   return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
// }

// function progressValue(value?: string): number | null {
//   const match = value?.match(/^\s*(\d+(?:\.\d+)?)\s*%?\s*$/);
//   if (!match) return null;
//   const parsed = Number(match[1]);
//   return parsed >= 0 && parsed <= 100 ? parsed : null;
// }

// function isCheckedState(value?: string | null): boolean {
//   return ["checked", "selected", "on"].includes((value ?? "").toLowerCase());
// }

// function onScreenEntries(entries: ComponentEntry[]): ComponentEntry[] {
//   return entries.filter(({ component, ancestors }) =>
//     component.type !== "Window" &&
//     !ancestors.some((type) => type === "TitleBar" || type === "MenuBar" || type === "MenuItem"),
//   );
// }

// function collectScrollBars(root: GuiComponent | null | undefined): GuiComponent[] {
//   const scrollBars: GuiComponent[] = [];
//   const visit = (component: GuiComponent) => {
//     if (component.type === "ScrollBar") scrollBars.push(component);
//     for (const child of component.children ?? []) visit(child);
//   };
//   if (root) visit(root);
//   return scrollBars;
// }

// function scrollbarArrow(component: GuiComponent, horizontal: boolean) {
//   const label = componentLabel(component).toLowerCase();
//   const automationId = component.automation_id?.toLowerCase() ?? "";
//   if (label.includes("left")) return ArrowLeft;
//   if (label.includes("right")) return ArrowRight;
//   if (label.includes("up")) return ArrowUp;
//   if (label.includes("down")) return ArrowDown;
//   if (automationId === "upbutton") return horizontal ? ArrowLeft : ArrowUp;
//   if (automationId.includes("down")) return horizontal ? ArrowRight : ArrowDown;
//   return horizontal ? ArrowRight : ArrowDown;
// }

// function scrollbarActionArrow(component: GuiComponent) {
//   const label = componentLabel(component).toLowerCase();
//   const direction = label.match(/\b(?:line|page)\s+(up|down|left|right)\b/)?.[1];
//   if (direction === "up") return ArrowUp;
//   if (direction === "down") return ArrowDown;
//   if (direction === "left") return ArrowLeft;
//   if (direction === "right") return ArrowRight;
//   return null;
// }

// function ScrollbarPreview({ component }: { component: GuiComponent }) {
//   const horizontal = /horizontal/i.test(`${component.name ?? ""} ${component.automation_id ?? ""}`);
//   const children = component.children ?? [];
//   return (
//     <div
//       className={`flex shrink-0 overflow-hidden border border-[#c2c8cf] bg-[#e5e8ec] ${horizontal ? "h-4 w-full flex-row" : "h-36 w-4 flex-col"}`}
//       role="group"
//       aria-label={`${horizontal ? "Horizontal" : "Vertical"} scrollbar preview`}
//     >
//       {children.map((child, index) => {
//         if (child.type === "Thumb") {
//           return <span className={`min-h-0 min-w-0 flex-1 bg-[#c2c8cf] ${horizontal ? "border-x border-[#b1b8c1]" : "border-y border-[#b1b8c1]"}`} key={`thumb-${index}`} />;
//         }
//         if (child.type !== "Button") return null;
//         const Arrow = scrollbarArrow(child, horizontal);
//         const label = componentLabel(child) || "Scrollbar direction";
//         return (
//           <span
//             className={`grid shrink-0 place-items-center text-[#526170] ${horizontal ? "h-full w-4" : "h-4 w-full"}`}
//             key={`arrow-${index}`}
//             role="img"
//             aria-label={label}
//             title={label}
//           >
//             <Arrow size={10} strokeWidth={2.5} />
//           </span>
//         );
//       })}
//     </div>
//   );
// }

// /** @deprecated The local gui_components.json capture preview has been retired. */
// export function LocalCapturePreviewPage() {
//   const [report, setReport] = useState<CaptureReport | null>(null);
//   const [sessionIndex, setSessionIndex] = useState(0);
//   const [captureIndex, setCaptureIndex] = useState(0);
//   const [windowIndex, setWindowIndex] = useState(0);
//   const [sourceName, setSourceName] = useState("gui_components.json");
//   const [loading, setLoading] = useState(true);
//   const [error, setError] = useState<string | null>(null);

//   const acceptReport = (value: unknown, source: string) => {
//     const parsed = parseReport(value);
//     setReport(parsed);
//     setSessionIndex(0);
//     setCaptureIndex(0);
//     setWindowIndex(0);
//     setSourceName(source);
//     setError(null);
//   };

//   const loadWorkspaceReport = async () => {
//     setLoading(true);
//     try {
//       const response = await fetch(GUI_CAPTURE_URL, { cache: "no-store" });
//       if (!response.ok) throw new Error(`Could not load the workspace capture file (HTTP ${response.status}).`);
//       acceptReport(await response.json(), "gui_components.json");
//     } catch (cause) {
//       setError(cause instanceof Error ? cause.message : "Could not load the GUI capture report.");
//     } finally {
//       setLoading(false);
//     }
//   };

//   useEffect(() => {
//     void loadWorkspaceReport();
//   }, []);

//   const loadUploadedFile = async (event: ChangeEvent<HTMLInputElement>) => {
//     const input = event.currentTarget;
//     const file = input.files?.[0];
//     if (!file) return;
//     setLoading(true);
//     try {
//       acceptReport(JSON.parse(await file.text()) as unknown, file.name);
//     } catch (cause) {
//       setError(cause instanceof Error ? cause.message : "Could not read that JSON file.");
//     } finally {
//       input.value = "";
//       setLoading(false);
//     }
//   };

//   const sessions = report?.sessions ?? [];
//   const session = sessions[sessionIndex];
//   const captures = session?.captures ?? [];
//   const capture = captures[captureIndex];
//   const windows = capture?.windows ?? [];
//   const selectedWindow = windows[windowIndex];
//   const treeEntries = flattenTree(selectedWindow?.component_tree);
//   const screenEntries = onScreenEntries(treeEntries);
//   const scrollBars = collectScrollBars(selectedWindow?.component_tree);
//   const horizontalScrollBars = scrollBars.filter((item) => /horizontal/i.test(`${item.name ?? ""} ${item.automation_id ?? ""}`));
//   const verticalScrollBars = scrollBars.filter((item) => /vertical/i.test(`${item.name ?? ""} ${item.automation_id ?? ""}`));
//   const componentCount = selectedWindow?.component_count ?? treeEntries.length;
//   const captureCount = sessions.reduce((sum, item) => sum + (item.captures?.length ?? 0), 0);
//   const title = selectedWindow?.title || componentLabel(selectedWindow?.component_tree ?? {}) || "Captured installer window";
//   const productName = readableProductName(title, session?.installer?.name || "Installer");

//   const contentTexts = screenEntries
//     .filter(({ component }) => component.type === "Text")
//     .map(({ component }) => componentLabel(component))
//     .filter((text, index, all) => text && text !== title && all.indexOf(text) === index);
//   const heading = contentTexts[0] || title;
//   const description = contentTexts[1] || "Captured installer screen preview.";
//   const detailTexts = contentTexts.slice(2, 7);
//   const docs = screenEntries.filter(({ component }) => component.type === "Document").slice(0, 2);
//   const edits = screenEntries.filter(({ component }) => component.type === "Edit").slice(0, 8);
//   const combos = screenEntries.filter(({ component }) => component.type === "ComboBox").slice(0, 4);
//   const choices = screenEntries.filter(({ component }) => ["CheckBox", "RadioButton"].includes(component.type ?? "")).slice(0, 12);
//   const progressBars = screenEntries.filter(({ component }) => component.type === "ProgressBar").slice(0, 3);
//   const links = screenEntries.filter(({ component }) => component.type === "Hyperlink").slice(0, 8);
//   const buttons = screenEntries.filter(({ component, ancestors }) =>
//     component.type === "Button" && !ancestors.includes("TitleBar") && !ancestors.includes("ScrollBar"),
//   ).slice(0, 8);
//   const listItems = screenEntries.filter(({ component }) => ["ListItem", "TreeItem", "TabItem"].includes(component.type ?? "")).slice(0, 8);
//   const images = screenEntries.filter(({ component }) => component.type === "Image").slice(0, 4);
//   const inspectorEntries = treeEntries.slice(0, INSPECTOR_LIMIT);

//   const selectSession = (index: number) => {
//     setSessionIndex(index);
//     setCaptureIndex(0);
//     setWindowIndex(0);
//   };

//   const selectCapture = (index: number) => {
//     setCaptureIndex(index);
//     setWindowIndex(0);
//   };

//   return (
//     <>
//       <div className="hidden">
//       <PageHeader
//         eyebrow="TOOLS"
//         title="GUI Component Preview"
//         description="Review live installer interaction requests and browse captured component reports."
//         action={
//           <div className="flex flex-wrap gap-2">
//             <Button className="gap-2" onClick={() => void loadWorkspaceReport()} disabled={loading}>
//               {loading ? <LoaderCircle size={14} className="animate-spin" /> : <RefreshCw size={14} />}
//               Reload JSON
//             </Button>
//             <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-3 py-2 text-[12px] font-medium text-[var(--color-foreground)] shadow-sm hover:bg-[var(--color-surface-subtle)]">
//               <Upload size={14} /> Open JSON
//               <input className="sr-only" type="file" accept="application/json,.json" onChange={(event) => void loadUploadedFile(event)} />
//             </label>
//           </div>
//         }
//       />



//       {error && (
//         <div className="mb-4 flex items-start gap-2 rounded-lg border border-[var(--color-warning)]/30 bg-[var(--color-warning-soft)] px-3 py-2.5 text-[12px] text-[var(--color-foreground)]">
//           <AlertCircle size={15} className="mt-0.5 shrink-0 text-[var(--color-warning)]" />
//           <span>{error} You can select a capture JSON file with Open JSON.</span>
//         </div>
//       )}

//       {loading && !report ? (
//         <Panel className="flex min-h-64 items-center justify-center gap-2 text-xs text-[var(--color-muted)]">
//           <LoaderCircle size={17} className="animate-spin" /> Loading capture report...
//         </Panel>
//       ) : !report ? (
//         <Panel className="flex min-h-64 flex-col items-center justify-center gap-3 text-center">
//           <FileJson2 size={28} className="text-[var(--color-primary)]" />
//           <div>
//             <strong className="text-sm">No capture report loaded</strong>
//             <p className="mb-0 mt-1 text-[12px] text-[var(--color-muted)]">Reload gui_components.json or choose a LabGuard GUI capture JSON file.</p>
//           </div>
//         </Panel>
//       ) : sessions.length === 0 ? (
//         <Panel className="flex min-h-64 items-center justify-center text-xs text-[var(--color-muted)]">This report contains no capture sessions.</Panel>
//       ) : (
//         <>
//           <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-4 py-3 shadow-sm">
//             <div className="flex items-center gap-3">
//               <span className="grid h-9 w-9 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]"><Monitor size={18} /></span>
//               <div>
//                 <strong className="block text-xs">{sourceName}</strong>
//                 <span className="text-[12px] text-[var(--color-muted)]">{sessions.length} sessions / {captureCount} captures</span>
//               </div>
//             </div>
//             <span className="rounded-full bg-[var(--color-success-soft)] px-2.5 py-1 text-[12px] font-semibold text-[var(--color-success)]">Local capture preview</span>
//           </div>

//           <Panel className="mb-4">
//             <div className="grid gap-3 md:grid-cols-3">
//               <label className="block text-[12px] font-semibold text-[var(--color-muted)]">
//                 Installer session
//                 <select className="mt-1.5 block h-9 w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-2 text-[12px] font-medium text-[var(--color-foreground)]" value={sessionIndex} onChange={(event) => selectSession(Number(event.target.value))}>
//                   {sessions.map((item, index) => (
//                     <option value={index} key={`${item.session_number ?? index}-${item.started_at ?? index}`}>
//                       {item.installer?.name || `Installer session ${index + 1}`} - {item.captures?.length ?? 0} captures
//                     </option>
//                   ))}
//                 </select>
//               </label>
//               <label className="block text-[12px] font-semibold text-[var(--color-muted)]">
//                 Captured screen
//                 <select className="mt-1.5 block h-9 w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-2 text-[12px] font-medium text-[var(--color-foreground)]" value={captureIndex} onChange={(event) => selectCapture(Number(event.target.value))}>
//                   {captures.map((item, index) => (
//                     <option value={index} key={`${item.capture_number ?? index}-${item.captured_at ?? index}`}>
//                       Capture {String(item.capture_number ?? index + 1).padStart(2, "0")} - {item.windows?.[0]?.title || item.status || "No window"}
//                     </option>
//                   ))}
//                 </select>
//               </label>
//               <label className="block text-[12px] font-semibold text-[var(--color-muted)]">
//                 Window
//                 <select className="mt-1.5 block h-9 w-full rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-2 text-[12px] font-medium text-[var(--color-foreground)] disabled:opacity-50" value={windowIndex} disabled={windows.length < 2} onChange={(event) => setWindowIndex(Number(event.target.value))}>
//                   {windows.length === 0 && <option value={0}>No captured window</option>}
//                   {windows.map((item, index) => <option value={index} key={`${index}-${item.title ?? "window"}`}>{item.title || `Window ${index + 1}`}</option>)}
//                 </select>
//               </label>
//             </div>
//           </Panel>

//           {capture?.status !== "success" || !selectedWindow ? (
//             <Panel className="flex min-h-56 flex-col items-center justify-center gap-2 text-center">
//               <AlertCircle size={22} className="text-[var(--color-warning)]" />
//               <strong className="text-xs">{capture?.status === "failed" ? "Capture failed" : "No matching window in this capture"}</strong>
//               <span className="max-w-xl text-[12px] text-[var(--color-muted)]">{capture?.error?.message || capture?.message || "Choose another captured screen to preview its controls."}</span>
//               {capture?.selection_method && <span className="text-[12px] text-[var(--color-muted)]">Selection: {capture.selection_method}</span>}
//             </Panel>
//           ) : (
//             <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.65fr)_minmax(300px,0.75fr)]">
//               <section className="overflow-hidden rounded-xl border border-[var(--color-border)] bg-[#e9eef4] p-3 shadow-sm dark:bg-[#0f1824]">
//                 <div className="overflow-hidden rounded-lg border border-[#cbd5e1] bg-white shadow-xl dark:border-[#34465a] dark:bg-[#182331]">
//                   <div className="flex h-11 items-center justify-between border-b border-[#dbe2e9] bg-[#f7f8fa] px-3 text-[#27364a] dark:border-[#34465a] dark:bg-[#202d3c] dark:text-[#e7eef7]">
//                     <div className="flex min-w-0 items-center gap-2">
//                       <span className="grid h-6 w-6 shrink-0 place-items-center rounded bg-[#176d91] text-white"><Package size={13} /></span>
//                       <span className="truncate text-[12px] font-semibold">{title}</span>
//                     </div>
//                     <div className="flex shrink-0 items-center gap-1 text-[#5b6b7b] dark:text-[#b4c1cf]" aria-hidden="true">
//                       <span className="grid h-7 w-7 place-items-center"><Minus size={13} /></span>
//                       <span className="grid h-7 w-7 place-items-center"><Square size={10} /></span>
//                       <span className="grid h-7 w-7 place-items-center"><X size={14} /></span>
//                     </div>
//                   </div>

//                   <div className="grid min-h-[480px] md:grid-cols-[180px_minmax(0,1fr)]">
//                     <aside className="relative flex min-h-32 flex-col justify-between overflow-hidden bg-gradient-to-br from-[#087b98] via-[#075c7d] to-[#12304c] p-5 text-white md:min-h-0">
//                       <div className="absolute -right-12 top-28 h-40 w-40 rounded-full border border-white/10" />
//                       <div className="absolute -right-7 top-32 h-28 w-28 rounded-full border border-white/10" />
//                       <div className="relative">
//                         <p className="m-0 text-[12px] font-bold tracking-[1.6px] text-white/65">INSTALLER PREVIEW</p>
//                         <h2 className="mb-2 mt-3 break-words text-sm font-bold leading-snug">{productName}</h2>
//                         <div className="h-1 w-9 rounded-full bg-white/60" />
//                       </div>
//                       <div className="relative hidden text-[12px] leading-relaxed text-white/65 md:block">Captured screen<br />{displayTime(capture?.captured_at)}</div>
//                     </aside>

//                     <div className="flex min-w-0 flex-col p-5 sm:p-7">
//                       <div className="mb-5 border-b border-[#e5eaf0] pb-4 dark:border-[#34465a]">
//                         <h2 className="m-0 break-words text-[17px] font-bold text-[#26364a] dark:text-[#e7eef7]">{heading}</h2>
//                         <p className="mb-0 mt-1 text-[11px] leading-relaxed text-[#627286] dark:text-[#a7b6c7]">{description}</p>
//                       </div>

//                       <div className="min-h-[230px] flex-1 space-y-3 text-[11px] text-[#344256] dark:text-[#d5dfeb]">
//                         {detailTexts.map((text, index) => <p className="m-0 leading-relaxed" key={`${index}-${text.slice(0, 24)}`}>{text}</p>)}

//                         {docs.map(({ component }, index) => (
//                           <div className="max-h-36 overflow-y-auto rounded border border-[#d8e0e8] bg-[#fbfcfd] p-3 text-[12px] leading-relaxed text-[#596779] dark:border-[#34465a] dark:bg-[#111b28] dark:text-[#b4c1cf]" key={`doc-${index}`}>
//                             {componentLabel(component) || "Document content is unavailable."}
//                           </div>
//                         ))}

//                         {edits.map(({ component }, index) => (
//                           <label className="block text-[12px] font-semibold text-[#627286] dark:text-[#a7b6c7]" key={`edit-${index}`}>
//                             {component.name || `Text field ${index + 1}`}
//                             <input className="mt-1 block h-9 w-full rounded border border-[#cbd5e1] bg-white px-2.5 text-[12px] font-normal text-[#26364a] dark:border-[#40546a] dark:bg-[#111b28] dark:text-[#e7eef7]" value={component.value || component.text || component.name || ""} readOnly />
//                           </label>
//                         ))}

//                         {combos.map(({ component }, index) => (
//                           <label className="block text-[12px] font-semibold text-[#627286] dark:text-[#a7b6c7]" key={`combo-${index}`}>
//                             {component.name || `Selection ${index + 1}`}
//                             <select className="mt-1 block h-9 w-full rounded border border-[#cbd5e1] bg-white px-2.5 text-[12px] font-normal text-[#26364a] dark:border-[#40546a] dark:bg-[#111b28] dark:text-[#e7eef7]" disabled value={component.value || component.text || ""}>
//                               <option>{component.value || component.text || "Captured selection"}</option>
//                             </select>
//                           </label>
//                         ))}

//                         {choices.length > 0 && (
//                           <div className="space-y-2 rounded border border-[#e0e6ed] p-3 dark:border-[#34465a]">
//                             {choices.map(({ component }, index) => (
//                               <label className="flex items-center gap-2 text-[12px]" key={`choice-${index}`}>
//                                 <input type={component.type === "RadioButton" ? "radio" : "checkbox"} checked={isCheckedState(component.selection_state)} disabled readOnly />
//                                 <span>{componentLabel(component) || component.type}</span>
//                               </label>
//                             ))}
//                           </div>
//                         )}

//                         {progressBars.map(({ component }, index) => {
//                           const value = progressValue(component.value);
//                           return (
//                             <div className="rounded border border-[#e0e6ed] bg-[#f8fafc] p-3 dark:border-[#34465a] dark:bg-[#111b28]" key={`progress-${index}`}>
//                               <div className="mb-2 flex justify-between gap-2 text-[12px] text-[#627286] dark:text-[#a7b6c7]">
//                                 <span>{component.name || "Progress"}</span>
//                                 <span>{value === null ? "Current value unavailable" : `${value}%`}</span>
//                               </div>
//                               <div className="h-2 overflow-hidden rounded-full bg-[#e2e8f0] dark:bg-[#26384b]">
//                                 {value === null
//                                   ? <div className="h-full w-1/3 animate-pulse rounded-full bg-[#1683b6]" />
//                                   : <div className="h-full rounded-full bg-[#1683b6]" style={{ width: `${value}%` }} />}
//                               </div>
//                             </div>
//                           );
//                         })}

//                         {listItems.length > 0 && (
//                           <div className="max-h-36 overflow-hidden rounded border border-[#e0e6ed] dark:border-[#34465a]">
//                             <div className="flex min-h-0">
//                               <div className="min-w-0 flex-1 divide-y divide-[#e5eaf0] px-3 dark:divide-[#34465a]">
//                                 {listItems.map(({ component }, index) => <div className="py-2 text-[12px]" key={`list-${index}`}>{componentLabel(component) || component.type}</div>)}
//                               </div>
//                               {verticalScrollBars.map((component, index) => <ScrollbarPreview component={component} key={`vertical-scrollbar-${index}`} />)}
//                             </div>
//                             {horizontalScrollBars.map((component, index) => <ScrollbarPreview component={component} key={`horizontal-scrollbar-${index}`} />)}
//                           </div>
//                         )}

//                         {listItems.length === 0 && scrollBars.length > 0 && (
//                           <div className="flex items-end justify-end gap-1">
//                             {verticalScrollBars.map((component, index) => <ScrollbarPreview component={component} key={`vertical-scrollbar-${index}`} />)}
//                             {horizontalScrollBars.map((component, index) => <ScrollbarPreview component={component} key={`horizontal-scrollbar-${index}`} />)}
//                           </div>
//                         )}

//                         {links.length > 0 && <div className="flex flex-wrap gap-x-3 gap-y-1">{links.map(({ component }, index) => <span className="break-all text-[12px] text-[#1675ac] underline dark:text-[#78a9ff]" key={`link-${index}`}>{componentLabel(component) || "Link"}</span>)}</div>}

//                         {images.length > 0 && <div className="flex flex-wrap gap-2">{images.map(({ component }, index) => <span className="grid h-10 min-w-10 place-items-center rounded border border-[#d8e0e8] bg-[#f8fafc] px-2 text-[#718096] dark:border-[#34465a] dark:bg-[#111b28]" title={componentLabel(component) || "Captured image"} key={`image-${index}`}><ImageIcon size={15} /></span>)}</div>}

//                         {detailTexts.length === 0 && docs.length === 0 && edits.length === 0 && combos.length === 0 && choices.length === 0 && progressBars.length === 0 && listItems.length === 0 && links.length === 0 && images.length === 0 && (
//                           <div className="rounded-lg border border-dashed border-[#cbd5e1] p-5 text-center text-[12px] text-[#718096] dark:border-[#40546a] dark:text-[#94a4b8]">This screen has no additional controls to preview.</div>
//                         )}
//                       </div>

//                       <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-[#e5eaf0] pt-4 dark:border-[#34465a]">
//                         <span className="text-[12px] text-[#718096] dark:text-[#94a4b8]">{componentCount} captured components</span>
//                         <div className="flex flex-wrap justify-end gap-2">
//                           {buttons.map(({ component }, index) => {
//                             const label = componentLabel(component) || `Button ${index + 1}`;
//                             const Arrow = scrollbarActionArrow(component);
//                             if (Arrow) {
//                               return (
//                                 <span
//                                   className="grid h-7 w-7 place-items-center text-[#526170] dark:text-[#b4c1cf]"
//                                   key={`button-${index}`}
//                                   role="img"
//                                   aria-label={label}
//                                   title={label}
//                                 >
//                                   <Arrow size={14} strokeWidth={2.25} />
//                                 </span>
//                               );
//                             }
//                             const primary = /^(next|install|finish|ok|continue|done)$/i.test(label.trim());
//                             return <button className={`rounded-md border px-3 py-2 text-[12px] font-semibold opacity-80 ${primary ? "border-[#1675ac] bg-[#1879b9] text-white" : "border-[#cbd5e1] bg-white text-[#334155] dark:border-[#40546a] dark:bg-[#202d3c] dark:text-[#d5dfeb]"}`} disabled title="Preview only" key={`button-${index}`}>{label}</button>;
//                           })}
//                         </div>
//                       </div>
//                     </div>
//                   </div>
//                 </div>
//               </section>

//               <Panel className="p-0">
//                 <div className="p-4 pb-0">
//                   <PanelTitle aside={<span className="text-[12px] font-medium text-[var(--color-muted)]">{componentCount} items</span>}>Captured component tree</PanelTitle>
//                   <p className="-mt-1 mb-3 text-[12px] leading-relaxed text-[var(--color-muted)]">Tree values come from the selected JSON capture. Original screen coordinates are not used in the preview.</p>
//                 </div>
//                 <div className="max-h-[540px] divide-y divide-[var(--color-border)] overflow-y-auto px-4 pb-2">
//                   {inspectorEntries.map(({ component, depth }, index) => {
//                     const label = componentLabel(component) || "(unnamed)";
//                     return (
//                       <div className="flex items-start gap-2 py-2" style={{ paddingLeft: Math.min(depth, 5) * 8 }} key={`${component.type}-${component.automation_id}-${index}`}>
//                         <span className="mt-0.5 shrink-0 rounded bg-[var(--color-primary-soft)] px-1.5 py-1 text-[12px] font-bold text-[var(--color-primary)]">{component.type || "Unknown"}</span>
//                         <span className="min-w-0 flex-1">
//                           <span className="block truncate text-[12px] text-[var(--color-foreground)]">{label}</span>
//                           {(component.automation_id || component.class_name) && <span className="block truncate text-[12px] text-[var(--color-muted)]">{component.automation_id ? `ID ${component.automation_id}` : ""}{component.automation_id && component.class_name ? " / " : ""}{component.class_name || ""}</span>}
//                           {component.value && component.value !== label && <span className="block truncate text-[12px] text-[var(--color-muted)]">Value: {component.value}</span>}
//                         </span>
//                         {component.selection_state && <span className="shrink-0 rounded bg-[var(--color-surface-subtle)] px-1.5 py-1 text-[12px] text-[var(--color-muted)]">{component.selection_state}</span>}
//                       </div>
//                     );
//                   })}
//                   {inspectorEntries.length === 0 && <p className="py-5 text-center text-[12px] text-[var(--color-muted)]">No component tree was saved for this window.</p>}
//                   {treeEntries.length > INSPECTOR_LIMIT && <p className="py-2 text-[12px] text-[var(--color-muted)]">Showing first {INSPECTOR_LIMIT} components.</p>}
//                 </div>
//                 <div className="border-t border-[var(--color-border)] px-4 py-3 text-[12px] text-[var(--color-muted)]">Visual approximation only. No installer actions are sent.</div>
//               </Panel>
//             </div>
//           )}
//         </>
//       )}
//       </div>
//     </>
//   );
// }
