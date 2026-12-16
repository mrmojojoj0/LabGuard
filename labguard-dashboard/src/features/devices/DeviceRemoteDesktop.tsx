import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { Copy, Keyboard, Maximize, Monitor, MoreHorizontal, MousePointer2, Send, Square, X } from "lucide-react";
import { flushSync } from "react-dom";
import { Button, Panel, PanelTitle } from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { devicesApi } from "./api";
import { waitForIceGathering } from "./ScreenshotMonitoringPage";

type ActiveSession = {
  session_id: string;
  expires_at: string;
  video_transport: "webrtc" | "mjpeg";
};

type TouchPointer = {
  x: number;
  y: number;
  startX: number;
  startY: number;
};

const REMOTE_CURSOR_STYLES = new Set([
  "default", "text", "wait", "crosshair", "n-resize", "nesw-resize",
  "ew-resize", "nwse-resize", "move", "not-allowed", "pointer",
  "progress", "help", "ns-resize",
]);
const MAX_CLIPBOARD_BYTES = 32 * 1024;

export function DeviceRemoteDesktop({ deviceId }: { deviceId: string }) {
  const { admin } = useAuth();
  const [session, setSession] = useState<ActiveSession | null>(null);
  const [phase, setPhase] = useState<"stopped" | "starting" | "connecting" | "active" | "stopping">("stopped");
  const [resolution, setResolution] = useState<"720p" | "1080p">("720p");
  const [quality, setQuality] = useState(70);
  const [videoTransport, setVideoTransport] = useState<"webrtc" | "mjpeg">("webrtc");
  const [clipboardEnabled, setClipboardEnabled] = useState(false);
  const [clipboardUpdating, setClipboardUpdating] = useState(false);
  const [clipboardPayload, setClipboardPayload] = useState<string | null>(null);
  const [clipboardStatus, setClipboardStatus] = useState<string | null>(null);
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [keyboardText, setKeyboardText] = useState("");
  const [keyboardStatus, setKeyboardStatus] = useState<string | null>(null);
  const [remoteCursor, setRemoteCursor] = useState("default");
  const [error, setError] = useState<string | null>(null);
  const [inputError, setInputError] = useState<string | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [stopRequestPending, setStopRequestPending] = useState(false);
  const sessionIdRef = useRef<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const keyboardInputRef = useRef<HTMLTextAreaElement | null>(null);
  const inputChannelRef = useRef<RTCDataChannel | null>(null);
  const pressedKeysRef = useRef(new Set<string>());
  const pressedButtonsRef = useRef(new Set<string>());
  const touchPointersRef = useRef(new Map<number, TouchPointer>());
  const touchScrollActiveRef = useRef(false);
  const touchScrollCenterRef = useRef<{ x: number; y: number } | null>(null);
  const clipboardEnabledRef = useRef(false);
  const lastMoveAtRef = useRef(0);
  const mountedRef = useRef(false);

  const stopSession = useCallback(async (sessionId: string, reason?: string) => {
    if (sessionIdRef.current !== sessionId) return;
    sessionIdRef.current = null;
    setSession(null);
    setKeyboardOpen(false);
    setToolsOpen(false);
    setKeyboardStatus(null);
    clipboardEnabledRef.current = false;
    setClipboardEnabled(false);
    setClipboardPayload(null);
    setStopRequestPending(true);
    setPhase("stopped");
    if (reason) setError(reason);
    try {
      await devicesApi.stopRemoteDesktop(deviceId, sessionId);
    } catch (stopError) {
      const message = stopError instanceof Error
        ? stopError.message
        : "Could not stop the Remote Desktop session.";
      setError((current) => current ?? message);
    } finally {
      setStopRequestPending(false);
    }
  }, [deviceId]);

  useEffect(() => {
    mountedRef.current = true;
    const stopOnPageHide = () => {
      const sessionId = sessionIdRef.current;
      if (!sessionId) return;
      sessionIdRef.current = null;
      setSession(null);
      clipboardEnabledRef.current = false;
      setClipboardEnabled(false);
      setClipboardPayload(null);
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
    const usesWebRtcVideo = session.video_transport === "webrtc";
    const videoTransceiver = usesWebRtcVideo
      ? peer.addTransceiver("video", { direction: "recvonly" })
      : null;
    const inputChannel = peer.createDataChannel("labguard-input", { ordered: true });
    inputChannelRef.current = inputChannel;
    setPhase("connecting");
    if (usesWebRtcVideo) {
      const h264 = RTCRtpSender.getCapabilities("video")?.codecs.filter(
        (codec) => codec.mimeType.toLowerCase() === "video/h264",
      ) ?? [];
      if (!h264.length || videoTransceiver === null) {
        setError("This browser does not support H.264 WebRTC video.");
        void stopSession(sessionId, "Remote Desktop requires H.264 WebRTC video.");
        return () => peer.close();
      }
      videoTransceiver.setCodecPreferences(h264);
    }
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
          cursor?: string;
          image_base64?: string;
          hotspot_x?: number;
          hotspot_y?: number;
          text_base64?: string;
        };
        if (message.kind === "cursor" && message.cursor
          && REMOTE_CURSOR_STYLES.has(message.cursor)) {
          const hotspotX = message.hotspot_x;
          const hotspotY = message.hotspot_y;
          const imageIsValid = typeof message.image_base64 === "string"
            && message.image_base64.length <= 32768
            && /^[A-Za-z0-9+/]+={0,2}$/.test(message.image_base64)
            && typeof hotspotX === "number" && Number.isInteger(hotspotX)
            && typeof hotspotY === "number" && Number.isInteger(hotspotY)
            && hotspotX >= 0 && hotspotX < 256
            && hotspotY >= 0 && hotspotY < 256;
          setRemoteCursor(imageIsValid
            ? `url("data:image/png;base64,${message.image_base64}") ${hotspotX} ${hotspotY}, ${message.cursor}`
            : message.cursor);
          return;
        }
        if (message.kind === "clipboard.changed" && clipboardEnabledRef.current
          && typeof message.text_base64 === "string") {
          setClipboardPayload(message.text_base64);
          setClipboardStatus("Remote PC clipboard updated. Use Copy latest remote clipboard to copy it here.");
          return;
        }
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
      || (videoTransport === "webrtc"
        && (typeof RTCRtpSender === "undefined"
          || typeof RTCRtpSender.getCapabilities !== "function"))
    ) {
      setError("This browser does not support WebRTC Remote Desktop.");
      return;
    }
    if (!window.confirm(
      "Start an interactive Remote Desktop session? You will be able to move the mouse, click, scroll, and type on this PC. This action is recorded in the audit log.",
    )) return;
    setError(null);
    setInputError(null);
    setClipboardEnabled(false);
    clipboardEnabledRef.current = false;
    setClipboardPayload(null);
    setClipboardStatus(null);
    setRemoteCursor("default");
    setPhase("starting");
    try {
      const result = await devicesApi.startRemoteDesktop(deviceId, {
        authorized: true,
        resolution,
        quality,
        video_transport: videoTransport,
      });
      if (!mountedRef.current) {
        stopMessageForDevice(deviceId, result.session_id);
      } else if (!sessionIdRef.current) {
        sessionIdRef.current = result.session_id;
        setSession({
          session_id: result.session_id,
          expires_at: result.expires_at,
          video_transport: result.video_transport,
        });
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
    if (channel?.readyState !== "open") return false;
    channel.send(JSON.stringify({
      ...payload,
      event_id: crypto.randomUUID(),
    }));
    return true;
  };

  const openMobileKeyboard = () => {
    flushSync(() => {
      setToolsOpen(true);
      setKeyboardOpen(true);
    });
    keyboardInputRef.current?.focus({ preventScroll: true });
  };

  const toggleMobileKeyboard = () => {
    if (keyboardOpen) {
      setKeyboardOpen(false);
      return;
    }
    openMobileKeyboard();
  };

  const sendKeyboardText = () => {
    try {
      if (!keyboardText.length) throw new Error("Type something before sending it to the remote PC.");
      const textBase64 = encodeClipboardText(keyboardText);
      if (!sendInput({ kind: "keyboard.text", text_base64: textBase64 })) {
        throw new Error("The Remote Desktop input channel is not ready.");
      }
      setKeyboardStatus("Text sent to the remote PC.");
      setKeyboardText("");
    } catch (keyboardError) {
      setKeyboardStatus(keyboardError instanceof Error
        ? keyboardError.message
        : "Could not send text to the remote PC.");
    }
  };

  const updateClipboardSharing = async (enabled: boolean) => {
    const activeSession = session;
    if (!activeSession) return;
    const previousEnabled = clipboardEnabledRef.current;
    clipboardEnabledRef.current = enabled;
    setClipboardEnabled(enabled);
    setClipboardUpdating(true);
    setClipboardStatus(enabled ? "Enabling clipboard sharing…" : "Disabling clipboard sharing…");
    try {
      await devicesApi.setRemoteDesktopClipboardSharing(
        deviceId,
        activeSession.session_id,
        enabled,
      );
      setClipboardStatus(enabled
        ? "Clipboard sharing is enabled for this session."
        : "Clipboard sharing is disabled.");
      if (!enabled) setClipboardPayload(null);
    } catch (clipboardError) {
      clipboardEnabledRef.current = previousEnabled;
      setClipboardEnabled(previousEnabled);
      setClipboardStatus(clipboardError instanceof Error
        ? clipboardError.message
        : "Could not update clipboard sharing.");
    } finally {
      setClipboardUpdating(false);
    }
  };

  const sendDashboardClipboard = async () => {
    try {
      if (!clipboardEnabledRef.current) {
        throw new Error("Enable clipboard sharing for this session first.");
      }
      if (!navigator.clipboard?.readText) {
        throw new Error("This browser does not allow reading the dashboard clipboard.");
      }
      const text = await navigator.clipboard.readText();
      const textBase64 = encodeClipboardText(text);
      if (!sendInput({ kind: "clipboard.write", text_base64: textBase64 })) {
        throw new Error("The Remote Desktop input channel is not ready.");
      }
      setClipboardStatus("Dashboard clipboard sent to the remote PC.");
    } catch (clipboardError) {
      setClipboardStatus(clipboardError instanceof Error
        ? clipboardError.message
        : "Could not send the dashboard clipboard.");
    }
  };

  const copyRemoteClipboard = async () => {
    if (!clipboardEnabledRef.current || !clipboardPayload) return;
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("This browser does not allow writing to the dashboard clipboard.");
      }
      await navigator.clipboard.writeText(decodeClipboardText(clipboardPayload));
      setClipboardStatus("Remote PC clipboard copied to the dashboard.");
    } catch (clipboardError) {
      setClipboardStatus(clipboardError instanceof Error
        ? clipboardError.message
        : "Could not copy the remote clipboard.");
    }
  };

  const pointerPositionAt = (
    event: ReactPointerEvent<HTMLDivElement>,
    clientX: number,
    clientY: number,
  ) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(1, (clientX - bounds.left) / bounds.width)),
      y: Math.max(0, Math.min(1, (clientY - bounds.top) / bounds.height)),
    };
  };

  const pointerPosition = (event: ReactPointerEvent<HTMLDivElement>) => (
    pointerPositionAt(event, event.clientX, event.clientY)
  );

  const touchCenter = () => {
    const points = [...touchPointersRef.current.values()];
    if (points.length < 2) return null;
    return {
      x: points.reduce((total, point) => total + point.x, 0) / points.length,
      y: points.reduce((total, point) => total + point.y, 0) / points.length,
    };
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "touch"
      && touchPointersRef.current.has(event.pointerId)) {
      const touchPointer = touchPointersRef.current.get(event.pointerId);
      if (!touchPointer) return;
      touchPointersRef.current.set(event.pointerId, {
        ...touchPointer,
        x: event.clientX,
        y: event.clientY,
        startX: event.clientX,
        startY: event.clientY,
      });
      if (touchScrollActiveRef.current) {
        const center = touchCenter();
        const now = performance.now();
        if (!center || now - lastMoveAtRef.current < 16) return;
        lastMoveAtRef.current = now;
        const previousCenter = touchScrollCenterRef.current;
        touchScrollCenterRef.current = center;
        if (previousCenter) {
          const deltaX = Math.max(
            -1200,
            Math.min(1200, Math.round((center.x - previousCenter.x) * 2)),
          );
          const deltaY = Math.max(
            -1200,
            Math.min(1200, Math.round((center.y - previousCenter.y) * 2)),
          );
          if (deltaX || deltaY) {
            sendInput({ kind: "pointer.wheel", delta_x: deltaX, delta_y: deltaY });
          }
        }
        return;
      }
      if (Math.hypot(
        event.clientX - touchPointer.startX,
        event.clientY - touchPointer.startY,
      ) >= 5) {
        if (!pressedButtonsRef.current.has("left")) {
          sendInput({
            kind: "pointer.move",
            ...pointerPositionAt(event, touchPointer.startX, touchPointer.startY),
          });
          pressedButtonsRef.current.add("left");
          sendInput({ kind: "pointer.button", button: "left", pressed: true });
        }
        sendInput({ kind: "pointer.move", ...pointerPosition(event) });
      }
      return;
    }
    const now = performance.now();
    if (now - lastMoveAtRef.current < 16) return;
    lastMoveAtRef.current = now;
    sendInput({ kind: "pointer.move", ...pointerPosition(event) });
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.currentTarget.focus();
    if (typeof event.currentTarget.setPointerCapture === "function") {
      event.currentTarget.setPointerCapture(event.pointerId);
    }
    if (event.pointerType === "touch") {
      touchPointersRef.current.set(event.pointerId, {
        x: event.clientX,
        y: event.clientY,
        startX: event.clientX,
        startY: event.clientY,
      });
      if (touchScrollActiveRef.current || touchPointersRef.current.size >= 2) {
        if (!touchScrollActiveRef.current) {
          touchScrollActiveRef.current = true;
          if (pressedButtonsRef.current.delete("left")) {
            sendInput({ kind: "pointer.button", button: "left", pressed: false });
          }
        }
        touchScrollCenterRef.current = touchCenter();
        return;
      }
      return;
    }
    const button = event.button === 0 ? "left" : event.button === 1 ? "middle" : event.button === 2 ? "right" : null;
    if (!button) return;
    pressedButtonsRef.current.add(button);
    sendInput({ kind: "pointer.move", ...pointerPosition(event) });
    sendInput({ kind: "pointer.button", button, pressed: true });
  };

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "touch") {
      const touchPointer = touchPointersRef.current.get(event.pointerId);
      touchPointersRef.current.delete(event.pointerId);
      if (touchScrollActiveRef.current) {
        if (touchPointersRef.current.size === 0) {
          touchScrollActiveRef.current = false;
          touchScrollCenterRef.current = null;
        } else {
          touchScrollCenterRef.current = touchCenter();
        }
        return;
      }
      if (touchPointer) {
        sendInput({ kind: "pointer.move", ...pointerPosition(event) });
        if (pressedButtonsRef.current.delete("left")) {
          sendInput({ kind: "pointer.button", button: "left", pressed: false });
        } else {
          sendInput({ kind: "pointer.button", button: "left", pressed: true });
          sendInput({ kind: "pointer.button", button: "left", pressed: false });
        }
        return;
      }
    }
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
    touchPointersRef.current.clear();
    touchScrollActiveRef.current = false;
    touchScrollCenterRef.current = null;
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
      Live H.264 or original MJPEG video with mouse and keyboard control. Starting a session requires explicit administrator confirmation, is audit logged, and expires after 60 minutes. This is separate from view-only Remote Screen.
    </p>
    {!allowed && <p className="mb-3 text-[12px] text-[var(--color-muted)]">LAB_ADMIN access is required for interactive control.</p>}
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {!active
        ? <Button disabled={!allowed || phase === "starting" || phase === "stopping" || stopRequestPending} onClick={() => void start()}>
            <MousePointer2 size={14} /> {phase === "starting" ? "Starting…" : "Authorize and start control"}
          </Button>
        : <Button disabled={phase === "stopping"} onClick={() => void stopSession(session!.session_id)}>
            <Square size={13} /> {phase === "stopping" ? "Stopping…" : "Stop Remote Desktop"}
          </Button>}
      {active && <Button onClick={() => void toggleFullscreen()}><Maximize size={14} /> {isFullscreen ? "Exit fullscreen" : "Fullscreen"}</Button>}
      <span className="text-[12px] text-[var(--color-muted)]" role="status">
        {phase === "active" ? "Interactive control active"
          : phase === "connecting" ? "Connecting; controls activate when the data channel is ready"
            : phase === "starting" ? "Approve Windows elevation on the PC (waiting up to 5 minutes)"
              : phase === "stopping" ? "Ending session"
                : stopRequestPending ? "Session closed; server cleanup finishing"
                : "Stopped"}
      </span>
    </div>
    {active && <div className="mb-3 flex flex-wrap items-center gap-2 rounded-md border border-[var(--color-border)] p-3">
      <label className="flex items-center gap-2 text-[12px] font-medium">
        <input
          type="checkbox"
          checked={clipboardEnabled}
          disabled={phase !== "active" || clipboardUpdating}
          onChange={(event) => void updateClipboardSharing(event.target.checked)}
        />
        Enable clipboard sharing for this session
      </label>
      <span className="basis-full text-[11px] text-[var(--color-muted)]">
        Text only, up to 32 KiB. Clipboard content is not logged and is shared only while enabled.
      </span>
      {clipboardStatus && <span className="basis-full text-[11px]" role="status">{clipboardStatus}</span>}
    </div>}
    <div className="mb-3 flex flex-wrap items-end gap-5">
      <label className="grid gap-1 text-[12px] font-medium">
        Video transport
        <select
          className="min-h-9 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]"
          value={videoTransport}
          disabled={active || phase === "starting"}
          onChange={(event) => setVideoTransport(event.target.value === "mjpeg" ? "mjpeg" : "webrtc")}
        >
          <option value="webrtc">H.264 WebRTC (lower bandwidth)</option>
          <option value="mjpeg">Original MJPEG (consistent detail; higher bandwidth)</option>
        </select>
      </label>
      <label className="grid gap-1 text-[12px] font-medium">
        Resolution
        <select
          className="min-h-9 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]"
          value={resolution}
          disabled={active || phase === "starting"}
          onChange={(event) => setResolution(event.target.value === "1080p" ? "1080p" : "720p")}
        >
          <option value="720p">720p (1280×720)</option>
          <option value="1080p">1080p (1920×1080)</option>
        </select>
      </label>
      <label className="grid min-w-48 gap-1 text-[12px] font-medium">
        <span className="flex items-center justify-between gap-3">
          Source image quality <output>{quality}</output>
        </span>
        <input
          type="range"
          min={20}
          max={80}
          step={5}
          value={quality}
          aria-label="Remote Desktop source image quality"
          disabled={active || phase === "starting"}
          onChange={(event) => setQuality(Number(event.target.value))}
        />
        <span className="text-[11px] font-normal text-[var(--color-muted)]">
          {videoTransport === "webrtc"
            ? "Higher resolution needs more bitrate; 720p can look sharper on slower links."
            : "Higher quality and resolution increase MJPEG bandwidth."}
        </span>
      </label>
    </div>
    <div
      ref={stageRef}
      className={`aspect-video overflow-hidden overscroll-contain rounded-lg border border-[var(--color-border)] bg-black ${isFullscreen ? "h-screen w-screen aspect-auto rounded-none" : ""}`}
    >
      {active
        ? <div
            className="relative h-full w-full outline-none"
            style={{ cursor: remoteCursor, touchAction: "none" }}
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
            {session?.video_transport === "mjpeg"
              ? <img
                  className="h-full w-full object-contain"
                  src={devicesApi.remoteDesktopVideoUrl(deviceId, session.session_id)}
                  alt="Remote desktop video"
                  draggable={false}
                  onError={() => void stopSession(
                    session.session_id,
                    "The Remote Desktop MJPEG stream stopped.",
                  )}
                />
              : <video
                  ref={videoRef}
                  className="h-full w-full object-contain"
                  autoPlay
                  muted
                  playsInline
                  aria-label="Remote desktop video"
                />}
            <div
              data-remote-actions
              className="absolute bottom-3 right-3 z-20 text-white"
              onPointerDown={(event) => event.stopPropagation()}
              onPointerMove={(event) => event.stopPropagation()}
              onPointerUp={(event) => event.stopPropagation()}
              onPointerCancel={(event) => event.stopPropagation()}
              onWheel={(event) => event.stopPropagation()}
              onKeyDown={(event) => event.stopPropagation()}
              onKeyUp={(event) => event.stopPropagation()}
              onContextMenu={(event) => event.preventDefault()}
            >
              {toolsOpen && (keyboardOpen ? <div id="remote-desktop-tools-panel" className="w-[min(18rem,calc(100vw-2rem))] rounded-xl border border-white/20 bg-slate-950/95 p-3 text-white shadow-xl backdrop-blur">
                <label htmlFor="remote-desktop-mobile-keyboard" className="mb-2 block text-[12px] font-medium">
                  Type on the remote PC
                </label>
                <textarea
                  ref={keyboardInputRef}
                  id="remote-desktop-mobile-keyboard"
                  className="min-h-14 w-full resize-y rounded-lg border border-white/20 bg-white/10 p-2 text-[13px] text-white placeholder:text-white/50 focus:outline-none focus:ring-2 focus:ring-sky-400"
                  rows={2}
                  value={keyboardText}
                  onChange={(event) => setKeyboardText(event.target.value)}
                  placeholder="Tap here to open your device keyboard"
                  aria-label="Type on the remote PC"
                />
                {keyboardStatus && <p className="mb-0 mt-2 text-[11px] text-white/75" role="status">{keyboardStatus}</p>}
                <div className="mt-2 flex justify-end gap-2">
                  <button
                    type="button"
                    className="min-h-9 rounded-lg px-3 text-[11px] font-medium hover:bg-white/10"
                    onClick={() => setKeyboardOpen(false)}
                  >
                    Hide
                  </button>
                  <button
                    type="button"
                    className="flex min-h-9 items-center gap-1.5 rounded-lg bg-sky-500 px-3 text-[11px] font-semibold text-white hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-45"
                    disabled={phase !== "active"}
                    onClick={sendKeyboardText}
                  >
                    <Send size={13} /> Send text
                  </button>
                </div>
              </div> : <div id="remote-desktop-tools-panel" className="flex items-center gap-1 rounded-xl border border-white/20 bg-slate-950/75 p-1 shadow-xl backdrop-blur">
                <button
                  type="button"
                  aria-label="Keyboard"
                  aria-expanded={keyboardOpen}
                  aria-controls="remote-desktop-mobile-keyboard"
                  title="Type text on the remote PC"
                  className="flex min-h-9 items-center gap-1.5 rounded-lg px-2.5 text-[11px] font-medium hover:bg-white/10"
                  onClick={toggleMobileKeyboard}
                >
                  <Keyboard size={14} /> Keyboard
                </button>
                <button
                  type="button"
                  aria-label="Paste dashboard clipboard on remote PC"
                  title="Paste the dashboard clipboard on the remote PC"
                  className="flex min-h-9 items-center gap-1.5 rounded-lg px-2.5 text-[11px] font-medium hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-45"
                  disabled={!clipboardEnabled || clipboardUpdating || phase !== "active"}
                  onClick={() => void sendDashboardClipboard()}
                >
                  <Send size={14} /> Paste to PC
                </button>
                <button
                  type="button"
                  aria-label="Copy latest remote clipboard"
                  title="Copy the latest remote PC clipboard here"
                  className="flex min-h-9 items-center gap-1.5 rounded-lg px-2.5 text-[11px] font-medium hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-45"
                  disabled={!clipboardEnabled || clipboardUpdating || phase !== "active" || !clipboardPayload}
                  onClick={() => void copyRemoteClipboard()}
                >
                  <Copy size={14} /> Copy from PC
                </button>
                <button
                  type="button"
                  aria-label="Close remote tools"
                  title="Close remote tools"
                  className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-base text-white/70 hover:bg-white/10 hover:text-white"
                  onClick={() => setToolsOpen(false)}
                >
                  <X size={14} />
                </button>
              </div>)}
              {!toolsOpen && <button
                type="button"
                aria-label="Remote tools"
                aria-expanded={toolsOpen}
                aria-controls="remote-desktop-tools-panel"
                title="Open remote tools"
                className="grid h-10 w-10 place-items-center rounded-full border border-white/20 bg-slate-950/85 text-white shadow-xl backdrop-blur transition hover:bg-slate-800 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-400"
                onClick={() => setToolsOpen(true)}
              >
                <MoreHorizontal size={19} />
              </button>}
            </div>
          </div>
        : <div className="grid h-full place-items-center text-white/70">
            <div className="text-center"><Monitor className="mx-auto mb-2" size={28} /><p className="m-0 text-[12px]">No interactive session is active.</p></div>
          </div>}
    </div>
    {session && <p className="mb-0 mt-2 text-[11px] text-[var(--color-muted)]">
      Session expires {new Date(session.expires_at).toLocaleTimeString()}. Tap or click to select; drag with one finger or mouse. Use two fingers to scroll.
    </p>}
    {inputError && <p className="mb-0 mt-2 text-[12px] text-amber-700" role="status">{inputError}</p>}
    {error && <p className="mb-0 mt-2 text-[12px] text-red-600" role="alert">{error}</p>}
  </Panel>;
}

function encodeClipboardText(text: string): string {
  const bytes = new TextEncoder().encode(text);
  if (bytes.length > MAX_CLIPBOARD_BYTES) {
    throw new Error("Text exceeds the 32 KiB sharing limit.");
  }
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
  }
  return btoa(binary);
}

function decodeClipboardText(encoded: string): string {
  const binary = atob(encoded);
  const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
  if (bytes.length > MAX_CLIPBOARD_BYTES) {
    throw new Error("Remote clipboard text exceeds the 32 KiB sharing limit.");
  }
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

function stopMessageForDevice(deviceId: string, sessionId: string): void {
  void devicesApi.stopRemoteDesktop(deviceId, sessionId).catch((error: unknown) => {
    console.error("Could not stop the interactive Remote Desktop session.", error);
  });
}
