import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, Database, Pencil, RotateCcw, Save, Search, Trash2, X } from "lucide-react";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import {
  guiCacheApi,
  type GuiCacheAction,
  type GuiCacheEntry,
  type GuiCacheUpdate,
} from "./api";

type CacheDraft = {
  fingerprint: string;
  expected_transition: boolean;
  interaction_sequence: GuiCacheAction[];
};

const selectClass = "h-8 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px] text-[var(--color-foreground)]";
const PAGE_SIZE = 50;

function dateLabel(value: string | null): string {
  if (!value) return "Never used";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function installerLabel(entry: GuiCacheEntry): string {
  const identity: Record<string, string | null> = entry.installer_identity ?? {};
  return identity.display_name
    || identity.filename
    || identity.package_id
    || "Installer";
}

function isGuiCacheAction(value: unknown): value is GuiCacheAction {
  if (!value || typeof value !== "object") return false;
  const action = value as Partial<GuiCacheAction>;
  return Number.isInteger(action.sequence)
    && typeof action.control_id === "string"
    && (action.control_type === "Button" || action.control_type === "CheckBox" || action.control_type === "RadioButton")
    && typeof action.text === "string"
    && typeof action.current_state === "string"
    && (action.action === "none" || action.action === "click" || action.action === "set_state" || action.action === "select")
    && (action.desired_state === undefined || action.desired_state === null
      || action.desired_state === "checked" || action.desired_state === "unchecked" || action.desired_state === "selected");
}

function cacheSequence(entry: GuiCacheEntry): GuiCacheAction[] {
  const sequence = entry.action?.interaction_sequence;
  return Array.isArray(sequence) ? sequence.filter(isGuiCacheAction) : [];
}

function canEditCacheEntry(entry: GuiCacheEntry): boolean {
  const action = entry.action;
  return action?.schema_version === 1
    && action.status === "approved"
    && action.ui_signature === entry.fingerprint
    && typeof action.expected_transition === "boolean"
    && Array.isArray(action.interaction_sequence)
    && action.interaction_sequence.every(isGuiCacheAction);
}

function actionLabel(action: GuiCacheAction): string {
  if (action.action === "click") return "Click";
  if (action.action === "set_state") return `Set ${action.desired_state}`;
  if (action.action === "select") return "Select";
  return "No action";
}

function GuiCacheEntryCard({
  entry,
  canManage,
  editing,
  draft,
  savePending,
  deletePending,
  onEdit,
  onCancel,
  onSave,
  onDelete,
  onDraftChange,
}: {
  entry: GuiCacheEntry;
  canManage: boolean;
  editing: boolean;
  draft: CacheDraft | null;
  savePending: boolean;
  deletePending: boolean;
  onEdit: () => void;
  onCancel: () => void;
  onSave: () => void;
  onDelete: () => void;
  onDraftChange: (draft: CacheDraft) => void;
}) {
  const identity: Record<string, string | null> = entry.installer_identity ?? {};
  const editable = canEditCacheEntry(entry);
  const sequence = editing && draft ? draft.interaction_sequence : cacheSequence(entry);
  const transition = editing && draft ? draft.expected_transition : entry.action?.expected_transition === true;
  const hasButtonClick = sequence.some((action) => action.control_type === "Button" && action.action === "click");
  const [expanded, setExpanded] = useState(false);
  const detailsExpanded = expanded || editing;

  const changeAction = (index: number, action: GuiCacheAction["action"]) => {
    if (!draft) return;
    const interaction_sequence = draft.interaction_sequence.map((item, itemIndex) => {
      if (itemIndex !== index) return item;
      const desired_state: GuiCacheAction["desired_state"] = action === "set_state"
        ? item.desired_state === "unchecked" ? "unchecked" : "checked"
        : action === "select" ? "selected" : null;
      return { ...item, action, desired_state };
    });
    onDraftChange({
      ...draft,
      expected_transition: action === "click" ? true : draft.expected_transition,
      interaction_sequence,
    });
  };

  const changeDesiredState = (index: number, desired_state: GuiCacheAction["desired_state"]) => {
    if (!draft) return;
    onDraftChange({
      ...draft,
      interaction_sequence: draft.interaction_sequence.map((item, itemIndex) =>
        itemIndex === index ? { ...item, desired_state } : item),
    });
  };

  return (
    <article className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] p-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="m-0 break-words text-xs font-semibold text-[var(--color-foreground)]">{installerLabel(entry)}</h3>
            <span className={`rounded-full px-2 py-0.5 text-[12px] font-bold ${entry.validation_status === "VALID" ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-900"}`}>
              {entry.validation_status}
            </span>
          </div>
          {detailsExpanded && (
            <>
              <p className="mb-1 mt-1 break-all text-[12px] text-[var(--color-muted)]">
                {identity.package_id || "Package ID unavailable"}{identity.version ? ` · ${identity.version}` : ""}
                {identity.filename ? ` · ${identity.filename}` : ""}
              </p>
              <code className="block break-all text-[12px] text-[var(--color-muted)]">{entry.fingerprint}</code>
              <p className="mb-0 mt-1 text-[12px] text-[var(--color-muted)]">
                Used {entry.success_count} times · {entry.failure_count} failures · Last used {dateLabel(entry.last_used_at)}
              </p>
            </>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {canManage && (
            <div className="flex gap-2">
              {editing ? (
                <>
                  <Button disabled={savePending} onClick={onCancel}><X size={12} /> Cancel</Button>
                  <Button className="bg-[var(--color-primary)] text-white" disabled={savePending} onClick={onSave}>
                    <Save size={12} /> {savePending ? "Saving…" : "Save changes"}
                  </Button>
                </>
              ) : (
                <>
                  <Button disabled={deletePending || !editable} title={!editable ? "This legacy or incomplete cache entry cannot be edited safely." : undefined} onClick={onEdit}><Pencil size={12} /> Edit</Button>
                  <Button className="border-red-200 text-red-700" disabled={deletePending} onClick={onDelete}>
                    <Trash2 size={12} /> Delete
                  </Button>
                </>
              )}
            </div>
          )}
          <Button
            type="button"
            className="h-7 w-7 p-0 text-[var(--color-muted)]"
            aria-label={detailsExpanded ? "Hide cache details" : "Show cache details"}
            aria-expanded={detailsExpanded}
            aria-controls={`cache-details-${entry.fingerprint}`}
            disabled={editing}
            onClick={() => setExpanded((current) => !current)}
          >
            {detailsExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
          </Button>
        </div>
      </div>

      <div
        id={`cache-details-${entry.fingerprint}`}
        hidden={!detailsExpanded}
        className="mt-3 rounded-md border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <strong className="text-[12px] text-[var(--color-foreground)]">Saved control actions</strong>
          {editing && draft ? (
            <label className="flex items-center gap-2 text-[12px] text-[var(--color-muted)]">
              <input
                type="checkbox"
                checked={transition}
                disabled={hasButtonClick}
                title={hasButtonClick ? "Button clicks require a page transition." : undefined}
                onChange={(event) => onDraftChange({ ...draft, expected_transition: event.currentTarget.checked })}
              />
              Expect the installer page to change
            </label>
          ) : (
            <span className="text-[12px] text-[var(--color-muted)]">
              {transition ? "Page transition expected" : "Page transition not required"}
            </span>
          )}
        </div>
        <div className="mt-2 divide-y divide-[var(--color-border)]">
          {!editable && (
            <p className="mb-0 border-b border-[var(--color-border)] py-2 text-[12px] text-amber-700">
              This legacy or incomplete entry cannot be edited safely. Delete it to prevent reuse.
            </p>
          )}
          {sequence.map((action, index) => (
            <div className="grid gap-2 py-2 md:grid-cols-[minmax(0,1fr)_130px_120px] md:items-center" key={`${action.control_id}-${index}`}>
              <div className="min-w-0">
                <span className="block break-words text-[12px] text-[var(--color-foreground)]">{action.text || action.control_type}</span>
                <span className="block break-all text-[12px] text-[var(--color-muted)]">
                  {action.control_type} · currently {action.current_state} · {action.control_id}
                </span>
              </div>
              {editing ? (
                <select
                  className={selectClass}
                  value={action.action}
                  onChange={(event) => changeAction(index, event.currentTarget.value as GuiCacheAction["action"])}
                  aria-label={`Action for ${action.text || action.control_type}`}
                >
                  <option value="none">No action</option>
                  {action.control_type === "Button" && <option value="click">Click button</option>}
                  {action.control_type === "CheckBox" && <option value="set_state">Set checkbox</option>}
                  {action.control_type === "RadioButton" && <option value="select">Select radio option</option>}
                </select>
              ) : (
                <span className="text-[12px] font-medium text-[var(--color-foreground)]">{actionLabel(action)}</span>
              )}
              {editing && action.action === "set_state" && (
                <select
                  className={selectClass}
                  value={action.desired_state === "unchecked" ? "unchecked" : "checked"}
                  onChange={(event) => changeDesiredState(index, event.currentTarget.value as "checked" | "unchecked")}
                  aria-label={`Desired state for ${action.text || "checkbox"}`}
                >
                  <option value="checked">Checked</option>
                  <option value="unchecked">Unchecked</option>
                </select>
              )}
              {editing && action.action === "select" && (
                <span className="text-[12px] text-[var(--color-muted)]">Selected</span>
              )}
            </div>
          ))}
          {sequence.length === 0 && <p className="mb-0 py-2 text-[12px] text-[var(--color-muted)]">No controls were saved.</p>}
        </div>
      </div>
    </article>
  );
}

export function GuiCacheManager() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const { admin } = useAuth();
  const canManage = canManageLabs(admin?.role);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(0);
  const [draft, setDraft] = useState<CacheDraft | null>(null);
  const cache = useQuery({
    queryKey: ["gui-action-cache", search, page],
    queryFn: () => guiCacheApi.list(PAGE_SIZE, page * PAGE_SIZE, search),
    refetchInterval: 10000,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["gui-action-cache"] });
  const update = useMutation({
    mutationFn: ({ fingerprint, action }: { fingerprint: string; action: GuiCacheUpdate }) =>
      guiCacheApi.update(fingerprint, action),
    onSuccess: () => {
      setDraft(null);
      toast("Saved installer interaction updated.");
      void refresh();
    },
    onError: (error) => toast(error instanceof Error ? error.message : "Could not update saved interaction.", "error"),
  });
  const remove = useMutation({
    mutationFn: (fingerprint: string) => guiCacheApi.remove(fingerprint),
    onSuccess: () => {
      if (draft) setDraft(null);
      setPage(0);
      toast("Saved installer interaction deleted.");
      void refresh();
    },
    onError: (error) => toast(error instanceof Error ? error.message : "Could not delete saved interaction.", "error"),
  });
  const clear = useMutation({
    mutationFn: () => guiCacheApi.clear(),
    onSuccess: ({ deleted }) => {
      setDraft(null);
      setPage(0);
      setSearch("");
      toast(`Cleared ${deleted} saved installer interaction${deleted === 1 ? "" : "s"}.`);
      void refresh();
    },
    onError: (error) => toast(error instanceof Error ? error.message : "Could not clear saved interactions.", "error"),
  });

  const items = cache.data?.items ?? [];
  const total = cache.data?.total ?? 0;
  const allTotal = cache.data?.all_total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const startEditing = (entry: GuiCacheEntry) => {
    if (!canEditCacheEntry(entry)) return;
    setDraft({
      fingerprint: entry.fingerprint,
      expected_transition: entry.action?.expected_transition === true,
      interaction_sequence: cacheSequence(entry).map((action) => ({ ...action })),
    });
  };

  const saveDraft = () => {
    if (!draft) return;
    if (!window.confirm("This saved decision can automatically control future installer screens. Save these changes?")) return;
    update.mutate({
      fingerprint: draft.fingerprint,
      action: {
        schema_version: 1,
        status: "approved",
        ui_signature: draft.fingerprint,
        expected_transition: draft.expected_transition,
        interaction_sequence: draft.interaction_sequence,
      },
    });
  };

  const clearAll = () => {
    if (allTotal === 0 || !window.confirm(`Clear all ${allTotal} saved installer interactions from the shared cache?`)) return;
    clear.mutate();
  };

  return (
    <Panel className="mb-4">
      <PanelTitle aside={(
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[12px] text-[var(--color-muted)]">{search.trim() ? `${total} matches · ${allTotal} total` : `${allTotal} saved`}</span>
          {canManage && (
            <Button className="border-red-200 text-red-700" disabled={!allTotal || clear.isPending} onClick={clearAll}>
              <RotateCcw size={12} /> {clear.isPending ? "Clearing…" : "Clear cache"}
            </Button>
          )}
        </div>
      )}>
        <span className="flex items-center gap-2"><Database size={14} /> Saved installer interactions</span>
      </PanelTitle>
      <p className="mb-3 mt-1 text-[12px] text-[var(--color-muted)]">
        Shared, server-side decisions used across client jobs. Viewers can inspect entries; lab administrators can edit or clear them. Active installer jobs may finish using an already loaded decision.
      </p>
      {cache.isError && <QueryError error={cache.error} />}
      {cache.isLoading ? <Loading label="Loading saved installer interactions…" /> : (
        <>
          <label className="mb-3 flex max-w-md items-center gap-2 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2">
            <Search size={13} className="text-[var(--color-muted)]" />
            <input
              className="h-8 min-w-0 flex-1 bg-transparent text-[12px] text-[var(--color-foreground)] outline-none"
              value={search}
              onChange={(event) => { setSearch(event.currentTarget.value); setPage(0); }}
              placeholder="Search package or fingerprint"
            />
          </label>
          <div className="space-y-2">
            {items.map((entry) => {
              const editing = draft?.fingerprint === entry.fingerprint;
              return (
                <GuiCacheEntryCard
                  key={entry.fingerprint}
                  entry={entry}
                  canManage={canManage}
                  editing={editing}
                  draft={editing ? draft : null}
                  savePending={update.isPending}
                  deletePending={remove.isPending}
                  onEdit={() => startEditing(entry)}
                  onCancel={() => setDraft(null)}
                  onSave={saveDraft}
                  onDelete={() => {
                    if (window.confirm(`Delete the saved interaction for ${installerLabel(entry)}?`)) {
                      remove.mutate(entry.fingerprint);
                    }
                  }}
                  onDraftChange={(nextDraft) => setDraft(nextDraft)}
                />
              );
            })}
            {items.length === 0 && (
              <div className="rounded-lg border border-dashed border-[var(--color-border)] px-4 py-8 text-center text-[12px] text-[var(--color-muted)]">
                {search ? "No saved interactions match this search." : "No persistent installer interactions are cached yet."}
              </div>
            )}
          </div>
          {total > PAGE_SIZE && (
            <div className="mt-3 flex items-center justify-between border-t border-[var(--color-border)] pt-3">
              <span className="text-[12px] text-[var(--color-muted)]">Page {page + 1} of {pageCount}</span>
              <div className="flex gap-2">
                <Button disabled={page === 0} onClick={() => setPage((current) => current - 1)}>Previous</Button>
                <Button disabled={page + 1 >= pageCount} onClick={() => setPage((current) => current + 1)}>Next</Button>
              </div>
            </div>
          )}
        </>
      )}
    </Panel>
  );
}
