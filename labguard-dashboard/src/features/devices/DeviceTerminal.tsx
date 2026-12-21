import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import {
  AlertTriangle,
  ArrowDownToLine,
  Check,
  Command,
  Copy,
  Eraser,
  Loader2,
  Maximize2,
  Minimize2,
  Minus,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Terminal as TerminalIcon,
  User,
  WifiOff,
  X,
} from "lucide-react";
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

function statusBadge(status: string) {
  if (status === "RUNNING")
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-success-soft)] px-2 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-success)]">
        <span className="h-1.5 w-1.5 rounded-full bg-[var(--color-success)] motion-safe:animate-pulse" />
        RUNNING
      </span>
    );
  if (status === "STARTING" || status === "CLOSING")
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-warning-soft)] px-2 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-warning)]">
        <Loader2 size={11} className="animate-spin" aria-hidden="true" />
        {status}
      </span>
    );
  if (status === "FAILED")
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-danger-soft)] px-2 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-danger)]">
        <AlertTriangle size={11} aria-hidden="true" />
        FAILED
      </span>
    );
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-muted)]">
      <span className="h-1.5 w-1.5 rounded-full bg-[var(--color-muted)]" />
      {status}
    </span>
  );
}

function expiryLabel(expiresAt: string, now: number) {
  const ms = new Date(expiresAt).getTime() - now;
  if (!Number.isFinite(ms)) return "";
  if (ms <= 0) return "expiring now";
  const minutes = Math.round(ms / 60_000);
  if (minutes < 1) return "expires in under a minute";
  if (minutes < 60) return `expires in ${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return `expires in ${hours}h${rest ? ` ${rest}m` : ""}`;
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
  const [fontSize, setFontSize] = useState(13);
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const terminalHost = useRef<HTMLDivElement>(null);
  const terminal = useRef<Terminal | null>(null);
  const fitTerminal = useRef<(() => void) | null>(null);
  const cursor = useRef(0);
  const sessionStatus = useRef(session.status);

  useEffect(() => {
    sessionStatus.current = session.status;
  }, [session.status]);

  useEffect(() => {
    if (!session.expires_at || !activeStatuses.has(session.status)) return;
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [session.expires_at, session.status]);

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

  useEffect(() => {
    const instance = terminal.current;
    if (!instance) return;
    instance.options.fontSize = fontSize;
    fitTerminal.current?.();
  }, [fontSize]);

  const currentSession = session;
  const isActive = activeStatuses.has(currentSession.status);
  const isElevated = currentSession.execution_mode === "ELEVATED";

  const copySelection = async () => {
    const selection = terminal.current?.getSelection() ?? "";
    if (!selection) return;
    try {
      await navigator.clipboard.writeText(selection);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setTerminalError("Could not copy the terminal selection.");
    }
    terminal.current?.focus();
  };

  const toolButton =
    "inline-flex h-7 items-center gap-1 rounded-md px-2 text-[11px] font-medium text-[var(--color-muted)] outline-none motion-safe:transition hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-40";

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
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {statusBadge(currentSession.status)}
          <span className="rounded-md bg-[var(--color-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
            PID {currentSession.pid ?? "pending"}
          </span>
          {currentSession.identity ? (
            <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold ${isElevated ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]" : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"}`}>
              {isElevated ? <ShieldAlert size={11} aria-hidden="true" /> : <User size={11} aria-hidden="true" />}
              {currentSession.identity}
            </span>
          ) : (
            <span className="text-[var(--color-muted)]">Starting on {currentSession.device_label}…</span>
          )}
          {currentSession.exit_code != null && (
            <span className="rounded-md bg-[var(--color-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
              exit {currentSession.exit_code}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 text-[var(--color-muted)]">
          {currentSession.expires_at && isActive && (
            <span title={new Date(currentSession.expires_at).toLocaleString()}>
              {expiryLabel(currentSession.expires_at, now)}
            </span>
          )}
          <div className="flex items-center gap-0.5" role="toolbar" aria-label="Terminal tools">
            <button type="button" className={toolButton} title="Copy selection" aria-label="Copy terminal selection" onClick={() => void copySelection()}>
              {copied ? <Check size={13} className="text-[var(--color-success)]" /> : <Copy size={13} />}
              <span className="hidden sm:inline">{copied ? "Copied" : "Copy"}</span>
            </button>
            <button
              type="button"
              className={toolButton}
              title="Clear terminal"
              aria-label="Clear terminal"
              onClick={() => {
                terminal.current?.clear();
                terminal.current?.focus();
              }}
            >
              <Eraser size={13} />
              <span className="hidden sm:inline">Clear</span>
            </button>
            <button
              type="button"
              className={toolButton}
              title="Scroll to bottom"
              aria-label="Scroll terminal to bottom"
              onClick={() => {
                terminal.current?.scrollToBottom();
                terminal.current?.focus();
              }}
            >
              <ArrowDownToLine size={13} />
            </button>
            <span className="mx-0.5 h-4 w-px bg-[var(--color-border)]" aria-hidden="true" />
            <button
              type="button"
              className={toolButton}
              title="Decrease font size"
              aria-label="Decrease terminal font size"
              disabled={fontSize <= 11}
              onClick={() => setFontSize((value) => Math.max(11, value - 1))}
            >
              <Minus size={13} />
            </button>
            <span className="min-w-6 text-center font-mono text-[10px]" aria-label={`Font size ${fontSize}`}>{fontSize}</span>
            <button
              type="button"
              className={toolButton}
              title="Increase font size"
              aria-label="Increase terminal font size"
              disabled={fontSize >= 16}
              onClick={() => setFontSize((value) => Math.min(16, value + 1))}
            >
              <Plus size={13} />
            </button>
            <span className="mx-0.5 h-4 w-px bg-[var(--color-border)]" aria-hidden="true" />
            <button
              type="button"
              className={toolButton}
              title={expanded ? "Restore terminal height" : "Expand terminal height"}
              aria-label={expanded ? "Restore terminal height" : "Expand terminal height"}
              aria-pressed={expanded}
              onClick={() => setExpanded((value) => !value)}
            >
              {expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
            </button>
          </div>
        </div>
      </div>
      {currentSession.status === "FAILED" && currentSession.error_code && (
        <div role="alert" className="flex items-start gap-2 border-t border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
          <AlertTriangle size={14} className="mt-px shrink-0" aria-hidden="true" />
          <p>{terminalFailureMessage(currentSession.error_code)}</p>
        </div>
      )}
      {currentSession.status === "STARTING" && (
        <div role="status" className="flex items-start gap-2 border-t border-[var(--color-border)] bg-[var(--color-warning-soft)] px-3 py-2.5 text-[11px] text-[var(--color-warning)]">
          <Loader2 size={14} className="mt-px shrink-0 animate-spin" aria-hidden="true" />
          <p>
            Waiting for the endpoint to start the shell.
            {isElevated ? " Admin mode may be waiting for a Windows UAC prompt on the device — approve it there to continue." : ""}
          </p>
        </div>
      )}
      <div
        ref={terminalHost}
        className={`${expanded ? "h-[70vh]" : "h-[390px]"} min-h-[240px] w-full bg-[#0b1220] p-2 motion-safe:transition-[height]`}
      />
      <p className="border-t border-[var(--color-border)] px-3 py-2 text-[10px] text-[var(--color-muted)]">
        {isActive ? (
          <>
            Focus the terminal to type. Select text, then use Copy or{" "}
            <kbd className="rounded border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-1 font-mono text-[9px]">Ctrl</kbd>
            {" + "}
            <kbd className="rounded border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-1 font-mono text-[9px]">Shift</kbd>
            {" + "}
            <kbd className="rounded border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-1 font-mono text-[9px]">C</kbd>
            . Output is held in memory and discarded after the session closes.
          </>
        ) : (
          "This session has ended. Its buffered output remains available until you close this tab."
        )}
      </p>
      {terminalError && (
        <div role="alert" className="flex items-start gap-2 border-t border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
          <WifiOff size={14} className="mt-px shrink-0" aria-hidden="true" />
          <p>{terminalError}</p>
        </div>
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
  const [confirmOpen, setConfirmOpen] = useState(false);
  const cancelConfirmRef = useRef<HTMLButtonElement>(null);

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

  useEffect(() => {
    if (!confirmOpen) return;
    cancelConfirmRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !openMutation.isPending) setConfirmOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmOpen, openMutation.isPending]);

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
    setTerminalError(null);
    setConfirmOpen(true);
  };

  const confirmStartTerminal = () => {
    setTerminalError(null);
    openMutation.mutate(
      {
        device_id: deviceId,
        shell,
        execution_mode: executionMode,
        cols: 100,
        rows: 30,
      },
      {
        onSuccess: () => setConfirmOpen(false),
        // On error the dialog stays open and shows terminalError for retry.
      },
    );
  };

  const selectTabByOffset = (currentId: string, offset: number) => {
    const index = sessionTabs.findIndex((item) => item.id === currentId);
    if (index < 0 || sessionTabs.length === 0) return;
    const next = sessionTabs[(index + offset + sessionTabs.length) % sessionTabs.length];
    setSelectedSessionId(next.id);
    setShowCreateForm(false);
    setTerminalError(null);
    window.requestAnimationFrame(() => {
      document.getElementById(`terminal-tab-${next.id}`)?.focus();
    });
  };

  const shellCard = (
    value: TerminalShell,
    title: string,
    description: string,
    Icon: typeof TerminalIcon,
  ) => {
    const selected = shell === value;
    return (
      <button
        type="button"
        role="radio"
        aria-checked={selected}
        onClick={() => setShell(value)}
        className={`flex items-start gap-3 rounded-xl border p-3 text-left outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
          selected
            ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] ring-1 ring-[var(--color-primary)]"
            : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"
        }`}
      >
        <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg ${selected ? "bg-[var(--color-surface)] text-[var(--color-primary)]" : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`}>
          <Icon size={17} aria-hidden="true" />
        </span>
        <span className="min-w-0">
          <span className="flex items-center gap-2 text-[12px] font-semibold text-[var(--color-foreground)]">
            {title}
            {selected && <Check size={13} className="text-[var(--color-primary)]" aria-hidden="true" />}
          </span>
          <span className="mt-0.5 block text-[11px] leading-relaxed text-[var(--color-muted)]">{description}</span>
        </span>
      </button>
    );
  };

  const modeCard = (
    value: TerminalExecutionMode,
    title: string,
    description: string,
    Icon: typeof User,
    admin: boolean,
  ) => {
    const selected = executionMode === value;
    return (
      <button
        type="button"
        role="radio"
        aria-checked={selected}
        onClick={() => setExecutionMode(value)}
        className={`flex items-start gap-3 rounded-xl border p-3 text-left outline-none motion-safe:transition focus-visible:ring-2 ${
          admin
            ? `focus-visible:ring-[var(--color-warning)] ${selected ? "border-[var(--color-warning)] bg-[var(--color-warning-soft)] ring-1 ring-[var(--color-warning)]" : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"}`
            : `focus-visible:ring-[var(--color-primary)] ${selected ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] ring-1 ring-[var(--color-primary)]" : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"}`
        }`}
      >
        <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg ${
          selected
            ? `bg-[var(--color-surface)] ${admin ? "text-[var(--color-warning)]" : "text-[var(--color-primary)]"}`
            : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"
        }`}>
          <Icon size={17} aria-hidden="true" />
        </span>
        <span className="min-w-0">
          <span className="flex items-center gap-2 text-[12px] font-semibold text-[var(--color-foreground)]">
            {title}
            {selected && <Check size={13} className={admin ? "text-[var(--color-warning)]" : "text-[var(--color-primary)]"} aria-hidden="true" />}
          </span>
          <span className="mt-0.5 block text-[11px] leading-relaxed text-[var(--color-muted)]">{description}</span>
        </span>
      </button>
    );
  };

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-[11px] leading-relaxed text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200" role="note">
        <AlertTriangle className="mt-px shrink-0" size={15} aria-hidden="true" />
        <p>
          <strong>Unrestricted terminal.</strong> Commands run directly on this device with the
          selected account's full permissions. Only open a session when you intend to run
          commands on it.
        </p>
      </div>
      {(terminalError || sessionsQuery.error) && !confirmOpen && (
        <div role="alert" className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
          <WifiOff size={14} className="mt-px shrink-0" aria-hidden="true" />
          <p>{terminalError ?? sessionsQuery.error?.message}</p>
        </div>
      )}

      <section aria-label="Remote terminals" className="overflow-hidden rounded-2xl border border-[var(--color-border)] shadow-sm ring-1 ring-[var(--color-border)]">
        <div className="bg-[var(--color-surface-subtle)] p-1">
          <div role="tablist" aria-label="Terminal sessions" className="flex min-h-10 items-stretch gap-1 overflow-x-auto p-1 scroll-px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
            {sessionTabs.map((session) => {
              const active = session.id === selectedSessionId && !showCreateForm;
              const ended = !activeStatuses.has(session.status);
              return (
                <div
                  key={session.id}
                  role="presentation"
                  className={`flex shrink-0 items-center rounded-xl text-[11px] motion-safe:transition ${
                    active
                      ? "bg-[var(--color-surface)] shadow-sm ring-1 ring-[var(--color-border)]"
                      : "hover:bg-[var(--color-surface)]"
                  }`}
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
                    onKeyDown={(event) => {
                      if (event.key === "ArrowRight") {
                        event.preventDefault();
                        selectTabByOffset(session.id, 1);
                      } else if (event.key === "ArrowLeft") {
                        event.preventDefault();
                        selectTabByOffset(session.id, -1);
                      }
                    }}
                    className="flex min-w-0 items-center gap-2 rounded-xl px-2.5 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)]"
                    title={`${shellTitle(session.shell)} · PID ${session.pid ?? "pending"}`}
                  >
                    <span className={`h-2 w-2 shrink-0 rounded-full ${session.status === "RUNNING" ? "bg-emerald-500 motion-safe:animate-pulse" : activeStatuses.has(session.status) ? "bg-amber-400" : session.status === "FAILED" ? "bg-red-500" : "bg-slate-400"}`} />
                    {session.shell === "CMD" ? (
                      <Command size={13} className="shrink-0 text-[var(--color-muted)]" aria-hidden="true" />
                    ) : (
                      <TerminalIcon size={13} className="shrink-0 text-[var(--color-muted)]" aria-hidden="true" />
                    )}
                    <span className={`font-medium ${active ? "text-[var(--color-foreground)]" : "text-[var(--color-muted)]"}`}>
                      {shellTitle(session.shell)}
                    </span>
                    <span className="font-mono text-[10px] text-[var(--color-muted)]">PID {session.pid ?? "…"}</span>
                    {session.execution_mode === "ELEVATED" && (
                      <span className="inline-flex items-center gap-0.5 rounded-full bg-[var(--color-warning-soft)] px-1.5 py-px text-[9px] font-bold text-[var(--color-warning)]" title="Admin mode">
                        <ShieldAlert size={10} aria-hidden="true" />
                        ADMIN
                      </span>
                    )}
                    {ended && session.exit_code != null && (
                      <span className="rounded-full bg-[var(--color-surface-subtle)] px-1.5 py-px font-mono text-[9px] font-semibold text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                        exit {session.exit_code}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    aria-label={`${activeStatuses.has(session.status) ? "Close" : "Remove"} ${shellTitle(session.shell)} terminal`}
                    title={activeStatuses.has(session.status) ? "Close terminal" : "Close tab"}
                    disabled={closingSessionId === session.id}
                    onClick={() => void closeTab(session)}
                    className="mr-1 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-[var(--color-muted)] outline-none motion-safe:transition hover:bg-[var(--color-danger-soft)] hover:text-[var(--color-danger)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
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
              className={`inline-flex h-9 shrink-0 items-center justify-center gap-1 rounded-xl px-2 text-[11px] font-medium outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-40 ${
                showCreateForm
                  ? "bg-[var(--color-surface)] text-[var(--color-primary)] shadow-sm ring-1 ring-[var(--color-border)]"
                  : "text-[var(--color-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)]"
              }`}
            >
              <Plus size={15} />
              <span className="hidden sm:inline">New</span>
            </button>
            <span className="ml-auto hidden shrink-0 items-center px-2 text-[10px] font-medium text-[var(--color-muted)] md:inline-flex" title="Active terminals on this device">
              {activeCount}/4 active
            </span>
          </div>
        </div>

        {selectedSession && !showCreateForm && (
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2">
            <p className="m-0 flex flex-wrap items-center gap-2 text-[11px] text-[var(--color-muted)]">
              <strong className="text-[var(--color-foreground)]">{selectedSession.device_label}</strong>
              {selectedSession.execution_mode === "ELEVATED" ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-warning-soft)] px-2 py-0.5 text-[10px] font-bold text-[var(--color-warning)]">
                  <ShieldAlert size={11} aria-hidden="true" /> Admin mode
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[10px] font-bold text-[var(--color-primary)]">
                  <User size={11} aria-hidden="true" /> User mode
                </span>
              )}
              <span>Automatically closes after 60 minutes</span>
            </p>
            <Button
              className="gap-1.5 border-red-300 text-red-700 hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/30"
              disabled={closingSessionId === selectedSession.id}
              onClick={() => void closeTab(selectedSession)}
            >
              {closingSessionId === selectedSession.id
                ? <RefreshCw size={13} className="animate-spin" />
                : <X size={13} />}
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
          <form onSubmit={startTerminal} className="space-y-4 border-t border-[var(--color-border)] p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-2 text-[13px] font-semibold text-[var(--color-foreground)]">
                <span className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                  <TerminalIcon size={16} aria-hidden="true" />
                </span>
                New terminal session
              </h3>
              <span className="rounded-full bg-[var(--color-surface-subtle)] px-2 py-1 text-[10px] font-semibold text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                {activeCount}/4 active on this device
              </span>
            </div>
            <fieldset>
              <legend className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">Shell</legend>
              <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Shell">
                {shellCard("POWERSHELL", "PowerShell", "Modern Windows shell with cmdlets, scripting, and object pipelines.", TerminalIcon)}
                {shellCard("CMD", "Command Prompt", "Classic Windows command interpreter for batch commands and legacy tools.", Command)}
              </div>
            </fieldset>
            <fieldset>
              <legend className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">Execution mode</legend>
              <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Execution mode">
                {modeCard("CURRENT", "User mode", "Runs as the active Windows desktop user, with that account's permissions.", User, false)}
                {modeCard("ELEVATED", "Admin mode", "Asks Windows to elevate the shell in that session. Windows may request consent or administrator credentials (UAC).", ShieldAlert, true)}
              </div>
            </fieldset>
            <p className="flex items-start gap-1.5 text-[11px] leading-relaxed text-[var(--color-muted)]">
              <ShieldCheck size={13} className="mt-px shrink-0" aria-hidden="true" />
              The session shows the account and elevation state it actually receives once it starts.
            </p>
            {!isOnline && (
              <div role="status" className="flex items-start gap-2 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-2.5 text-[11px] text-[var(--color-muted)]">
                <WifiOff size={14} className="mt-px shrink-0" aria-hidden="true" />
                <p>The device must be online to start a terminal.</p>
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" className="gap-1.5" disabled={!isOnline || openMutation.isPending}>
                {openMutation.isPending ? <RefreshCw size={13} className="animate-spin" /> : <Play size={13} />}
                {openMutation.isPending ? "Opening…" : `Open ${shellTitle(shell)}`}
              </Button>
              {executionMode === "ELEVATED" && isOnline && (
                <span className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--color-warning)]">
                  <ShieldAlert size={13} aria-hidden="true" />
                  A UAC prompt may appear on the device.
                </span>
              )}
            </div>
          </form>
        )}

        {!showCreateForm && !selectedSession && sessionsQuery.isPending && sessionTabs.length === 0 && (
          <div role="status" className="flex flex-col items-center gap-2 border-t border-[var(--color-border)] px-3 py-8 text-center text-[11px] text-[var(--color-muted)]">
            <Loader2 size={20} className="animate-spin text-[var(--color-primary)]" aria-hidden="true" />
            <p>Loading terminal sessions…</p>
          </div>
        )}

        {!showCreateForm && !selectedSession && sessionsQuery.isSuccess && (
          <div className="flex flex-col items-center gap-2 border-t border-[var(--color-border)] px-3 py-8 text-center text-[11px] text-[var(--color-muted)]">
            <span className="grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-surface-subtle)] text-[var(--color-muted)]">
              <TerminalIcon size={20} aria-hidden="true" />
            </span>
            <p className="font-medium text-[var(--color-foreground)]">No terminal selected</p>
            <p>Use the + New button above to open one.</p>
          </div>
        )}
      </section>

      {confirmOpen && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4 backdrop-blur-sm"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !openMutation.isPending) setConfirmOpen(false);
          }}
        >
          <section
            className="w-full max-w-[480px] rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl ring-1 ring-[var(--color-border)]"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="open-terminal-title"
            aria-describedby="open-terminal-description"
          >
            <span className={`mb-3 grid h-11 w-11 place-items-center rounded-xl ${executionMode === "ELEVATED" ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]" : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"}`}>
              {executionMode === "ELEVATED" ? <ShieldAlert size={20} aria-hidden="true" /> : <TerminalIcon size={20} aria-hidden="true" />}
            </span>
            <h2 id="open-terminal-title" className="text-lg font-bold text-[var(--color-foreground)]">
              Open unrestricted {shellTitle(shell)}?
            </h2>
            <div className="mt-3 flex flex-wrap gap-1.5">
              <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-surface-subtle)] px-2 py-1 text-[11px] font-semibold text-[var(--color-foreground)] ring-1 ring-[var(--color-border)]">
                {shell === "CMD" ? <Command size={12} aria-hidden="true" /> : <TerminalIcon size={12} aria-hidden="true" />}
                {shellTitle(shell)}
              </span>
              {executionMode === "ELEVATED" ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-warning-soft)] px-2 py-1 text-[11px] font-bold text-[var(--color-warning)]">
                  <ShieldAlert size={12} aria-hidden="true" /> Admin mode
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-primary-soft)] px-2 py-1 text-[11px] font-bold text-[var(--color-primary)]">
                  <User size={12} aria-hidden="true" /> User mode
                </span>
              )}
            </div>
            <p id="open-terminal-description" className="my-3 text-sm leading-relaxed text-[var(--color-muted)]">
              User mode runs as the active Windows desktop user. Admin mode asks Windows to
              elevate the shell and may show a UAC consent or administrator-credentials prompt
              on the device.
            </p>
            {executionMode === "ELEVATED" && (
              <div className="mb-3 flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-[11px] leading-relaxed text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
                <ShieldAlert size={14} className="mt-px shrink-0" aria-hidden="true" />
                <p>Someone at the device may need to approve the UAC prompt before the shell starts. If it is declined, no terminal is opened.</p>
              </div>
            )}
            {terminalError && (
              <div role="alert" className="mb-3 flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300">
                <WifiOff size={14} className="mt-px shrink-0" aria-hidden="true" />
                <p>{terminalError}</p>
              </div>
            )}
            <div className="flex justify-end gap-2">
              <button
                type="button"
                ref={cancelConfirmRef}
                disabled={openMutation.isPending}
                onClick={() => setConfirmOpen(false)}
                className="inline-flex min-h-9 items-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-[12px] font-medium text-[var(--color-foreground)] outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
              >
                Cancel
              </button>
              <Button
                className={`gap-1.5 ${executionMode === "ELEVATED" ? "bg-amber-600 text-white hover:bg-amber-700" : ""}`}
                disabled={openMutation.isPending || !isOnline}
                onClick={confirmStartTerminal}
              >
                {openMutation.isPending ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
                {openMutation.isPending ? "Opening…" : "Open terminal"}
              </Button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
