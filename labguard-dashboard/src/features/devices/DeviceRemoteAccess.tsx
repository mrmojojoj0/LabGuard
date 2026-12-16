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

  return <div className="grid gap-3">
    <Panel>
      <p className="mb-3 mt-0 text-[12px] text-[var(--color-muted)]">
        Choose how you want to access this computer.
      </p>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5" role="group" aria-label="Remote access mode">
        {availableModes.map((option) => {
          const Icon = modeIcons[option.id];
          const selected = mode === option.id;
          return <button
            key={option.id}
            type="button"
            aria-pressed={selected}
            className={`flex min-h-[72px] items-center gap-3 rounded-lg border px-3 text-left transition-colors ${selected
              ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
              : "border-[var(--color-border)] bg-[var(--color-surface)] text-[var(--color-muted)] hover:text-[var(--color-foreground)]"}`}
            onClick={() => setMode(option.id)}
          >
            <Icon size={22} className="shrink-0" aria-hidden="true" />
            <span className="min-w-0 flex-1">
              <span className="block text-[12px] font-semibold">{option.label}</span>
              <span className="mt-0.5 block text-[11px] opacity-80">{option.subtitle}</span>
            </span>
            <span className={`grid h-4 w-4 shrink-0 place-items-center rounded-full border ${selected ? "border-[var(--color-primary)]" : "border-[var(--color-border)]"}`} aria-hidden="true">
              {selected && <span className="h-2 w-2 rounded-full bg-[var(--color-primary)]" />}
            </span>
          </button>;
        })}
      </div>
      <p className="mb-0 mt-3 text-[12px] leading-relaxed text-[var(--color-muted)]" role="status">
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
          ? <div className="grid gap-3">
              <Panel>
                <p className="m-0 text-[12px] text-[var(--color-muted)]">
                  Target: <strong className="text-[var(--color-foreground)]">{deviceLabel}</strong>. Each terminal session automatically closes after 60 minutes. You can close it sooner at any time.
                </p>
              </Panel>
              <DeviceTerminal key={"terminal-" + deviceId} deviceId={deviceId} isOnline={isOnline} />
            </div>
          : <DeviceRdpAccess key={"windows-" + deviceId} deviceId={deviceId} />}
  </div>;
}
