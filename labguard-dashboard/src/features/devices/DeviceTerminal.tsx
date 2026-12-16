import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { AlertTriangle, Play, Plus, RefreshCw, X } from "lucide-react";
import "@xterm/xterm/css/xterm.css";
import { Button } from "../../components/ui";
import type {
  TerminalExecutionMode,
  TerminalSession,
  TerminalSessionOutput,
  TerminalShell,
} from "../../lib/types";
import { devicesApi } from "./api";

const activeStatuses = new Set(["STARTING", "RUNNING", "CLOSING"]);
const terminalInputBatchDelayMs = 16;

function shellTitle(shell: TerminalShell) {
  return shell === "CMD" ? "Command Prompt" : "PowerShell";
}

function terminalFailureMessage(errorCode: string) {
  const messages: Record<string, string> = {
    terminal_elevation_cancelled: "Windows elevation was cancelled. The terminal was not opened.",
    terminal_elevation_required: "Windows did not provide an elevated user token.",
    terminal_interactive_user_unavailable: "No active Windows desktop user session is available on this device.",
    terminal_interactive_user_required: "The active Windows desktop session is not running as a regular user.",
    terminal_interactive_session_privilege_missing: "The LabGuard service cannot start a process in the active Windows user session.",
    terminal_user_worker_start_timeout: "The terminal did not start before the Windows user-session launch timed out.",
  };
  return messages[errorCode] ?? `Terminal failed to start (${errorCode}).`;
}

