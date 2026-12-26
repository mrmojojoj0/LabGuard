import { useEffect, useState } from "react";
import { Camera, Eye, Monitor, MousePointer2, Terminal } from "lucide-react";
import { Panel } from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { DeviceRdpAccess } from "./DeviceRdpAccess";
import { DeviceRemoteDesktop } from "./DeviceRemoteDesktop";
import { DeviceTerminal } from "./DeviceTerminal";
import { DeviceScreenshotPanel } from "./ScreenshotMonitoringPage";

export type RemoteAccessMode = "screen" | "captures" | "browser" | "windows" | "terminal";

const modes: { id: Exclude<RemoteAccessMode, "terminal" | "captures">; label: string; subtitle: string }[] = [
  { id: "screen", label: "View only", subtitle: "Watch screen" },
  { id: "browser", label: "Browser control", subtitle: "Use remotely" },
  { id: "windows", label: "Windows RDP", subtitle: "Remote session" },
];

const modeIcons = {
  screen: Eye,
  captures: Camera,
  browser: MousePointer2,
  windows: Monitor,
  terminal: Terminal,
};

const descriptions: Record<RemoteAccessMode, string> = {
  screen: "Watch this computer's screen without controlling it.",
  captures: "Take still screenshots and review recent captures. Captures are kept for 24 hours.",
  browser: "Control the PC in this browser after explicit authorization. The session is audited and expires after 60 minutes.",
  windows: "Prepare a temporary Windows RDP connection. Windows still prompts for the PC account password.",
  terminal: "Open an interactive command session on this computer. Sessions automatically close after 60 minutes.",
};

export function DeviceRemoteAccess({
  deviceId,
  deviceLabel,
  isOnline,
  isSuperAdmin,
  initialMode = "browser",
}: {
  deviceId: string;
  deviceLabel: string;
  isOnline: boolean;
  isSuperAdmin: boolean;
  initialMode?: RemoteAccessMode;
}) {
  const { admin } = useAuth();
  const canUseTerminal = isSuperAdmin && admin?.role === "SUPER_ADMIN";
  const [mode, setMode] = useState(initialMode);
  const availableModes: { id: RemoteAccessMode; label: string; subtitle: string }[] = [
    ...modes,
    { id: "captures", label: "Screen captures", subtitle: "Save still images" },
    ...(canUseTerminal ? [{ id: "terminal" as const, label: "Remote terminal", subtitle: "PowerShell or CMD" }] : []),
  ];

  useEffect(() => {
    if (!canUseTerminal && mode === "terminal") setMode("browser");
  }, [canUseTerminal, mode]);

  return <div className="grid gap-4">
    <Panel>
      <p className="mb-4 mt-0 text-[13px] font-medium text-[var(--color-muted)]">
        Choose how you want to access this computer.
      </p>
      <div className="grid gap-2.5 grid-cols-2 sm:grid-cols-3 xl:grid-cols-5" role="group" aria-label="Remote access mode">
        {availableModes.map((option) => {
          const Icon = modeIcons[option.id];
          const selected = mode === option.id;
          return <button
            key={option.id}
            type="button"
            aria-pressed={selected}
            className={`flex min-h-[80px] items-center gap-3 rounded-2xl border px-4 py-3 text-left shadow-sm motion-safe:transition-all motion-safe:duration-200 motion-safe:hover:-translate-y-0.5 hover:shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2 ${selected
              ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] text-[var(--color-primary)] shadow-md ring-1 ring-[var(--color-primary)]"
              : "border-[var(--color-border)] bg-[var(--color-surface)] text-[var(--color-muted)] hover:border-[var(--color-primary)] hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)]"}`}
            onClick={() => setMode(option.id)}
          >
            <span className={`grid h-11 w-11 shrink-0 place-items-center rounded-xl motion-safe:transition-colors ${selected ? "bg-[var(--color-surface)] text-[var(--color-primary)] shadow-sm" : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`} aria-hidden="true"><Icon size={20} /></span>
            <span className="min-w-0 flex-1">
              <span className="block text-[13px] font-semibold tracking-tight">{option.label}</span>
              <span className="mt-0.5 block text-[11px] leading-snug opacity-80">{option.subtitle}</span>
            </span>
            <span className={`grid h-5 w-5 shrink-0 place-items-center rounded-full border-2 motion-safe:transition-colors ${selected ? "border-[var(--color-primary)] bg-[var(--color-surface)]" : "border-[var(--color-border)]"}`} aria-hidden="true">
              {selected && <span className="h-2.5 w-2.5 rounded-full bg-[var(--color-primary)]" />}
            </span>
          </button>;
        })}
      </div>
      <p className="mb-0 mt-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3.5 py-2.5 text-[12px] leading-relaxed text-[var(--color-muted)]" role="status">
        {descriptions[mode]}
      </p>
    </Panel>
    {mode === "screen"
      ? <DeviceScreenshotPanel key={"screen-" + deviceId} deviceId={deviceId} />
      : mode === "captures"
        ? <DeviceScreenshotPanel key={"captures-" + deviceId} deviceId={deviceId} view="captures" />
      : mode === "browser"
        ? <DeviceRemoteDesktop key={"browser-" + deviceId} deviceId={deviceId} />
        : mode === "terminal" && canUseTerminal
          ? <div className="grid gap-4">
              {/* <Panel>
                <p className="m-0 text-[13px] leading-relaxed text-[var(--color-muted)]">
                  Target: <strong className="font-semibold text-[var(--color-foreground)]">{deviceLabel}</strong>. Each terminal session automatically closes after 60 minutes. You can close it sooner at any time.
                </p>
              </Panel> */}
              <DeviceTerminal key={"terminal-" + deviceId} deviceId={deviceId} isOnline={isOnline} />
            </div>
          : <DeviceRdpAccess key={"windows-" + deviceId} deviceId={deviceId} />}
  </div>;
}
