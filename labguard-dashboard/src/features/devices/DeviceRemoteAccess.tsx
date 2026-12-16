import { useState } from "react";
import { Panel } from "../../components/ui";
import { DeviceRdpAccess } from "./DeviceRdpAccess";
import { DeviceRemoteDesktop } from "./DeviceRemoteDesktop";
import { DeviceScreenshotPanel } from "./ScreenshotMonitoringPage";

export type RemoteAccessMode = "screen" | "browser" | "windows";

const modes: { id: RemoteAccessMode; label: string }[] = [
  { id: "screen", label: "View only" },
  { id: "browser", label: "Browser control" },
  { id: "windows", label: "Windows RDP" },
];

const descriptions: Record<RemoteAccessMode, string> = {
  screen: "View the live screen without sending mouse or keyboard input. Recent captures are available below.",
  browser: "Control the PC in this browser after explicit authorization. The session is audited and expires after 60 minutes.",
  windows: "Prepare a temporary Windows RDP connection. Windows still prompts for the PC account password.",
};

export function DeviceRemoteAccess({
  deviceId,
  initialMode = "browser",
}: {
  deviceId: string;
  initialMode?: RemoteAccessMode;
}) {
  const [mode, setMode] = useState(initialMode);

  return <div className="grid gap-3">
    <Panel>
      <p className="mb-3 mt-0 text-[12px] text-[var(--color-muted)]">
        Choose how to access this PC. Only the selected mode is active; leaving a live view or browser-control mode stops that session.
      </p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Remote access mode">
        {modes.map((option) => <button
          key={option.id}
          type="button"
          aria-pressed={mode === option.id}
          className={"min-h-9 rounded-md border px-3 text-[12px] font-medium transition-colors " + (mode === option.id
            ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
            : "border-[var(--color-border)] bg-[var(--color-surface)] text-[var(--color-muted)] hover:text-[var(--color-foreground)]")}
          onClick={() => setMode(option.id)}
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
        : <DeviceRdpAccess key={"windows-" + deviceId} deviceId={deviceId} />}
  </div>;
}