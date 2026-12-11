import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { AlertTriangle, LockKeyhole, Play, RefreshCw, ShieldCheck, Square } from "lucide-react";
import "@xterm/xterm/css/xterm.css";
import { Button } from "../../components/ui";
import type { TerminalExecutionMode, TerminalSession, TerminalShell } from "../../lib/types";
import { devicesApi } from "./api";

const activeStatuses = new Set(["STARTING", "RUNNING", "CLOSING"]);

export function DeviceTerminal({ deviceId, isOnline }: { deviceId: string; isOnline: boolean }) {
  const queryClient = useQueryClient();
  const [shell, setShell] = useState<TerminalShell>("POWERSHELL");
  const [executionMode, setExecutionMode] = useState<TerminalExecutionMode>("CURRENT");
  const [reason, setReason] = useState("");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [terminalError, setTerminalError] = useState<string | null>(null);
  const terminalHost = useRef<HTMLDivElement>(null);
  const terminal = useRef<Terminal | null>(null);
  const cursor = useRef(0);
  const sessionStatus = useRef("");

  const gateQuery = useQuery({
    queryKey: ["terminal-gate", deviceId],
    queryFn: () => devicesApi.terminalGate(deviceId),
    enabled: isOnline,
    refetchInterval: 1500,
    retry: false,
  });
  const sessionsQuery = useQuery({
    queryKey: ["terminal-sessions"],
    queryFn: devicesApi.terminalSessions,
    refetchInterval: 2000,
    retry: false,
  });
  const activeSessions = (sessionsQuery.data?.sessions ?? []).filter(
    (session) => session.device_id === deviceId && activeStatuses.has(session.status),
  );

  useEffect(() => {
    if (!sessionId && activeSessions.length) setSessionId(activeSessions[0].id);
  }, [activeSessions, sessionId]);

  const openMutation = useMutation({
    mutationFn: async (request: {
      device_id: string;
      shell: TerminalShell;
      execution_mode: TerminalExecutionMode;
      reason: string;
      cols: number;
      rows: number;
    }) => {
      const gate = await devicesApi.terminalGate(deviceId);
      if (!gate.enabled) throw new Error("The physical terminal enablement gate is not active.");
      return devicesApi.openTerminal(request);
    },
    onSuccess: (session) => {
      setTerminalError(null);
      setSessionId(session.id);
      cursor.current = 0;
      void queryClient.invalidateQueries({ queryKey: ["terminal-sessions"] });
    },
  });
  const closeMutation = useMutation({
    mutationFn: devicesApi.closeTerminal,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["terminal-sessions"] });
    },
  });

  const sessionQuery = useQuery({
    queryKey: ["terminal-session", sessionId],
    queryFn: () => devicesApi.terminalSession(sessionId!, cursor.current),
    enabled: Boolean(sessionId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return !status || activeStatuses.has(status) ? 650 : false;
    },
    retry: false,
  });
  const session = sessionQuery.data;
  const sessionActive = Boolean(session && activeStatuses.has(session.status));

  useEffect(() => {
    sessionStatus.current = session?.status ?? "";
  }, [session?.status]);

  useEffect(() => {
    cursor.current = 0;
    terminal.current?.clear();
  }, [sessionId]);

  useEffect(() => {
    const instance = terminal.current;
    const output = sessionQuery.data;
    if (!instance || !output || output.cursor <= cursor.current) return;
    if (output.truncated) {
      instance.writeln("\r\n[Earlier terminal output was discarded to keep the session buffer bounded.]\r\n");
    }
    if (output.output) instance.write(output.output);
    cursor.current = output.cursor;
  }, [sessionQuery.data]);

  useEffect(() => {
    if (!sessionId || !terminalHost.current) return;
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
    let canSendInput = false;
    let sendQueue = Promise.resolve();
    let nextInputAt = 0;

    const flushInput = () => {
      inputTimer = undefined;
      if (!canSendInput || inputBuffer.length === 0) return;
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
        sendQueue = sendQueue.then(async () => {
          const byteLength = encoder.encode(part).length;
          const delayMs = Math.max(0, nextInputAt - Date.now());
          if (delayMs) await new Promise((resolve) => window.setTimeout(resolve, delayMs));
          await devicesApi.sendTerminalInput(sessionId, part);
          nextInputAt = Date.now() + Math.ceil((byteLength / (24 * 1024)) * 1000);
        })
          .then(() => setTerminalError(null))
          .catch((error: unknown) => {
            nextInputAt = Date.now() + 250;
            setTerminalError(error instanceof Error ? error.message : "Terminal input failed.");
          });
      }
    };
    const dataSubscription = instance.onData((data) => {
      if (!canSendInput) return;
      inputBuffer.push(data);
      if (inputTimer === undefined) inputTimer = window.setTimeout(flushInput, 35);
    });
    const fitAndResize = () => {
      try {
        fit.fit();
        if (canSendInput) {
          if (resizeTimer !== undefined) window.clearTimeout(resizeTimer);
          resizeTimer = window.setTimeout(() => {
            void devicesApi.resizeTerminal(sessionId, instance.cols, instance.rows).catch((error: unknown) => {
              setTerminalError(error instanceof Error ? error.message : "Terminal resize failed.");
            });
          }, 100);
        }
      } catch {
        // The panel can be temporarily hidden while its parent tab changes.
      }
    };
    fitAndResize();
    resizeObserver = new ResizeObserver(fitAndResize);
    resizeObserver.observe(terminalHost.current);
    window.addEventListener("resize", fitAndResize);

    const updateRunningState = () => {
      const wasRunning = canSendInput;
      canSendInput = sessionStatus.current === "RUNNING";
      if (canSendInput && !wasRunning) fitAndResize();
    };
    updateRunningState();
    const statusTimer = window.setInterval(updateRunningState, 250);

    return () => {
      if (inputTimer !== undefined) window.clearTimeout(inputTimer);
      if (resizeTimer !== undefined) window.clearTimeout(resizeTimer);
      window.clearInterval(statusTimer);
      resizeObserver?.disconnect();
      window.removeEventListener("resize", fitAndResize);
      dataSubscription.dispose();
      instance.dispose();
      terminal.current = null;
    };
  }, [sessionId, sessionActive]);

  const startTerminal = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!isOnline || reason.trim().length < 10) return;
    const confirmed = window.confirm(
      `Open an unrestricted ${shell === "CMD" ? "Command Prompt" : "PowerShell"} on this device? ` +
      "Commands run as the LabGuard agent identity. If the agent is elevated, the shell may have full system control.",
    );
    if (!confirmed) return;

    const refreshedGate = await gateQuery.refetch();
    if (!refreshedGate.data?.enabled) {
      setTerminalError("The physical terminal enablement gate is not active.");
      return;
    }
    openMutation.mutate({
      device_id: deviceId,
      shell,
      execution_mode: executionMode,
      reason: reason.trim(),
      cols: Math.min(240, Math.max(20, terminal.current?.cols ?? 100)),
      rows: Math.min(100, Math.max(5, terminal.current?.rows ?? 30)),
    });
  };

  const unavailableReason = !isOnline
    ? "The device must be online before a terminal can start."
    : gateQuery.data?.enabled
      ? null
      : gateQuery.data?.reason === "physical_gate_not_configured"
        ? "No trusted physical enablement provider is configured on this server."
        : gateQuery.data?.reason === "physical_gate_stale"
          ? "The physical enablement signal is stale. Re-enable it at the device."
          : gateQuery.data?.reason === "physical_gate_unavailable"
            ? "The server could not read the physical enablement signal."
            : gateQuery.data?.reason === "physical_gate_invalid"
              ? "The physical enablement provider returned an invalid signal."
              : "The physical terminal enablement control is off.";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-[12px] text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100">
        <div className="flex min-w-0 gap-2">
          <AlertTriangle className="mt-0.5 shrink-0" size={16} />
          <p>
            Unrestricted shell access can change or remove anything available to the agent account. Every session requires a fresh physical enablement signal and is limited to 20 minutes.
          </p>
        </div>
        <Button
          type="button"
          className="shrink-0 gap-1.5"
          disabled={!isOnline || gateQuery.isFetching}
          onClick={() => void gateQuery.refetch()}
        >
          {gateQuery.isFetching ? <RefreshCw size={13} className="animate-spin" /> : <LockKeyhole size={13} />}
          Refresh gate
        </Button>
      </div>

      <div className={`rounded-lg border p-3 text-[12px] ${gateQuery.data?.enabled ? "border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-100" : "border-[var(--color-border)] bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`}>
        <div className="flex items-center gap-2 font-semibold">
          <ShieldCheck size={15} />
          {gateQuery.data?.enabled ? "Physical enablement is active" : "Physical enablement is not active"}
        </div>
        {unavailableReason && <p className="mt-1">{unavailableReason}</p>}
        {gateQuery.data?.source && <p className="mt-1">Signal source: {gateQuery.data.source}</p>}
        {gateQuery.data?.observed_at && <p className="mt-1">Observed {new Date(gateQuery.data.observed_at).toLocaleTimeString()}.</p>}
        {gateQuery.error && <p role="alert" className="mt-1">{gateQuery.error.message}</p>}
      </div>

      {activeSessions.length > 1 && (
        <label className="flex flex-wrap items-center gap-2 text-[12px]">
          <span>Active terminal:</span>
          <select
            className="min-h-9 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2"
            value={sessionId ?? ""}
            onChange={(event) => setSessionId(event.target.value)}
          >
            {activeSessions.map((item) => (
              <option key={item.id} value={item.id}>{item.shell} · {item.execution_mode} · {item.status}</option>
            ))}
          </select>
        </label>
      )}

      {session && sessionActive ? (
        <section aria-label="Remote terminal session" className="overflow-hidden rounded-lg border border-[var(--color-border)]">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-2 text-[11px]">
            <div className="min-w-0">
              <strong>{session.shell === "CMD" ? "Command Prompt" : "PowerShell"} · {session.execution_mode}</strong>
              <p className="break-all text-[var(--color-muted)]">
                {session.identity ? `Running as ${session.identity}` : `Starting on ${session.device_label}…`}
              </p>
              <p className="text-[var(--color-muted)]">Reason: {session.reason} · Expires {new Date(session.expires_at).toLocaleTimeString()}</p>
            </div>
            <div className="flex items-center gap-2">
              <span className="rounded bg-[var(--color-surface)] px-2 py-1 font-semibold">{session.status}</span>
              <Button
                type="button"
                className="gap-1.5 border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
                disabled={closeMutation.isPending || session.status === "CLOSING"}
                onClick={() => closeMutation.mutate(session.id)}
              >
                <Square size={13} /> Close terminal
              </Button>
            </div>
          </div>
          {session.status === "STARTING" && <p className="px-3 py-2 text-[11px] text-[var(--color-muted)]">Waiting for the endpoint agent to start the shell…</p>}
          {session.status === "CLOSING" && <p className="px-3 py-2 text-[11px] text-[var(--color-muted)]">Closing the shell and its child processes…</p>}
          <div ref={terminalHost} className="h-[390px] min-h-[240px] w-full bg-[#0b1220] p-2" />
          <p className="border-t border-[var(--color-border)] px-3 py-2 text-[10px] text-[var(--color-muted)]">
            Focus the terminal to type. Output is held in memory for this session and is discarded after the session closes.
          </p>
          {(terminalError || sessionQuery.error || closeMutation.error) && (
            <p role="alert" className="border-t border-red-200 px-3 py-2 text-[11px] text-red-700 dark:border-red-900 dark:text-red-300">
              {terminalError ?? sessionQuery.error?.message ?? closeMutation.error?.message}
            </p>
          )}
        </section>
      ) : (
        <form onSubmit={startTerminal} className="space-y-3 rounded-lg border border-[var(--color-border)] p-4">
          {session && <p className="text-[11px] text-[var(--color-muted)]">Previous session ended ({session.status}{session.exit_code == null ? "" : `, exit ${session.exit_code}`}{session.error_code ? `, ${session.error_code}` : ""}).</p>}
          {activeSessions.length > 0 && !sessionActive && (
            <div className="flex flex-wrap gap-2 text-[11px]">
              {activeSessions.map((item: TerminalSession) => (
                <Button key={item.id} type="button" className="gap-1.5" onClick={() => setSessionId(item.id)}>
                  Resume {item.shell} ({item.status})
                </Button>
              ))}
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="grid gap-1 text-[11px] font-medium">
              Shell
              <select value={shell} onChange={(event) => setShell(event.target.value as TerminalShell)} className="min-h-10 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]">
                <option value="POWERSHELL">PowerShell</option>
                <option value="CMD">Command Prompt (cmd.exe)</option>
              </select>
            </label>
            <label className="grid gap-1 text-[11px] font-medium">
              Execution identity
              <select value={executionMode} onChange={(event) => setExecutionMode(event.target.value as TerminalExecutionMode)} className="min-h-10 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]">
                <option value="CURRENT">Agent process identity</option>
                <option value="ELEVATED">Require an elevated agent token</option>
              </select>
            </label>
          </div>
          <p className="text-[11px] text-[var(--color-muted)]">
            Elevated mode verifies the agent already has an elevated Windows token. It does not launch a UAC prompt or change accounts.
          </p>
          <label className="grid gap-1 text-[11px] font-medium">
            Reason for access
            <textarea
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              minLength={10}
              maxLength={500}
              required
              rows={2}
              placeholder="Describe the diagnostic or repair that requires a shell"
              className="resize-y rounded border border-[var(--color-border)] bg-[var(--color-surface)] p-2 text-[12px] font-normal"
            />
          </label>
          {(terminalError || openMutation.error || sessionsQuery.error || sessionQuery.error) && (
            <p role="alert" className="text-[11px] text-red-700 dark:text-red-300">
              {terminalError ?? openMutation.error?.message ?? sessionsQuery.error?.message ?? sessionQuery.error?.message}
            </p>
          )}
          <Button
            type="submit"
            className="gap-1.5"
            disabled={!isOnline || !gateQuery.data?.enabled || openMutation.isPending || reason.trim().length < 10}
          >
            {openMutation.isPending ? <RefreshCw size={14} className="animate-spin" /> : <Play size={14} />}
            {openMutation.isPending ? "Opening terminal…" : "Open unrestricted terminal"}
          </Button>
          {!gateQuery.data?.enabled && <span className="ml-3 text-[11px] text-[var(--color-muted)]">Physical enablement is required.</span>}
        </form>
      )}
    </div>
  );
}
