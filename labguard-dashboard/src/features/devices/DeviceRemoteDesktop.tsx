import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { Maximize, Monitor, MousePointer2, Square } from "lucide-react";
import { Button, Panel, PanelTitle } from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { devicesApi } from "./api";
import { waitForIceGathering } from "./ScreenshotMonitoringPage";

type ActiveSession = {
  session_id: string;
  expires_at: string;
};

const baseSettings = {
  resolution: "1080p" as const,
  quality: 70,
};

export function DeviceRemoteDesktop({ deviceId }: { deviceId: string }) {
  const { admin } = useAuth();
  const [session, setSession] = useState<ActiveSession | null>(null);
  const [phase, setPhase] = useState<"stopped" | "starting" | "connecting" | "active" | "stopping">("stopped");
  const [error, setError] = useState<string | null>(null);
  const [inputError, setInputError] = useState<string | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const sessionIdRef = useRef<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const inputChannelRef = useRef<RTCDataChannel | null>(null);
  const pressedKeysRef = useRef(new Set<string>());
  const pressedButtonsRef = useRef(new Set<string>());
  const lastMoveAtRef = useRef(0);
  const mountedRef = useRef(false);

  const stopSession = useCallback(async (sessionId: string, reason?: string) => {
    if (sessionIdRef.current !== sessionId) return;
    sessionIdRef.current = null;
    setSession(null);
    setPhase("stopping");
    if (reason) setError(reason);
    try {
      await devicesApi.stopRemoteDesktop(deviceId, sessionId);
    } catch (stopError) {
      const message = stopError instanceof Error
        ? stopError.message
        : "Could not stop the Remote Desktop session.";
      setError((current) => current ?? message);
    } finally {
      setPhase("stopped");
    }
  }, [deviceId]);

  useEffect(() => {
    mountedRef.current = true;
    const stopOnPageHide = () => {
      const sessionId = sessionIdRef.current;
      if (!sessionId) return;
      sessionIdRef.current = null;
      setSession(null);
      setPhase("stopped");
      stopMessageForDevice(deviceId, sessionId);
    };
    window.addEventListener("pagehide", stopOnPageHide);
    return () => {
      window.removeEventListener("pagehide", stopOnPageHide);
      mountedRef.current = false;
      const sessionId = sessionIdRef.current;
      sessionIdRef.current = null;
      if (sessionId) stopMessageForDevice(deviceId, sessionId);
    };
  }, [deviceId]);

  useEffect(() => {
    const updateFullscreen = () => {
      setIsFullscreen(document.fullscreenElement === stageRef.current);
    };
    document.addEventListener("fullscreenchange", updateFullscreen);
    return () => document.removeEventListener("fullscreenchange", updateFullscreen);
  }, []);

  useEffect(() => {
    if (!session) return;
    const sessionId = session.session_id;
    let disposed = false;
    const peer = new RTCPeerConnection({ iceServers: [] });
    const videoTransceiver = peer.addTransceiver("video", { direction: "recvonly" });
    const inputChannel = peer.createDataChannel("labguard-input", { ordered: true });
    inputChannelRef.current = inputChannel;
    setPhase("connecting");
    const h264 = RTCRtpSender.getCapabilities("video")?.codecs.filter(
      (codec) => codec.mimeType.toLowerCase() === "video/h264",
    ) ?? [];
    if (!h264.length) {
      setError("This browser does not support H.264 WebRTC video.");
      void stopSession(sessionId, "Remote Desktop requires H.264 WebRTC video.");
      return () => peer.close();
    }
    videoTransceiver.setCodecPreferences(h264);
    peer.ontrack = (event) => {
      if (videoRef.current) {
        videoRef.current.srcObject = event.streams[0] ?? new MediaStream([event.track]);
      }
    };
    peer.onconnectionstatechange = () => {
      if (peer.connectionState === "failed" && !disposed) {
        void stopSession(sessionId, "The Remote Desktop WebRTC connection failed.");
      }
    };
    inputChannel.onopen = () => {
      if (!disposed) setPhase("active");
    };
    inputChannel.onclose = () => {
      if (!disposed && sessionIdRef.current === sessionId) {
        void stopSession(sessionId, "The Remote Desktop input channel closed.");
      }
    };
    inputChannel.onmessage = (event) => {
      try {
        const message = JSON.parse(String(event.data)) as {
          kind?: string;
          accepted?: boolean;
          code?: string;
        };
        if (message.kind === "ack" && message.accepted === false) {
          setInputError(message.code?.replaceAll("_", " ") ?? "Remote input was not accepted.");
        }
      } catch {
        setInputError("The Remote Desktop input channel returned an invalid response.");
      }
    };
    const connect = async () => {
      const offer = await peer.createOffer();
      await peer.setLocalDescription(offer);
      await waitForIceGathering(peer);
      const local = peer.localDescription;
      if (!local?.sdp) throw new Error("The browser did not create a WebRTC offer.");
      const answer = await devicesApi.negotiateRemoteDesktop(deviceId, sessionId, {
        type: "offer",
        sdp: local.sdp,
      });
      if (!disposed) await peer.setRemoteDescription(answer);
    };
    void connect().catch((connectError: unknown) => {
      if (disposed) return;
      void stopSession(
        sessionId,
        connectError instanceof Error
          ? connectError.message
          : "Could not establish the interactive Remote Desktop connection.",
      );
    });
    return () => {
      disposed = true;
      if (inputChannelRef.current === inputChannel) inputChannelRef.current = null;
      peer.close();
      if (videoRef.current) videoRef.current.srcObject = null;
    };
  }, [deviceId, session, stopSession]);

  const start = async () => {
    if (
      typeof RTCPeerConnection === "undefined"
      || typeof RTCRtpSender === "undefined"
      || typeof RTCRtpSender.getCapabilities !== "function"
    ) {
      setError("This browser does not support WebRTC Remote Desktop.");
      return;
    }
    if (!window.confirm(
      "Start an interactive Remote Desktop session? You will be able to move the mouse, click, scroll, and type on this PC. This action is recorded in the audit log.",
    )) return;
    setError(null);
    setInputError(null);
    setPhase("starting");
    try {
      const result = await devicesApi.startRemoteDesktop(deviceId, {
        authorized: true,
        ...baseSettings,
      });
      if (!mountedRef.current) {
        stopMessageForDevice(deviceId, result.session_id);
      } else if (!sessionIdRef.current) {
        sessionIdRef.current = result.session_id;
        setSession({ session_id: result.session_id, expires_at: result.expires_at });
      } else {
        stopMessageForDevice(deviceId, result.session_id);
      }
    } catch (startError) {
      setPhase("stopped");
      setError(startError instanceof Error
        ? startError.message
        : "Could not start Remote Desktop.");
    }
  };

  const sendInput = (payload: Record<string, unknown>) => {
    const channel = inputChannelRef.current;
    if (channel?.readyState !== "open") return;
    channel.send(JSON.stringify({
      ...payload,
      event_id: crypto.randomUUID(),
    }));
  };

  const pointerPosition = (event: ReactPointerEvent<HTMLDivElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)),
      y: Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height)),
    };
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const now = performance.now();
    if (now - lastMoveAtRef.current < 16) return;
    lastMoveAtRef.current = now;
    sendInput({ kind: "pointer.move", ...pointerPosition(event) });
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    const button = event.button === 0 ? "left" : event.button === 1 ? "middle" : event.button === 2 ? "right" : null;
    if (!button) return;
    event.preventDefault();
    event.currentTarget.focus();
    event.currentTarget.setPointerCapture(event.pointerId);
    pressedButtonsRef.current.add(button);
    sendInput({ kind: "pointer.move", ...pointerPosition(event) });
    sendInput({ kind: "pointer.button", button, pressed: true });
  };

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const button = event.button === 0 ? "left" : event.button === 1 ? "middle" : event.button === 2 ? "right" : null;
    if (!button) return;
    pressedButtonsRef.current.delete(button);
    sendInput({ kind: "pointer.button", button, pressed: false });
  };

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.repeat || !event.code) return;
    event.preventDefault();
    pressedKeysRef.current.add(event.code);
    sendInput({ kind: "keyboard.key", code: event.code, pressed: true });
  };

  const onKeyUp = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!event.code) return;
    event.preventDefault();
    pressedKeysRef.current.delete(event.code);
    sendInput({ kind: "keyboard.key", code: event.code, pressed: false });
  };

  const releasePressedInput = () => {
    for (const code of pressedKeysRef.current) {
      sendInput({ kind: "keyboard.key", code, pressed: false });
    }
    for (const button of pressedButtonsRef.current) {
      sendInput({ kind: "pointer.button", button, pressed: false });
    }
    pressedKeysRef.current.clear();
    pressedButtonsRef.current.clear();
  };

  const toggleFullscreen = async () => {
    const stage = stageRef.current;
    if (!stage) return;
    try {
      if (document.fullscreenElement === stage) await document.exitFullscreen();
      else await stage.requestFullscreen();
    } catch (fullscreenError) {
      setError(fullscreenError instanceof Error
        ? fullscreenError.message
        : "Fullscreen mode is unavailable.");
    }
  };

  const allowed = admin?.role === "LAB_ADMIN" || admin?.role === "SUPER_ADMIN";
  const active = Boolean(session);

  useEffect(() => {
    if (!active) return;
    const stage = stageRef.current;
    if (!stage) return;
    const suppressPageScroll = (event: WheelEvent) => event.preventDefault();
    stage.addEventListener("wheel", suppressPageScroll, { passive: false });
    return () => stage.removeEventListener("wheel", suppressPageScroll);
  }, [active]);

  return <Panel>
    <PanelTitle>Interactive Remote Desktop</PanelTitle>
    <p className="my-3 text-[12px] leading-relaxed text-[var(--color-muted)]">
      Live H.264 video with mouse and keyboard control. Starting a session requires explicit administrator confirmation, is audit logged, and expires after 60 minutes. This is separate from view-only Remote Screen.
    </p>
    {!allowed && <p className="mb-3 text-[12px] text-[var(--color-muted)]">LAB_ADMIN access is required for interactive control.</p>}
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {!active
        ? <Button disabled={!allowed || phase === "starting" || phase === "stopping"} onClick={() => void start()}>
            <MousePointer2 size={14} /> {phase === "starting" ? "Starting…" : "Authorize and start control"}
          </Button>
        : <Button disabled={phase === "stopping"} onClick={() => void stopSession(session!.session_id)}>
            <Square size={13} /> {phase === "stopping" ? "Stopping…" : "Stop Remote Desktop"}
          </Button>}
      {active && <Button onClick={() => void toggleFullscreen()}><Maximize size={14} /> {isFullscreen ? "Exit fullscreen" : "Fullscreen"}</Button>}
      <span className="text-[12px] text-[var(--color-muted)]" role="status">
        {phase === "active" ? "Interactive control active"
          : phase === "connecting" ? "Connecting; controls activate when the data channel is ready"
            : phase === "starting" ? "Requesting session"
              : phase === "stopping" ? "Ending session"
                : "Stopped"}
      </span>
    </div>
    <div
      ref={stageRef}
      className={`aspect-video overflow-hidden overscroll-contain rounded-lg border border-[var(--color-border)] bg-black ${isFullscreen ? "h-screen w-screen aspect-auto rounded-none" : ""}`}
    >
      {active
        ? <div
            className="relative h-full w-full outline-none"
            tabIndex={0}
            role="application"
            aria-label="Interactive remote desktop. Focus this view to send keyboard input."
            onPointerMove={onPointerMove}
            onPointerDown={onPointerDown}
            onPointerUp={onPointerUp}
            onPointerCancel={releasePressedInput}
            onWheel={(event) => {
              event.preventDefault();
              sendInput({
                kind: "pointer.wheel",
                delta_x: Math.max(-1200, Math.min(1200, Math.round(event.deltaX))),
                delta_y: Math.max(-1200, Math.min(1200, Math.round(event.deltaY))),
              });
            }}
            onKeyDown={onKeyDown}
            onKeyUp={onKeyUp}
            onBlur={releasePressedInput}
            onContextMenu={(event) => event.preventDefault()}
          >
            <video
              ref={videoRef}
              className="h-full w-full object-contain"
              autoPlay
              muted
              playsInline
              aria-label="Remote desktop video"
            />
          </div>
        : <div className="grid h-full place-items-center text-white/70">
            <div className="text-center"><Monitor className="mx-auto mb-2" size={28} /><p className="m-0 text-[12px]">No interactive session is active.</p></div>
          </div>}
    </div>
    {session && <p className="mb-0 mt-2 text-[11px] text-[var(--color-muted)]">
      Session expires {new Date(session.expires_at).toLocaleTimeString()}. Click the remote display before typing.
    </p>}
    {inputError && <p className="mb-0 mt-2 text-[12px] text-amber-700" role="status">{inputError}</p>}
    {error && <p className="mb-0 mt-2 text-[12px] text-red-600" role="alert">{error}</p>}
  </Panel>;
}

function stopMessageForDevice(deviceId: string, sessionId: string): void {
  void devicesApi.stopRemoteDesktop(deviceId, sessionId).catch((error: unknown) => {
    console.error("Could not stop the interactive Remote Desktop session.", error);
  });
}
