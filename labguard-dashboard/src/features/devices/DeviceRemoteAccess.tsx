import { useEffect, useState } from "react";
import { Panel } from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { DeviceRdpAccess } from "./DeviceRdpAccess";
import { DeviceRemoteDesktop } from "./DeviceRemoteDesktop";
import { DeviceTerminal } from "./DeviceTerminal";
import { DeviceScreenshotPanel } from "./ScreenshotMonitoringPage";

export type RemoteAccessMode = "screen" | "browser" | "windows" | "terminal";

const modes: { id: Exclude<RemoteAccessMode, "terminal">; label: string }[] = [
  { id: "screen", label: "View only" },
  { id: "browser", label: "Browser RDP" },
  { id: "windows", label: "Windows RDP" },
];

const descriptions: Record<RemoteAccessMode, string> = {
  screen: "Watch this computer's screen without controlling it.",
  browser: "Control the PC in this browser after explicit authorization. The session is audited and expires after 60 minutes.",
  windows: "Prepare a temporary Windows RDP connection. Windows still prompts for the PC account password.",
  terminal: "Open an interactive command session on this computer.",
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
  const availableModes: { id: RemoteAccessMode; label: string }[] = canUseTerminal
    ? [...modes, { id: "terminal", label: "Remote terminal" }]
    : modes;

  useEffect(() => {
    if (!canUseTerminal && mode === "terminal") setMode("browser");
  }, [canUseTerminal, mode]);

  return <div className="grid gap-3">
    <Panel>
      <p className="mb-3 mt-0 text-[12px] text-[var(--color-muted)]">
        Choose how you want to access this computer.
      </p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Remote access mode">
        {availableModes.map((option) => <button
          key={option.id}
          type="button"
          aria-pressed={mode === option.id}
          className={"min-h-9 rounded-md border px-3 text-[12px] font-medium transition-colors " + (mode === option.id
            ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
            : "border-[var(--color-border)] bg-[var(--color-surface)] text-[var(--color-muted)] hover:text-[var(--color-foreground)]")}
          onClick={() => {
            if (
              mode === "terminal" &&
              option.id !== "terminal" &&
              !window.confirm("Active terminal sessions continue running until you close them. Leave the terminal page?")
            ) return;
            setMode(option.id);
          }}
        >{option.label}</button>)}
      </div>
      <p className="mb-0 mt-3 text-[12px] leading-relaxed text-[var(--color-muted)]" role="status">
        {descriptions[mode]}
      </p>
    </Panel>
    {mode === "screen"
      ? <DeviceScreenshotPanel key={"screen-" + deviceId} deviceId={deviceId} />
      : mode === "browser"
        ? <DeviceRemoteDesktop key={"browser-" + deviceId} deviceId={deviceId} />
        : mode === "terminal" && canUseTerminal
          ? <div className="grid gap-3">
              {/* <Panel>
                <p className="m-0 text-[12px] text-[var(--color-muted)]">
                  Target: <strong className="text-[var(--color-foreground)]">{deviceLabel}</strong>. Terminal sessions do not time out automatically; close each session when finished.
                </p>
              </Panel> */}
              <DeviceTerminal key={"terminal-" + deviceId} deviceId={deviceId} isOnline={isOnline} />
            </div>
          : <DeviceRdpAccess key={"windows-" + deviceId} deviceId={deviceId} />}
  </div>;
}