function TerminalSessionPane({
  session,
  selected,
  onSessionUpdate,
}: {
  session: TerminalSession;
  selected: boolean;
  onSessionUpdate: (session: TerminalSession) => void;
}) {
  const [terminalError, setTerminalError] = useState<string | null>(null);
  const terminalHost = useRef<HTMLDivElement>(null);
  const terminal = useRef<Terminal | null>(null);
  const fitTerminal = useRef<(() => void) | null>(null);
  const cursor = useRef(0);
  const sessionStatus = useRef(session.status);

  useEffect(() => {
    sessionStatus.current = session.status;
  }, [session.status]);

  useEffect(() => {
    if (!selected) return;
    const stream = devicesApi.terminalOutputStream(session.id, cursor.current);
    stream.onmessage = (event: MessageEvent<string>) => {
      let output: TerminalSessionOutput;
      try {
        output = JSON.parse(event.data) as TerminalSessionOutput;
      } catch {
        setTerminalError("The terminal output stream returned invalid data.");
        return;
      }
      onSessionUpdate({
        id: output.id,
        device_id: output.device_id,
        device_label: output.device_label,
        shell: output.shell,
        execution_mode: output.execution_mode,
        reason: output.reason,
        status: output.status,
        created_at: output.created_at,
        expires_at: output.expires_at,
        identity: output.identity,
        pid: output.pid,
        error_code: output.error_code,
        exit_code: output.exit_code,
      });
      const wasRunning = sessionStatus.current === "RUNNING";
      sessionStatus.current = output.status;
      if (!wasRunning && output.status === "RUNNING") fitTerminal.current?.();

      const instance = terminal.current;
      if (instance && output.cursor > cursor.current) {
        if (output.truncated) {
          instance.writeln("\r\n[Earlier terminal output was discarded to keep the session buffer bounded.]\r\n");
        }
        if (output.output) instance.write(output.output);
        cursor.current = output.cursor;
      }
      setTerminalError(null);
      if (!activeStatuses.has(output.status)) stream.close();
    };
    stream.onerror = () => {
      if (activeStatuses.has(sessionStatus.current)) {
        setTerminalError("Terminal output connection interrupted; reconnecting.");
      }
    };
    return () => stream.close();
  }, [onSessionUpdate, selected, session.id]);

  useEffect(() => {
    if (!terminalHost.current) return;
    const instance = new Terminal({
      cursorBlink: true,
      convertEol: true,
      fontFamily: '"Cascadia Code", Consolas, "Courier New", monospace',
      fontSize: 13,
      scrollback: 3000,
      theme: {
        background: "#0b1220",
        foreground: "#e2e8f0",
        cursor: "#7dd3fc",
        selectionBackground: "#334155",
      },
    });
    const fit = new FitAddon();
    instance.loadAddon(fit);
    instance.open(terminalHost.current);
    terminal.current = instance;

    const inputBuffer: string[] = [];
    let inputTimer: number | undefined;
    let resizeTimer: number | undefined;
    let resizeObserver: ResizeObserver | undefined;
    let pacingQueue = Promise.resolve();
    let nextInputAt = 0;
    const canSendInput = () => sessionStatus.current === "RUNNING";

    const flushInput = () => {
      inputTimer = undefined;
      if (!canSendInput() || inputBuffer.length === 0) return;
      const data = inputBuffer.join("");
      inputBuffer.length = 0;
      const chunks: string[] = [];
      let chunk = "";
      let chunkBytes = 0;
      const encoder = new TextEncoder();
      for (const character of data) {
        const byteLength = encoder.encode(character).length;
        if (chunk && chunkBytes + byteLength > 4096) {
          chunks.push(chunk);
          chunk = "";
          chunkBytes = 0;
        }
        chunk += character;
        chunkBytes += byteLength;
      }
      if (chunk) chunks.push(chunk);
      for (const part of chunks) {
        pacingQueue = pacingQueue.then(async () => {
          const byteLength = encoder.encode(part).length;
          const delayMs = Math.max(0, nextInputAt - Date.now());
          if (delayMs) await new Promise((resolve) => window.setTimeout(resolve, delayMs));
          void devicesApi.sendTerminalInput(session.id, part)
            .then(() => setTerminalError(null))
            .catch((error: unknown) => {
              setTerminalError(error instanceof Error ? error.message : "Terminal input failed.");
            });
          nextInputAt = Date.now() + Math.ceil((byteLength / (24 * 1024)) * 1000);
        });
      }
    };

    const dataSubscription = instance.onData((data) => {
      if (!canSendInput()) return;
      inputBuffer.push(data);
      if (inputTimer === undefined) {
        inputTimer = window.setTimeout(flushInput, terminalInputBatchDelayMs);
      }
    });
    const fitAndResize = () => {
      try {
        fit.fit();
        if (canSendInput()) {
          if (resizeTimer !== undefined) window.clearTimeout(resizeTimer);
          resizeTimer = window.setTimeout(() => {
            void devicesApi.resizeTerminal(session.id, instance.cols, instance.rows).catch((error: unknown) => {
              setTerminalError(error instanceof Error ? error.message : "Terminal resize failed.");
            });
          }, 100);
        }
      } catch {
        // The terminal can be hidden while another terminal tab is selected.
      }
    };
    fitTerminal.current = fitAndResize;
    resizeObserver = new ResizeObserver(fitAndResize);
    resizeObserver.observe(terminalHost.current);
    window.addEventListener("resize", fitAndResize);

    return () => {
      if (inputTimer !== undefined) window.clearTimeout(inputTimer);
      if (resizeTimer !== undefined) window.clearTimeout(resizeTimer);
      resizeObserver?.disconnect();
      window.removeEventListener("resize", fitAndResize);
      dataSubscription.dispose();
      instance.dispose();
      terminal.current = null;
      fitTerminal.current = null;
    };
  }, [session.id]);

  useEffect(() => {
    if (!selected) return;
    const frame = window.requestAnimationFrame(() => fitTerminal.current?.());
    return () => window.cancelAnimationFrame(frame);
  }, [selected]);

  const currentSession = session;
  const isActive = activeStatuses.has(currentSession.status);

  return (
    <section
      id={`terminal-panel-${session.id}`}
      hidden={!selected}
      role="tabpanel"
      aria-labelledby={`terminal-tab-${session.id}`}
      aria-label={`${shellTitle(session.shell)} terminal`}
      className="overflow-hidden border-t border-[var(--color-border)]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 bg-[var(--color-surface-subtle)] px-3 py-2 text-[11px]">
        <div className="min-w-0">
          <p className="font-semibold">
            {currentSession.status} · PID {currentSession.pid ?? "pending"}
          </p>
          <p className="break-all text-[var(--color-muted)]">
            {currentSession.identity ? `Running as ${currentSession.identity}` : `Starting on ${currentSession.device_label}…`}
            {currentSession.expires_at
              ? ` · Expires ${new Date(currentSession.expires_at).toLocaleTimeString()}`
              : ""}
          </p>
        </div>
      </div>
      {currentSession.status === "FAILED" && currentSession.error_code && (
        <p role="alert" className="border-t border-red-200 px-3 py-2 text-[11px] text-red-700 dark:border-red-900 dark:text-red-300">
          {terminalFailureMessage(currentSession.error_code)}
        </p>
      )}
      {currentSession.status === "STARTING" && (
        <p className="px-3 py-2 text-[11px] text-[var(--color-muted)]">Waiting for the endpoint to start the shell. Admin mode may be waiting for a Windows UAC prompt.</p>
      )}
      <div ref={terminalHost} className="h-[390px] min-h-[240px] w-full bg-[#0b1220] p-2" />
      <p className="border-t border-[var(--color-border)] px-3 py-2 text-[10px] text-[var(--color-muted)]">
        {isActive ? "Focus the terminal to type. Output is held in memory and discarded after the session closes." : "This session has ended. Its buffered output remains available until you close this tab."}
      </p>
      {terminalError && (
        <p role="alert" className="border-t border-red-200 px-3 py-2 text-[11px] text-red-700 dark:border-red-900 dark:text-red-300">
          {terminalError}
        </p>
      )}
    </section>
  );
}

export function DeviceTerminal({ deviceId, isOnline }: { deviceId: string; isOnline: boolean }) {
  const queryClient = useQueryClient();
  const [shell, setShell] = useState<TerminalShell>("POWERSHELL");
  const [executionMode, setExecutionMode] = useState<TerminalExecutionMode>("CURRENT");
  const [knownSessions, setKnownSessions] = useState<Record<string, TerminalSession>>({});
  const [dismissedSessionIds, setDismissedSessionIds] = useState<Set<string>>(new Set());
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [selectionInitializedFor, setSelectionInitializedFor] = useState<string | null>(null);
  const [terminalError, setTerminalError] = useState<string | null>(null);
  const [closingSessionId, setClosingSessionId] = useState<string | null>(null);

  const sessionsQuery = useQuery({
    queryKey: ["terminal-sessions", deviceId],
    queryFn: devicesApi.terminalSessions,
    refetchInterval: 2000,
    retry: false,
  });

  const rememberSession = useCallback((session: TerminalSession) => {
    setKnownSessions((previous) => {
      if (dismissedSessionIds.has(session.id)) return previous;
      const existing = previous[session.id];
      if (existing && existing.status === session.status && existing.pid === session.pid
          && existing.identity === session.identity && existing.exit_code === session.exit_code
          && existing.error_code === session.error_code) return previous;
      return { ...previous, [session.id]: { ...existing, ...session } };
    });
  }, [dismissedSessionIds]);

  useEffect(() => {
    const serverSessions = sessionsQuery.data?.sessions ?? [];
    for (const session of serverSessions) {
      if (session.device_id === deviceId) rememberSession(session);
    }
    if (!sessionsQuery.isSuccess || selectionInitializedFor === deviceId) return;
    const firstSession = serverSessions.find((session) => session.device_id === deviceId);
    if (firstSession) {
      setSelectedSessionId(firstSession.id);
      setShowCreateForm(false);
    } else {
      setSelectedSessionId(null);
      setShowCreateForm(true);
    }
    setSelectionInitializedFor(deviceId);
  }, [deviceId, rememberSession, selectionInitializedFor, sessionsQuery.data?.sessions, sessionsQuery.isSuccess]);

  const openMutation = useMutation({
    mutationFn: (request: {
      device_id: string;
      shell: TerminalShell;
      execution_mode: TerminalExecutionMode;
      cols: number;
      rows: number;
    }) => devicesApi.openTerminal(request),
    onSuccess: (session) => {
      rememberSession(session);
      setTerminalError(null);
      setSelectedSessionId(session.id);
      setShowCreateForm(false);
      void queryClient.invalidateQueries({ queryKey: ["terminal-sessions"] });
    },
    onError: (error) => setTerminalError(error instanceof Error ? error.message : "Could not open terminal."),
  });

  const closeMutation = useMutation({
    mutationFn: devicesApi.closeTerminal,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["terminal-sessions"] }),
  });

  const sessionTabs = Object.values(knownSessions)
    .filter((session) => session.device_id === deviceId && !dismissedSessionIds.has(session.id))
    .sort((left, right) => left.created_at.localeCompare(right.created_at));
  const selectedSession = sessionTabs.find((session) => session.id === selectedSessionId);
  const activeCount = sessionTabs.filter((session) => activeStatuses.has(session.status)).length;

  const closeTab = async (session: TerminalSession) => {
    if (activeStatuses.has(session.status)) {
      setClosingSessionId(session.id);
      try {
        await closeMutation.mutateAsync(session.id);
        setTerminalError(null);
      } catch (error) {
        setTerminalError(error instanceof Error ? error.message : "Could not close terminal.");
        setClosingSessionId(null);
        return;
      }
      setClosingSessionId(null);
    }
    setDismissedSessionIds((previous) => new Set(previous).add(session.id));
    setKnownSessions((previous) => {
      const next = { ...previous };
      delete next[session.id];
      return next;
    });
    if (selectedSessionId === session.id) {
      const nextSession = sessionTabs.find((item) => item.id !== session.id);
      if (nextSession) {
        setSelectedSessionId(nextSession.id);
        setShowCreateForm(false);
      } else {
        setSelectedSessionId(null);
        setShowCreateForm(true);
      }
    }
  };

  const startTerminal = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!isOnline) return;
    const confirmed = window.confirm(
      `Open an unrestricted ${shellTitle(shell)} on this device? ` +
      "User mode runs as the active Windows desktop user. Admin mode asks Windows to elevate the shell and may show a UAC consent or administrator-credentials prompt.",
    );
    if (!confirmed) return;
    setTerminalError(null);
    openMutation.mutate({
      device_id: deviceId,
      shell,
      execution_mode: executionMode,
      cols: 100,
      rows: 30,
    });
  };

  return (
    <div className="space-y-3">
      {/* <div className="flex items-start gap-2 rounded border border-amber-700/70 bg-amber-950/25 px-3 py-2 text-[11px] text-amber-100">
        <AlertTriangle className="mt-0.5 shrink-0" size={14} />
        <p>Unrestricted terminal.</p>
      </div> */}
      {(terminalError || sessionsQuery.error) && (
        <p role="alert" className="text-[11px] text-red-700 dark:text-red-300">
          {terminalError ?? sessionsQuery.error?.message}
        </p>
      )}

      <section aria-label="Remote terminals" className="overflow-hidden rounded border border-[var(--color-border)]">
        <div role="tablist" aria-label="Terminal sessions" className="flex min-h-10 items-stretch gap-1 overflow-x-auto bg-[var(--color-surface-subtle)] p-1">
          {sessionTabs.map((session) => {
            const active = session.id === selectedSessionId && !showCreateForm;
            return (
              <div
                key={session.id}
                role="presentation"
                className={`flex shrink-0 items-center rounded border text-[11px] ${active ? "border-[var(--color-border)] bg-[var(--color-surface)]" : "border-transparent"}`}
              >
                <button
                  type="button"
                  id={`terminal-tab-${session.id}`}
                  role="tab"
                  aria-selected={active}
                  aria-controls={`terminal-panel-${session.id}`}
                  onClick={() => {
                    setSelectedSessionId(session.id);
                    setShowCreateForm(false);
                    setTerminalError(null);
                  }}
                  className="flex min-w-0 items-center gap-2 px-2.5 py-1.5 text-left hover:bg-[var(--color-surface)]"
                  title={`${shellTitle(session.shell)} · PID ${session.pid ?? "pending"}`}
                >
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${session.status === "RUNNING" ? "bg-emerald-500" : activeStatuses.has(session.status) ? "bg-amber-400" : "bg-slate-500"}`} />
                  <span className="font-medium">{shellTitle(session.shell)}</span>
                  <span className="font-mono text-[10px] text-[var(--color-muted)]">PID {session.pid ?? "…"}</span>
                </button>
                <button
                  type="button"
                  aria-label={`${activeStatuses.has(session.status) ? "Close" : "Remove"} ${shellTitle(session.shell)} terminal`}
                  title={activeStatuses.has(session.status) ? "Close terminal" : "Close tab"}
                  disabled={closingSessionId === session.id}
                  onClick={() => void closeTab(session)}
                  className="mr-1 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-[var(--color-muted)] hover:bg-[var(--color-border)] hover:text-[var(--color-foreground)] disabled:opacity-50"
                >
                  {closingSessionId === session.id
                    ? <RefreshCw size={12} className="animate-spin" />
                    : <X size={13} />}
                </button>
              </div>
            );
          })}
          <button
            type="button"
            aria-label="New terminal"
            title={activeCount >= 4 ? "Maximum of four active terminals on this device" : "New terminal"}
            disabled={!isOnline || activeCount >= 4}
            onClick={() => {
              setSelectedSessionId(null);
              setShowCreateForm(true);
              setTerminalError(null);
            }}
            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded text-[var(--color-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)] disabled:opacity-40"
          >
            <Plus size={16} />
          </button>
        </div>

        {selectedSession && !showCreateForm && (
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2">
            <p className="m-0 text-[11px] text-[var(--color-muted)]">
              <strong className="text-[var(--color-foreground)]">{selectedSession.device_label}</strong>
              {" · "}{selectedSession.execution_mode === "ELEVATED" ? "Admin mode" : "User mode"}
              {" · Automatically closes after 60 minutes"}
            </p>
            <Button
              className="border-red-300 text-red-700"
              disabled={closingSessionId === selectedSession.id}
              onClick={() => void closeTab(selectedSession)}
            >
              <X size={13} />
              {closingSessionId === selectedSession.id ? "Closing…" : "Close terminal"}
            </Button>
          </div>
        )}

        {sessionTabs.map((session) => (
          <TerminalSessionPane
            key={session.id}
            session={session}
            selected={session.id === selectedSessionId && !showCreateForm}
            onSessionUpdate={rememberSession}
          />
        ))}

        {showCreateForm && (
          <form onSubmit={startTerminal} className="space-y-3 border-t border-[var(--color-border)] p-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="grid gap-1 text-[11px] font-medium">
                Shell
                <select value={shell} onChange={(event) => setShell(event.target.value as TerminalShell)} className="min-h-9 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]">
                  <option value="POWERSHELL">PowerShell</option>
                  <option value="CMD">Command Prompt</option>
                </select>
              </label>
              <label className="grid gap-1 text-[11px] font-medium">
                Execution mode
                <select value={executionMode} onChange={(event) => setExecutionMode(event.target.value as TerminalExecutionMode)} className="min-h-9 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]">
                  <option value="CURRENT">User mode</option>
                  <option value="ELEVATED">Admin mode</option>
                </select>
              </label>
            </div>
            <p className="text-[10px] text-[var(--color-muted)]">
              User mode runs as the active Windows desktop user. Admin mode asks Windows to elevate the shell in that session; Windows may request consent or administrator credentials. The session shows the account and elevation state it actually receives.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" className="gap-1.5" disabled={!isOnline || openMutation.isPending}>
                {openMutation.isPending ? <RefreshCw size={13} className="animate-spin" /> : <Play size={13} />}
                {openMutation.isPending ? "Opening…" : "Open terminal"}
              </Button>
              {!isOnline && <span className="text-[10px] text-[var(--color-muted)]">The device must be online to start a terminal.</span>}
            </div>
          </form>
        )}

        {!showCreateForm && !selectedSession && sessionsQuery.isSuccess && (
          <div className="border-t border-[var(--color-border)] px-3 py-5 text-center text-[11px] text-[var(--color-muted)]">
            No terminal selected. Use + to open one.
          </div>
        )}
      </section>
    </div>
  );
}
