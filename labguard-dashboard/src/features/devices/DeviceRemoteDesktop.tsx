import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  // type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import {
  ChevronDown,
  Copy,
  GripVertical,
  Keyboard,
  Maximize,
  Monitor,
  MoreHorizontal,
  MousePointer2,
  Send,
  Square,
  Minimize,
} from "lucide-react";
import { ApiError } from "../../lib/api";
import { Button, Panel, PanelTitle } from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { devicesApi, type RemoteDesktopIceServer } from "./api";
import { waitForIceGathering } from "./ScreenshotMonitoringPage";

type ActiveSession = {
  session_id: string;
  expires_at: string;
  video_transport: "webrtc" | "mjpeg";
  ice_servers?: RemoteDesktopIceServer[];
};

type TouchPointer = {
  x: number;
  y: number;
  startX: number;
  startY: number;
};

type TwoFingerTap = {
  startedAt: number;
  x: number;
  y: number;
  moved: boolean;
};

type MobileKeyPress = {
  code: string;
  repeatTimer: ReturnType<typeof setTimeout> | null;
  repeatInterval: ReturnType<typeof setInterval> | null;
};

type KeyboardLockApi = {
  lock?: (keyCodes?: string[]) => Promise<void>;
  unlock?: () => void;
};

const REMOTE_CURSOR_STYLES = new Set([
  "default",
  "text",
  "wait",
  "crosshair",
  "n-resize",
  "nesw-resize",
  "ew-resize",
  "nwse-resize",
  "move",
  "not-allowed",
  "pointer",
  "progress",
  "help",
  "ns-resize",
]);
const MAX_CLIPBOARD_BYTES = 32 * 1024;
const TWO_FINGER_TAP_MOVE_THRESHOLD = 12;
const TWO_FINGER_TAP_MAX_DURATION = 500;
const MOBILE_KEY_ROWS: Array<
  Array<{ label: string; code: string; wide?: number }>
> = [
  [
    { label: "Esc", code: "Escape" },
    { label: "`", code: "Backquote" },
    ..."1234567890".split("").map((n) => ({ label: n, code: `Digit${n}` })),
    { label: "-", code: "Minus" },
    { label: "=", code: "Equal" },
    { label: "⌫", code: "Backspace", wide: 1.5 },
  ],
  [
    { label: "Tab", code: "Tab", wide: 1.4 },
    ..."QWERTYUIOP"
      .split("")
      .map((letter) => ({ label: letter, code: `Key${letter}` })),
    { label: "[", code: "BracketLeft" },
    { label: "]", code: "BracketRight" },
    { label: "\\", code: "Backslash" },
    { label: "Del", code: "Delete" },
  ],
  [
    { label: "Caps", code: "CapsLock", wide: 1.6 },
    ..."ASDFGHJKL"
      .split("")
      .map((letter) => ({ label: letter, code: `Key${letter}` })),
    { label: ";", code: "Semicolon" },
    { label: "'", code: "Quote" },
    { label: "Enter", code: "Enter", wide: 2 },
  ],
  [
    { label: "Shift", code: "ShiftLeft", wide: 1.8 },
    ..."ZXCVBNM"
      .split("")
      .map((letter) => ({ label: letter, code: `Key${letter}` })),
    { label: ",", code: "Comma" },
    { label: ".", code: "Period" },
    { label: "/", code: "Slash" },
    { label: "↑", code: "ArrowUp" },
    { label: "Shift", code: "ShiftRight", wide: 1.8 },
  ],
  [
    { label: "Ctrl", code: "ControlLeft", wide: 1.2 },
    { label: "Win", code: "MetaLeft", wide: 1.2 },
    { label: "Alt", code: "AltLeft", wide: 1.2 },
    { label: "Space", code: "Space", wide: 5 },
    { label: "Alt", code: "AltRight", wide: 1.2 },
    { label: "←", code: "ArrowLeft" },
    { label: "↓", code: "ArrowDown" },
    { label: "→", code: "ArrowRight" },
  ],
];
const MOBILE_MODIFIER_CODES = new Set([
  "ShiftLeft",
  "ShiftRight",
  "ControlLeft",
  "ControlRight",
  "AltLeft",
  "AltRight",
  "MetaLeft",
  "MetaRight",
]);

function getKeyboardLockApi(): KeyboardLockApi | undefined {
  return (navigator as Navigator & { keyboard?: KeyboardLockApi }).keyboard;
}

function createInputEventId(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();

  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function remoteInputErrorMessage(code?: string): string {
  switch (code) {
    case "remote_desktop_input_pipe_closed":
    case "remote_desktop_input_write_failed":
      return "Windows stopped accepting remote input. Try again; restart remote access if this continues.";
    case "remote_desktop_input_unavailable":
    case "device_input_unavailable":
      return "The Windows input channel is unavailable. Wait for the connection to recover.";
    case "desktop_access_denied":
      return "Windows restricted input on this desktop. Complete the Windows prompt on the PC, then try again.";
    case "clipboard_sharing_disabled":
      return "Clipboard sharing is turned off for this session.";
    case "input_rate_limited":
    case "clipboard_rate_limited":
      return "Input arrived too quickly. Wait a moment and try again.";
    default:
      return "Remote input could not be sent. Check the connection status and try again.";
  }
}

export function DeviceRemoteDesktop({ deviceId }: { deviceId: string }) {
  const { admin } = useAuth();
  const [session, setSession] = useState<ActiveSession | null>(null);
  const [phase, setPhase] = useState<
    "stopped" | "starting" | "connecting" | "active" | "stopping"
  >("stopped");
  const [resolution, setResolution] = useState<"720p" | "1080p">("720p");
  const [quality, setQuality] = useState(70);
  const [videoTransport, setVideoTransport] = useState<"webrtc" | "mjpeg">(
    "webrtc",
  );
  const [mjpegReconnectAttempt, setMjpegReconnectAttempt] = useState(0);
  const [clipboardEnabled, setClipboardEnabled] = useState(false);
  const [clipboardUpdating, setClipboardUpdating] = useState(false);
  const [clipboardPayload, setClipboardPayload] = useState<string | null>(null);
  const [clipboardStatus, setClipboardStatus] = useState<string | null>(null);
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const [keyboardCompact, setKeyboardCompact] = useState(
    () =>
      typeof window !== "undefined" &&
      window.localStorage.getItem("labguard-remote-keyboard-compact") === "1",
  );
  const [toolbarPosition, setToolbarPosition] = useState<{
    left: number;
    top: number;
  } | null>(null);
  const [toolbarOpen, setToolbarOpen] = useState(false);
  const [keyboardPosition, setKeyboardPosition] = useState<{
    left: number;
    top: number;
    width: number;
  } | null>(null);
  const [keyboardStatus, setKeyboardStatus] = useState<string | null>(null);
  const [mobileModifiers, setMobileModifiers] = useState<string[]>([]);
  const [heldMobileKeys, setHeldMobileKeys] = useState<string[]>([]);
  const [remoteCursor, setRemoteCursor] = useState("default");
  const [inputDesktopState, setInputDesktopState] = useState<{
    name: string;
    error: string | null;
  } | null>(null);
  const [videoPaused, setVideoPaused] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [inputError, setInputError] = useState<string | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [stopRequestPending, setStopRequestPending] = useState(false);
  const sessionIdRef = useRef<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const mjpegReconnectTimerRef = useRef<number | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const toolbarRef = useRef<HTMLDivElement | null>(null);
  const toolbarDragRef = useRef<{
    pointerId: number;
    offsetX: number;
    offsetY: number;
    startX: number;
    startY: number;
    moved: boolean;
  } | null>(null);
  const suppressToolbarClickRef = useRef(false);
  const keyboardRef = useRef<HTMLDivElement | null>(null);
  const keyboardDragRef = useRef<{
    pointerId: number;
    offsetX: number;
    offsetY: number;
  } | null>(null);
  const inputChannelRef = useRef<RTCDataChannel | null>(null);
  const pendingServerInputRef = useRef<Record<string, unknown>[]>([]);
  const serverInputTimerRef = useRef<number | null>(null);
  const serverInputChainRef = useRef<Promise<void>>(Promise.resolve());
  const pressedKeysRef = useRef(new Set<string>());
  const mobileModifiersRef = useRef(new Set<string>());
  const mobileKeyPressesRef = useRef(new Map<number, MobileKeyPress>());
  const suppressMobileClickRef = useRef(false);
  const pressedButtonsRef = useRef(new Set<string>());
  const touchPointersRef = useRef(new Map<number, TouchPointer>());
  const touchScrollActiveRef = useRef(false);
  const touchScrollCenterRef = useRef<{ x: number; y: number } | null>(null);
  const twoFingerTapRef = useRef<TwoFingerTap | null>(null);
  const clipboardEnabledRef = useRef(false);
  const lastMoveAtRef = useRef(0);
  const mountedRef = useRef(false);

  const flushServerInput = useCallback(
    async (sessionId: string) => {
      if (serverInputTimerRef.current !== null) {
        window.clearTimeout(serverInputTimerRef.current);
        serverInputTimerRef.current = null;
      }
      while (pendingServerInputRef.current.length > 0) {
        const events = pendingServerInputRef.current.splice(0, 32);
        serverInputChainRef.current = serverInputChainRef.current
          .then(async () => {
            const result = await devicesApi.sendRemoteDesktopInput(
              deviceId,
              sessionId,
              events,
            );
            if (result.accepted !== events.length) {
              throw new Error(
                `The endpoint accepted ${result.accepted} of ${events.length} input events.`,
              );
            }
            setInputError(null);
          })
          .catch((sendError: unknown) => {
            setInputError(
              sendError instanceof Error
                ? sendError.message
                : "Some input could not be sent. Please try again.",
            );
          });
        await serverInputChainRef.current;
      }
      if (serverInputTimerRef.current !== null) {
        window.clearTimeout(serverInputTimerRef.current);
        serverInputTimerRef.current = null;
      }
      return serverInputChainRef.current;
    },
    [deviceId],
  );

  const stopSession = useCallback(
    async (sessionId: string, reason?: string) => {
      if (sessionIdRef.current !== sessionId) return;
      setToolbarOpen(false);
      await flushServerInput(sessionId);
      sessionIdRef.current = null;
      setSession(null);
      setKeyboardOpen(false);
      setKeyboardStatus(null);
      clipboardEnabledRef.current = false;
      setClipboardEnabled(false);
      setClipboardUpdating(false);
      setClipboardPayload(null);
      setInputDesktopState(null);
      setVideoPaused(false);
      setStopRequestPending(true);
      setPhase("stopped");
      if (reason) setError(reason);
      try {
        await devicesApi.stopRemoteDesktop(deviceId, sessionId);
      } catch (stopError) {
        const message =
          stopError instanceof Error
            ? stopError.message
            : "Could not stop the Remote Desktop session.";
        setError((current) => current ?? message);
      } finally {
        setStopRequestPending(false);
      }
    },
    [deviceId, flushServerInput],
  );

  useEffect(() => {
    mountedRef.current = true;
    const stopOnPageHide = () => {
      const sessionId = sessionIdRef.current;
      if (!sessionId) return;
      sessionIdRef.current = null;
      setSession(null);
      clipboardEnabledRef.current = false;
      setClipboardEnabled(false);
      setClipboardUpdating(false);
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
      if (document.fullscreenElement !== stageRef.current) {
        getKeyboardLockApi()?.unlock?.();
      }
    };
    document.addEventListener("fullscreenchange", updateFullscreen);
    return () =>
      document.removeEventListener("fullscreenchange", updateFullscreen);
  }, []);

  const enableClipboardSharing = useCallback(async () => {
    const activeSession = session;
    if (!activeSession || clipboardEnabledRef.current) return;
    clipboardEnabledRef.current = true;
    setClipboardEnabled(true);
    setClipboardUpdating(true);
    setClipboardStatus("Enabling clipboard sharing…");
    try {
      await devicesApi.setRemoteDesktopClipboardSharing(
        deviceId,
        activeSession.session_id,
        true,
      );
      setClipboardStatus("Clipboard sharing is enabled for this session.");
    } catch (clipboardError) {
      clipboardEnabledRef.current = false;
      setClipboardEnabled(false);
      setClipboardStatus(
        clipboardError instanceof Error
          ? clipboardError.message
          : "Could not enable clipboard sharing.",
      );
    } finally {
      setClipboardUpdating(false);
    }
  }, [deviceId, session]);

  useEffect(() => {
    if (!session) return;
    const sessionId = session.session_id;
    const usesWebRtcVideo = session.video_transport === "webrtc";
    let disposed = false;
    setPhase("connecting");
    if (!usesWebRtcVideo) {
      return () => {
        disposed = true;
      };
    }
    const h264 =
      RTCRtpSender.getCapabilities("video")?.codecs.filter(
        (codec) => codec.mimeType.toLowerCase() === "video/h264",
      ) ?? [];
    if (!h264.length) {
      setError("This browser does not support H.264 WebRTC video.");
      void stopSession(
        sessionId,
        "Remote Desktop requires H.264 WebRTC video.",
      );
      return;
    }
    let peer: RTCPeerConnection | null = null;
    let inputChannel: RTCDataChannel | null = null;
    let reconnectTimer: number | null = null;
    let disconnectTimer: number | null = null;
    let reconnectAttempts = 0;
    let connectInProgress = false;

    const clearDisconnectTimer = () => {
      if (disconnectTimer !== null) {
        window.clearTimeout(disconnectTimer);
        disconnectTimer = null;
      }
    };
    const disposePeer = () => {
      const previousPeer = peer;
      peer = null;
      if (inputChannel && inputChannelRef.current === inputChannel) {
        inputChannelRef.current = null;
      }
      inputChannel = null;
      if (videoRef.current) videoRef.current.srcObject = null;
      previousPeer?.close();
    };

    let connect: () => Promise<void>;
    const scheduleReconnect = (reason: string) => {
      if (disposed || reconnectTimer !== null) return;
      clearDisconnectTimer();
      disposePeer();
      setPhase("connecting");
      setError(`${reason} Reconnecting…`);
      const delay = Math.min(1000 * 2 ** Math.min(reconnectAttempts, 4), 15000);
      reconnectAttempts += 1;
      const retry = () => {
        if (disposed) return;
        if (connectInProgress) {
          reconnectTimer = window.setTimeout(retry, 500);
          return;
        }
        reconnectTimer = null;
        void connect();
      };
      reconnectTimer = window.setTimeout(retry, delay);
    };

    connect = async () => {
      if (disposed || connectInProgress) return;
      connectInProgress = true;
      setPhase("connecting");
      const nextPeer = new RTCPeerConnection({
        iceServers: session.ice_servers ?? [],
      });
      peer = nextPeer;
      const videoTransceiver = nextPeer.addTransceiver("video", {
        direction: "recvonly",
      });
      const nextInputChannel = nextPeer.createDataChannel("labguard-input", {
        ordered: true,
      });
      inputChannel = nextInputChannel;
      inputChannelRef.current = nextInputChannel;
      videoTransceiver.setCodecPreferences(h264);
      nextPeer.ontrack = (event) => {
        const track = event.track;
        track.onmute = () => {
          if (!disposed && peer === nextPeer) setVideoPaused(true);
        };
        track.onunmute = () => {
          if (!disposed && peer === nextPeer) setVideoPaused(false);
        };
        track.onended = () => {
          if (!disposed && peer === nextPeer) {
            scheduleReconnect("The Remote Desktop video stream stopped.");
          }
        };
        setVideoPaused(track.muted);
        if (peer === nextPeer && videoRef.current) {
          videoRef.current.srcObject =
            event.streams[0] ?? new MediaStream([event.track]);
        }
      };
      nextPeer.onconnectionstatechange = () => {
        if (disposed || peer !== nextPeer) return;
        if (nextPeer.connectionState === "connected") {
          clearDisconnectTimer();
        } else if (nextPeer.connectionState === "disconnected") {
          if (disconnectTimer === null) {
            disconnectTimer = window.setTimeout(() => {
              disconnectTimer = null;
              if (
                peer === nextPeer &&
                nextPeer.connectionState === "disconnected"
              ) {
                scheduleReconnect(
                  "The Remote Desktop connection was interrupted.",
                );
              }
            }, 5000);
          }
        } else if (nextPeer.connectionState === "failed") {
          scheduleReconnect("The Remote Desktop connection failed.");
        }
      };
      nextInputChannel.onopen = () => {
        if (disposed || peer !== nextPeer) return;
        clearDisconnectTimer();
        reconnectAttempts = 0;
        setError(null);
        setInputError(null);
        setPhase("active");
        void enableClipboardSharing();
      };
      nextInputChannel.onclose = () => {
        if (!disposed && peer === nextPeer) {
          scheduleReconnect("The Remote Desktop input channel disconnected.");
        }
      };
      nextInputChannel.onmessage = (event) => {
        if (disposed || peer !== nextPeer) return;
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
            name?: string;
            error?: string | null;
          };
          if (
            message.kind === "cursor" &&
            message.cursor &&
            REMOTE_CURSOR_STYLES.has(message.cursor)
          ) {
            const hotspotX = message.hotspot_x;
            const hotspotY = message.hotspot_y;
            const imageIsValid =
              typeof message.image_base64 === "string" &&
              message.image_base64.length <= 32768 &&
              /^[A-Za-z0-9+/]+={0,2}$/.test(message.image_base64) &&
              typeof hotspotX === "number" &&
              Number.isInteger(hotspotX) &&
              typeof hotspotY === "number" &&
              Number.isInteger(hotspotY) &&
              hotspotX >= 0 &&
              hotspotX < 256 &&
              hotspotY >= 0 &&
              hotspotY < 256;
            setRemoteCursor(
              imageIsValid
                ? `url("data:image/png;base64,${message.image_base64}") ${hotspotX} ${hotspotY}, ${message.cursor}`
                : message.cursor,
            );
            return;
          }
          if (
            message.kind === "clipboard.changed" &&
            clipboardEnabledRef.current &&
            typeof message.text_base64 === "string"
          ) {
            setClipboardPayload(message.text_base64);
            setClipboardStatus(
              "Remote PC clipboard updated. Use Copy latest remote clipboard to copy it here.",
            );
            return;
          }
          if (
            message.kind === "desktop.state" &&
            typeof message.name === "string" &&
            message.name.length <= 64 &&
            (message.error === undefined ||
              message.error === null ||
              typeof message.error === "string")
          ) {
            setInputDesktopState({
              name: message.name,
              error: typeof message.error === "string" ? message.error : null,
            });
            return;
          }
          if (message.kind === "ack") {
            if (message.accepted === false) {
              setInputError(remoteInputErrorMessage(message.code));
            } else if (message.accepted === true) {
              setInputError(null);
            }
            return;
          }
        } catch {
          setInputError(
            "The Remote Desktop connection received an invalid update. Reconnecting…",
          );
        }
      };

      try {
        const offer = await nextPeer.createOffer();
        await nextPeer.setLocalDescription(offer);
        await waitForIceGathering(nextPeer);
        const local = nextPeer.localDescription;
        if (!local?.sdp)
          throw new Error("The browser did not create a WebRTC offer.");
        const answer = await devicesApi.negotiateRemoteDesktop(
          deviceId,
          sessionId,
          { type: "offer", sdp: local.sdp },
        );
        if (disposed || peer !== nextPeer) return;
        await nextPeer.setRemoteDescription(answer);
      } catch (connectError: unknown) {
        if (!disposed && peer === nextPeer) {
          if (
            connectError instanceof ApiError &&
            (connectError.status === 404 || connectError.status === 410)
          ) {
            void stopSession(sessionId, connectError.message);
            return;
          }
          scheduleReconnect(
            connectError instanceof Error
              ? connectError.message
              : "Could not establish the interactive Remote Desktop connection.",
          );
        }
      } finally {
        connectInProgress = false;
      }
    };
    void connect();
    return () => {
      disposed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      clearDisconnectTimer();
      disposePeer();
    };
  }, [deviceId, enableClipboardSharing, session, stopSession]);

  useEffect(() => {
    if (!session || session.video_transport !== "mjpeg") return;
    const sessionId = session.session_id;
    let disposed = false;
    const refreshState = async () => {
      try {
        const state = await devicesApi.remoteDesktopState(deviceId, sessionId);
        if (disposed) return;
        const cursor = state.cursor;
        if (cursor.cursor && REMOTE_CURSOR_STYLES.has(cursor.cursor)) {
          const hotspotX = cursor.hotspot_x;
          const hotspotY = cursor.hotspot_y;
          const imageIsValid =
            typeof cursor.image_base64 === "string" &&
            cursor.image_base64.length <= 32768 &&
            /^[A-Za-z0-9+/]+={0,2}$/.test(cursor.image_base64) &&
            typeof hotspotX === "number" &&
            Number.isInteger(hotspotX) &&
            typeof hotspotY === "number" &&
            Number.isInteger(hotspotY) &&
            hotspotX >= 0 &&
            hotspotX < 256 &&
            hotspotY >= 0 &&
            hotspotY < 256;
          setRemoteCursor(
            imageIsValid
              ? `url("data:image/png;base64,${cursor.image_base64}") ${hotspotX} ${hotspotY}, ${cursor.cursor}`
              : cursor.cursor,
          );
        }
        if (
          clipboardEnabledRef.current &&
          typeof state.clipboard_text_base64 === "string"
        ) {
          setClipboardPayload(state.clipboard_text_base64);
          setClipboardStatus(
            "Remote PC clipboard updated. Use Copy latest remote clipboard to copy it here.",
          );
        }
        setInputDesktopState({
          name: state.input_desktop_name,
          error: state.input_desktop_error,
        });
        if (state.input_results.some((result) => result.accepted === false)) {
          const rejected = state.input_results.find(
            (result) => result.accepted === false,
          );
          setInputError(remoteInputErrorMessage(rejected?.code));
        }
      } catch (stateError) {
        if (
          !disposed &&
          stateError instanceof ApiError &&
          (stateError.status === 404 || stateError.status === 410)
        ) {
          void stopSession(sessionId, stateError.message);
        }
      }
    };
    void refreshState();
    const timer = window.setInterval(() => void refreshState(), 500);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      if (mjpegReconnectTimerRef.current !== null) {
        window.clearTimeout(mjpegReconnectTimerRef.current);
        mjpegReconnectTimerRef.current = null;
      }
    };
  }, [deviceId, session, stopSession]);

  const start = async () => {
    if (
      videoTransport === "webrtc" &&
      (typeof RTCPeerConnection === "undefined" ||
        typeof RTCRtpSender === "undefined" ||
        typeof RTCRtpSender.getCapabilities !== "function")
    ) {
      setError("This browser does not support WebRTC Remote Desktop video.");
      return;
    }
    if (
      !window.confirm(
        "Start remote access to this computer? Your session will be logged, and clipboard sharing will turn on automatically.",
      )
    )
      return;
    setError(null);
    setInputError(null);
    setClipboardEnabled(false);
    clipboardEnabledRef.current = false;
    setClipboardUpdating(false);
    setClipboardPayload(null);
    setClipboardStatus(null);
    setRemoteCursor("default");
    setInputDesktopState(null);
    setVideoPaused(false);
    setMjpegReconnectAttempt(0);
    setToolbarOpen(false);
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
          ice_servers: result.ice_servers ?? [],
        });
      } else {
        stopMessageForDevice(deviceId, result.session_id);
      }
    } catch (startError) {
      setPhase("stopped");
      setError(
        startError instanceof Error
          ? startError.message
          : "Could not start Remote Desktop.",
      );
    }
  };

  const sendInput = (payload: Record<string, unknown>) => {
    if (session?.video_transport === "mjpeg") {
      pendingServerInputRef.current.push({
        ...payload,
        event_id: createInputEventId(),
      });
      if (pendingServerInputRef.current.length >= 32) {
        void flushServerInput(session.session_id);
      } else if (serverInputTimerRef.current === null) {
        serverInputTimerRef.current = window.setTimeout(() => {
          serverInputTimerRef.current = null;
          void flushServerInput(session.session_id);
        }, 24);
      }
      return true;
    }
    const channel = inputChannelRef.current;
    if (channel?.readyState !== "open") {
      setInputError(
        (current) => current ?? "Remote input is disconnected. Reconnecting…",
      );
      return false;
    }
    try {
      channel.send(
        JSON.stringify({
          ...payload,
          event_id: createInputEventId(),
        }),
      );
    } catch {
      setInputError(
        "Remote input could not be sent. Wait for the connection to recover.",
      );
      return false;
    }
    return true;
  };

  const toggleKeyboardCompact = () => {
    setKeyboardCompact((compact) => {
      window.localStorage.setItem(
        "labguard-remote-keyboard-compact",
        compact ? "0" : "1",
      );
      return !compact;
    });
  };

  const toggleKeyboard = () => {
    if (keyboardOpen) {
      for (const code of mobileModifiersRef.current)
        sendInput({ kind: "keyboard.key", code, pressed: false });
      mobileModifiersRef.current.clear();
      setMobileModifiers([]);
      setKeyboardOpen(false);
      stageRef.current
        ?.querySelector<HTMLElement>('[role="application"]')
        ?.focus({ preventScroll: true });
      return;
    }
    setKeyboardOpen(true);
  };

  const pressMobileKey = (code: string) => {
    if (phase !== "active") return;
    if (MOBILE_MODIFIER_CODES.has(code)) {
      const pressed = mobileModifiersRef.current;
      if (pressed.has(code)) {
        pressed.delete(code);
        sendInput({ kind: "keyboard.key", code, pressed: false });
      } else {
        if (!sendInput({ kind: "keyboard.key", code, pressed: true })) {
          setKeyboardStatus("The Remote Desktop input channel is not ready.");
          return;
        }
        pressed.add(code);
      }
      setMobileModifiers(Array.from(pressed));
      return;
    }
    if (!sendInput({ kind: "keyboard.key", code, pressed: true })) {
      setKeyboardStatus("The Remote Desktop input channel is not ready.");
      return;
    }
    sendInput({ kind: "keyboard.key", code, pressed: false });
    for (const modifier of mobileModifiersRef.current)
      sendInput({ kind: "keyboard.key", code: modifier, pressed: false });
    mobileModifiersRef.current.clear();
    setMobileModifiers([]);
    setKeyboardStatus(null);
  };

  const startMobileKeyPress = (
    event: ReactPointerEvent<HTMLButtonElement>,
    code: string,
  ) => {
    if (
      MOBILE_MODIFIER_CODES.has(code) ||
      event.button !== 0 ||
      phase !== "active"
    )
      return;
    event.preventDefault();
    event.stopPropagation();
    suppressMobileClickRef.current = true;
    event.currentTarget.setPointerCapture(event.pointerId);
    if (!sendInput({ kind: "keyboard.key", code, pressed: true })) return;
    pressedKeysRef.current.add(code);
    mobileKeyPressesRef.current.set(event.pointerId, {
      code,
      repeatTimer: null,
      repeatInterval: null,
    });
    setHeldMobileKeys(
      Array.from(mobileKeyPressesRef.current.values(), (press) => press.code),
    );
    const press = mobileKeyPressesRef.current.get(event.pointerId);
    if (!press) return;
    press.repeatTimer = setTimeout(() => {
      if (!mobileKeyPressesRef.current.has(event.pointerId)) return;
      sendInput({ kind: "keyboard.key", code, pressed: true });
      press.repeatInterval = setInterval(() => {
        sendInput({ kind: "keyboard.key", code, pressed: true });
      }, 55);
    }, 400);
  };

  const endMobileKeyPress = (event: ReactPointerEvent<HTMLButtonElement>) => {
    const press = mobileKeyPressesRef.current.get(event.pointerId);
    if (!press) return;
    event.preventDefault();
    event.stopPropagation();
    if (press.repeatTimer) clearTimeout(press.repeatTimer);
    if (press.repeatInterval) clearInterval(press.repeatInterval);
    mobileKeyPressesRef.current.delete(event.pointerId);
    pressedKeysRef.current.delete(press.code);
    sendInput({ kind: "keyboard.key", code: press.code, pressed: false });
    setHeldMobileKeys(
      Array.from(
        mobileKeyPressesRef.current.values(),
        (activePress) => activePress.code,
      ),
    );
  };

  const sendDashboardClipboard = async () => {
    try {
      if (!clipboardEnabledRef.current) {
        throw new Error("Clipboard sharing is not ready yet.");
      }
      if (!navigator.clipboard?.readText) {
        throw new Error(
          "This browser does not allow reading the dashboard clipboard.",
        );
      }
      const text = await navigator.clipboard.readText();
      const textBase64 = encodeClipboardText(text);
      if (!sendInput({ kind: "clipboard.write", text_base64: textBase64 })) {
        throw new Error("The Remote Desktop input channel is not ready.");
      }
      setClipboardStatus("Dashboard clipboard sent to the remote PC.");
    } catch (clipboardError) {
      setClipboardStatus(
        clipboardError instanceof Error
          ? clipboardError.message
          : "Could not send the dashboard clipboard.",
      );
    }
  };

  const copyRemoteClipboard = async () => {
    if (!clipboardEnabledRef.current || !clipboardPayload) return;
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error(
          "This browser does not allow writing to the dashboard clipboard.",
        );
      }
      await navigator.clipboard.writeText(
        decodeClipboardText(clipboardPayload),
      );
      setClipboardStatus("Remote PC clipboard copied to the dashboard.");
    } catch (clipboardError) {
      setClipboardStatus(
        clipboardError instanceof Error
          ? clipboardError.message
          : "Could not copy the remote clipboard.",
      );
    }
  };

  const pointerPositionAt = (
    event: ReactPointerEvent<HTMLDivElement>,
    clientX: number,
    clientY: number,
  ) => {
    const stageBounds = event.currentTarget.getBoundingClientRect();
    const media = videoRef.current;
    const image = imageRef.current;
    const mediaWidth = media?.videoWidth || image?.naturalWidth || 0;
    const mediaHeight = media?.videoHeight || image?.naturalHeight || 0;
    let bounds = stageBounds;
    if (
      mediaWidth > 0 &&
      mediaHeight > 0 &&
      stageBounds.width > 0 &&
      stageBounds.height > 0
    ) {
      const scale = Math.min(
        stageBounds.width / mediaWidth,
        stageBounds.height / mediaHeight,
      );
      const width = mediaWidth * scale;
      const height = mediaHeight * scale;
      bounds = {
        left: stageBounds.left + (stageBounds.width - width) / 2,
        top: stageBounds.top + (stageBounds.height - height) / 2,
        width,
        height,
      } as DOMRect;
    }
    return {
      x: Math.max(0, Math.min(1, (clientX - bounds.left) / bounds.width)),
      y: Math.max(0, Math.min(1, (clientY - bounds.top) / bounds.height)),
    };
  };

  const pointerPosition = (event: ReactPointerEvent<HTMLDivElement>) =>
    pointerPositionAt(event, event.clientX, event.clientY);

  const touchCenter = () => {
    const points = [...touchPointersRef.current.values()];
    if (points.length < 2) return null;
    return {
      x: points.reduce((total, point) => total + point.x, 0) / points.length,
      y: points.reduce((total, point) => total + point.y, 0) / points.length,
    };
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (
      event.pointerType === "touch" &&
      touchPointersRef.current.has(event.pointerId)
    ) {
      const touchPointer = touchPointersRef.current.get(event.pointerId);
      if (!touchPointer) return;
      touchPointersRef.current.set(event.pointerId, {
        ...touchPointer,
        x: event.clientX,
        y: event.clientY,
      });
      if (
        twoFingerTapRef.current &&
        Math.hypot(
          event.clientX - touchPointer.startX,
          event.clientY - touchPointer.startY,
        ) >= TWO_FINGER_TAP_MOVE_THRESHOLD
      ) {
        twoFingerTapRef.current.moved = true;
      }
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
            sendInput({
              kind: "pointer.wheel",
              delta_x: deltaX,
              delta_y: deltaY,
            });
          }
        }
        return;
      }
      if (
        Math.hypot(
          event.clientX - touchPointer.startX,
          event.clientY - touchPointer.startY,
        ) >= 5
      ) {
        if (!pressedButtonsRef.current.has("left")) {
          sendInput({
            kind: "pointer.move",
            ...pointerPositionAt(
              event,
              touchPointer.startX,
              touchPointer.startY,
            ),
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
          const wasDragging = pressedButtonsRef.current.delete("left");
          if (wasDragging) {
            sendInput({
              kind: "pointer.button",
              button: "left",
              pressed: false,
            });
          }
          const points = [...touchPointersRef.current.values()];
          if (
            !wasDragging &&
            points.length === 2 &&
            points.every(
              (point) =>
                Math.hypot(point.x - point.startX, point.y - point.startY) < 5,
            )
          ) {
            const center = touchCenter();
            if (center) {
              twoFingerTapRef.current = {
                startedAt: Date.now(),
                x: center.x,
                y: center.y,
                moved: false,
              };
            }
          }
        } else if (touchPointersRef.current.size > 2) {
          twoFingerTapRef.current = null;
        }
        touchScrollCenterRef.current = touchCenter();
        return;
      }
      return;
    }
    const button =
      event.button === 0
        ? "left"
        : event.button === 1
          ? "middle"
          : event.button === 2
            ? "right"
            : null;
    if (!button) return;
    pressedButtonsRef.current.add(button);
    sendInput({ kind: "pointer.move", ...pointerPosition(event) });
    sendInput({ kind: "pointer.button", button, pressed: true });
  };

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.pointerType === "touch") {
      const touchPointer = touchPointersRef.current.get(event.pointerId);
      if (touchPointer) {
        touchPointersRef.current.set(event.pointerId, {
          ...touchPointer,
          x: event.clientX,
          y: event.clientY,
        });
      }
      touchPointersRef.current.delete(event.pointerId);
      if (touchScrollActiveRef.current) {
        if (touchPointersRef.current.size === 0) {
          const twoFingerTap = twoFingerTapRef.current;
          touchScrollActiveRef.current = false;
          touchScrollCenterRef.current = null;
          twoFingerTapRef.current = null;
          if (
            twoFingerTap &&
            !twoFingerTap.moved &&
            Date.now() - twoFingerTap.startedAt <= TWO_FINGER_TAP_MAX_DURATION
          ) {
            sendInput({
              kind: "pointer.move",
              ...pointerPositionAt(event, twoFingerTap.x, twoFingerTap.y),
            });
            sendInput({
              kind: "pointer.button",
              button: "right",
              pressed: true,
            });
            sendInput({
              kind: "pointer.button",
              button: "right",
              pressed: false,
            });
          }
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
    const button =
      event.button === 0
        ? "left"
        : event.button === 1
          ? "middle"
          : event.button === 2
            ? "right"
            : null;
    if (!button) return;
    pressedButtonsRef.current.delete(button);
    sendInput({ kind: "pointer.button", button, pressed: false });
  };

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!event.code) return;
    event.preventDefault();
    if (event.repeat) return;
    pressedKeysRef.current.add(event.code);
    sendInput({ kind: "keyboard.key", code: event.code, pressed: true });
  };

  const onKeyUp = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!event.code) return;
    event.preventDefault();
    pressedKeysRef.current.delete(event.code);
    sendInput({ kind: "keyboard.key", code: event.code, pressed: false });
  };

  const releasePressedInput = useCallback(() => {
    for (const press of mobileKeyPressesRef.current.values()) {
      if (press.repeatTimer) clearTimeout(press.repeatTimer);
      if (press.repeatInterval) clearInterval(press.repeatInterval);
    }
    mobileKeyPressesRef.current.clear();
    setHeldMobileKeys([]);
    for (const code of pressedKeysRef.current) {
      sendInput({ kind: "keyboard.key", code, pressed: false });
    }
    for (const code of mobileModifiersRef.current)
      sendInput({ kind: "keyboard.key", code, pressed: false });
    for (const button of pressedButtonsRef.current) {
      sendInput({ kind: "pointer.button", button, pressed: false });
    }
    pressedKeysRef.current.clear();
    mobileModifiersRef.current.clear();
    setMobileModifiers([]);
    pressedButtonsRef.current.clear();
    touchPointersRef.current.clear();
    touchScrollActiveRef.current = false;
    touchScrollCenterRef.current = null;
    twoFingerTapRef.current = null;
  }, [sendInput]);

  useEffect(() => {
    window.addEventListener("blur", releasePressedInput);
    return () => window.removeEventListener("blur", releasePressedInput);
  }, [releasePressedInput]);

  const clampToolbarPosition = useCallback((left: number, top: number) => {
    const stage = stageRef.current;
    const toolbar = toolbarRef.current;
    if (!stage || !toolbar) return { left, top };
    return {
      left: Math.max(
        4,
        Math.min(stage.clientWidth - toolbar.offsetWidth - 4, left),
      ),
      top: Math.max(
        4,
        Math.min(stage.clientHeight - toolbar.offsetHeight - 4, top),
      ),
    };
  }, []);

  const onToolbarOrbPointerDown = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    event.stopPropagation();
    if (event.button !== 0) return;
    const stage = stageRef.current;
    const toolbar = toolbarRef.current;
    if (!stage || !toolbar) return;
    const toolbarBounds = toolbar.getBoundingClientRect();
    toolbarDragRef.current = {
      pointerId: event.pointerId,
      offsetX: event.clientX - toolbarBounds.left,
      offsetY: event.clientY - toolbarBounds.top,
      startX: event.clientX,
      startY: event.clientY,
      moved: false,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onToolbarOrbPointerMove = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    event.stopPropagation();
    const drag = toolbarDragRef.current;
    const stage = stageRef.current;
    if (!drag || drag.pointerId !== event.pointerId || !stage) return;
    if (
      !drag.moved &&
      Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < 4
    )
      return;
    drag.moved = true;
    event.preventDefault();
    const stageBounds = stage.getBoundingClientRect();
    setToolbarPosition(
      clampToolbarPosition(
        event.clientX - stageBounds.left - drag.offsetX,
        event.clientY - stageBounds.top - drag.offsetY,
      ),
    );
  };

  const onToolbarOrbPointerUp = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    event.stopPropagation();
    const drag = toolbarDragRef.current;
    if (drag?.pointerId === event.pointerId) {
      if (drag.moved) suppressToolbarClickRef.current = true;
      toolbarDragRef.current = null;
    }
  };

  const onToolbarOrbClick = () => {
    if (suppressToolbarClickRef.current) {
      suppressToolbarClickRef.current = false;
      return;
    }
    setToolbarOpen((open) => !open);
  };

  // Keyboard drag (grip in its header); double-click grip re-docks it.
  const clampKeyboardPosition = useCallback(
    (left: number, top: number, width: number) => {
      const stage = stageRef.current;
      const keyboard = keyboardRef.current;
      if (!stage || !keyboard) return { left, top, width };
      return {
        left: Math.max(0, Math.min(stage.clientWidth - width, left)),
        top: Math.max(
          0,
          Math.min(stage.clientHeight - keyboard.offsetHeight, top),
        ),
        width,
      };
    },
    [],
  );

  const onKeyboardGripPointerDown = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    event.stopPropagation();
    if (event.button !== 0) return;
    const stage = stageRef.current;
    const keyboard = keyboardRef.current;
    if (!stage || !keyboard) return;
    const stageBounds = stage.getBoundingClientRect();
    const keyboardBounds = keyboard.getBoundingClientRect();
    keyboardDragRef.current = {
      pointerId: event.pointerId,
      offsetX: event.clientX - keyboardBounds.left,
      offsetY: event.clientY - keyboardBounds.top,
    };
    setKeyboardPosition(
      clampKeyboardPosition(
        keyboardBounds.left - stageBounds.left,
        keyboardBounds.top - stageBounds.top,
        keyboardBounds.width,
      ),
    );
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onKeyboardGripPointerMove = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    event.stopPropagation();
    const drag = keyboardDragRef.current;
    const stage = stageRef.current;
    const keyboard = keyboardRef.current;
    if (!drag || drag.pointerId !== event.pointerId || !stage || !keyboard)
      return;
    event.preventDefault();
    const stageBounds = stage.getBoundingClientRect();
    setKeyboardPosition(
      clampKeyboardPosition(
        event.clientX - stageBounds.left - drag.offsetX,
        event.clientY - stageBounds.top - drag.offsetY,
        keyboard.offsetWidth,
      ),
    );
  };

  const onKeyboardGripPointerUp = (
    event: ReactPointerEvent<HTMLButtonElement>,
  ) => {
    event.stopPropagation();
    if (keyboardDragRef.current?.pointerId === event.pointerId) {
      keyboardDragRef.current = null;
    }
  };

  // Keep a dragged toolbar inside the stage when it resizes/fullscreens.
  useEffect(() => {
    if (!toolbarPosition) return;
    const onResize = () =>
      setToolbarPosition((position) =>
        position ? clampToolbarPosition(position.left, position.top) : position,
      );
    window.addEventListener("resize", onResize);
    document.addEventListener("fullscreenchange", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      document.removeEventListener("fullscreenchange", onResize);
    };
  }, [clampToolbarPosition, toolbarPosition]);

  useEffect(() => {
    if (!toolbarPosition) return;
    setToolbarPosition((position) =>
      position ? clampToolbarPosition(position.left, position.top) : position,
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [toolbarOpen]);

  useEffect(() => {
    if (!keyboardPosition) return;
    const onResize = () =>
      setKeyboardPosition((position) =>
        position
          ? clampKeyboardPosition(position.left, position.top, position.width)
          : position,
      );
    window.addEventListener("resize", onResize);
    document.addEventListener("fullscreenchange", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      document.removeEventListener("fullscreenchange", onResize);
    };
  }, [clampKeyboardPosition, keyboardPosition]);

  const toggleFullscreen = async () => {
    const stage = stageRef.current;
    if (!stage) return;
    try {
      if (document.fullscreenElement === stage) {
        getKeyboardLockApi()?.unlock?.();
        await document.exitFullscreen();
      } else {
        await stage.requestFullscreen();
        stage.querySelector<HTMLElement>('[role="application"]')?.focus({
          preventScroll: true,
        });
        const keyboard = getKeyboardLockApi();
        if (keyboard?.lock) {
          await keyboard.lock(["MetaLeft", "MetaRight", "KeyR"]);
          setError(null);
        } else {
          setError(
            "This browser cannot capture Windows shortcuts. Use the on-screen Win key for combinations such as Win+R.",
          );
        }
      }
    } catch (fullscreenError) {
      setError(
        fullscreenError instanceof Error && document.fullscreenElement !== stage
          ? fullscreenError.message
          : "Fullscreen is active, but this browser could not capture Windows shortcuts. Use the on-screen Win key if Win+R opens your local desktop.",
      );
    }
  };

  const allowed = admin?.role === "LAB_ADMIN" || admin?.role === "SUPER_ADMIN";
  const active = Boolean(session);
  const secureDesktopActive =
    inputDesktopState?.name.toLowerCase() === "winlogon";

  useEffect(() => {
    if (!active) return;
    const stage = stageRef.current;
    if (!stage) return;
    const suppressPageScroll = (event: WheelEvent) => event.preventDefault();
    stage.addEventListener("wheel", suppressPageScroll, { passive: false });
    return () => stage.removeEventListener("wheel", suppressPageScroll);
  }, [active]);

  const menuRowClass =
    "flex min-h-10 w-full items-center gap-2.5 rounded-xl px-3 text-left text-[13px] font-medium text-white outline-none motion-safe:transition hover:bg-white/10 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45";
  const statusText = active
    ? phase === "active"
      ? "Connected"
      : phase === "connecting"
        ? "Connecting\u2026"
        : "Ending session\u2026"
    : phase === "starting"
      ? "Starting\u2026"
      : phase === "stopping" || stopRequestPending
        ? "Closing session\u2026"
        : "Not connected";
  const statusDotClass =
    active && phase === "active"
      ? "bg-emerald-400 shadow-[0_0_0_3px_rgba(52,211,153,0.2)]"
      : active ||
          phase === "starting" ||
          phase === "stopping" ||
          stopRequestPending
        ? "bg-amber-400 motion-safe:animate-pulse"
        : "bg-slate-500";
  const toolbarOrbStatusClass =
    active && phase === "active"
      ? "border-emerald-300/50 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(52,211,153,0.45),rgba(5,150,105,0.28)_45%,rgba(2,6,23,0.82)_100%)] shadow-[0_12px_30px_-10px_rgba(16,185,129,0.65)]"
      : error && !active
        ? "border-red-300/50 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(248,113,113,0.45),rgba(220,38,38,0.28)_45%,rgba(2,6,23,0.82)_100%)] shadow-[0_12px_30px_-10px_rgba(239,68,68,0.65)]"
        : active ||
            phase === "starting" ||
            phase === "connecting" ||
            phase === "stopping" ||
            stopRequestPending
          ? "border-amber-300/50 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(251,191,36,0.45),rgba(217,119,6,0.28)_45%,rgba(2,6,23,0.82)_100%)] shadow-[0_12px_30px_-10px_rgba(245,158,11,0.65)] motion-safe:animate-pulse"
          : "border-white/25 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(255,255,255,0.28),rgba(100,116,139,0.32)_45%,rgba(2,6,23,0.78)_100%)] shadow-[0_12px_30px_-10px_rgba(2,6,23,0.8)] hover:border-white/45";
  const settingsLocked =
    phase === "starting" || phase === "stopping" || stopRequestPending;

  const toolsMenu = (
    <div
      ref={toolbarRef}
      className={`pointer-events-auto absolute flex flex-col items-end gap-2 ${toolbarPosition ? "" : "bottom-3 right-3"}`}
      style={
        toolbarPosition
          ? { left: toolbarPosition.left, top: toolbarPosition.top }
          : undefined
      }
    >
      {toolbarOpen && (
        <div
          className="max-h-96 w-[min(17rem,calc(100vw-2rem))] overflow-y-auto overscroll-contain rounded-2xl border border-white/15 bg-slate-950/90 p-3 shadow-2xl shadow-black/50 backdrop-blur-xl"
          style={{ maxHeight: "calc(100cqh - 4.75rem)" }}
        >
          <p
            className="mb-1 flex items-center gap-2 px-1 text-[13px] font-semibold text-white"
            role="status"
          >
            <span
              aria-hidden="true"
              className={`h-2 w-2 shrink-0 rounded-full ${statusDotClass}`}
            />
            {statusText}
          </p>
          {active && clipboardStatus && (
            <p
              className="mb-1 px-1 text-[11px] leading-relaxed text-white/60"
              role="status"
            >
              {clipboardStatus}
            </p>
          )}
          <>
            <button
              type="button"
              className={menuRowClass}
              onClick={() => {
                setToolbarOpen(false);
                toggleKeyboard();
              }}
            >
              <Keyboard size={16} /> Keyboard
            </button>
            <button
              type="button"
              className={menuRowClass}
              disabled={
                !clipboardEnabled || clipboardUpdating || phase !== "active"
              }
              onClick={() => void sendDashboardClipboard()}
            >
              <Send size={15} /> Paste to PC
            </button>
            <button
              type="button"
              className={menuRowClass}
              disabled={
                !clipboardEnabled ||
                clipboardUpdating ||
                phase !== "active" ||
                !clipboardPayload
              }
              onClick={() => void copyRemoteClipboard()}
            >
              <Copy size={15} /> Copy from PC
            </button>
            <button
              type="button"
              className={menuRowClass}
              title="Capture Windows shortcuts such as Win+R in supported browsers"
              onClick={() => {
                setToolbarOpen(false);
                void toggleFullscreen();
              }}
            >
              <Maximize size={15} />{" "}
              {isFullscreen ? "Exit full screen" : "Full screen"}
            </button>
            <div className="mx-1 my-2.5 border-t border-white/10" />
            <dl className="space-y-1.5 px-1 text-[12px]">
              <div className="flex items-center justify-between gap-3">
                <dt className="text-white/55">Connection</dt>
                <dd className="m-0 font-medium text-white/90">
                  {session?.video_transport === "mjpeg" ? "MJPEG" : "WebRTC"}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt className="text-white/55">Screen size</dt>
                <dd className="m-0 font-medium text-white/90">
                  {resolution === "1080p" ? "High" : "Standard"}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3">
                <dt className="text-white/55">Image quality</dt>
                <dd className="m-0 font-medium text-white/90">{quality}</dd>
              </div>
            </dl>
            <p className="mb-0 mt-2 px-1 text-[11px] leading-relaxed text-white/45">
              Settings apply to the next session. On touchscreens, two fingers
              scroll and a two-finger tap is right-click.
            </p>
            <button
              type="button"
              disabled={phase === "stopping"}
              className="mt-3 flex min-h-10 w-full items-center justify-center gap-2 rounded-xl bg-red-500/90 px-3 text-[13px] font-semibold text-white outline-none motion-safe:transition hover:bg-red-500 focus-visible:ring-2 focus-visible:ring-red-300 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45"
              onClick={() => void stopSession(session!.session_id)}
            >
              <Square size={13} />{" "}
              {phase === "stopping" ? "Ending session\u2026" : "End session"}
            </button>
          </>
        </div>
      )}
      <button
        type="button"
        aria-label="Remote tools"
        aria-expanded={toolbarOpen}
        title="Tap for tools \u00b7 drag to move \u00b7 double-click to reset"
        className={`relative grid h-11 w-11 shrink-0 cursor-grab
          touch-none select-none place-items-center overflow-hidden
          rounded-full border text-white outline-none backdrop-blur-xl
          [-webkit-tap-highlight-color:transparent]
          motion-safe:transition-[transform,box-shadow,background-color,border-color]
          motion-safe:duration-200 motion-safe:ease-out
          hover:shadow-[0_14px_34px_-10px_rgba(2,6,23,0.75)]
          focus-visible:ring-2 focus-visible:ring-sky-300
          focus-visible:ring-offset-2 focus-visible:ring-offset-slate-950
          motion-safe:hover:scale-105 motion-safe:active:scale-95
          active:cursor-grabbing ${toolbarOrbStatusClass}`}
        onPointerDown={onToolbarOrbPointerDown}
        onPointerMove={onToolbarOrbPointerMove}
        onPointerUp={onToolbarOrbPointerUp}
        onPointerCancel={onToolbarOrbPointerUp}
        onClick={onToolbarOrbClick}
        onDoubleClick={() => setToolbarPosition(null)}
      >
        <MoreHorizontal
          size={20}
          className={`motion-safe:transition-transform duration-500 ${toolbarOpen ? "rotate-90" : ""}`}
        />
        {/* {(active || phase === "starting") && (
          <span
            aria-hidden="true"
            className={`absolute right-1 top-1 h-2 w-2 rounded-full ring-2 ring-slate-950/50 ${statusDotClass}`}
          />
        )} */}
      </button>
    </div>
  );

  const keyboardPanel = (
    <div
      ref={keyboardRef}
      className={`pointer-events-auto absolute border-white/15 bg-slate-950/95 shadow-2xl shadow-black/50 backdrop-blur-xl ${keyboardPosition ? "rounded-2xl border p-2.5" : keyboardCompact ? "bottom-3 left-1/2 w-[min(640px,calc(100%-1rem))] -translate-x-1/2 rounded-2xl border p-2" : "inset-x-0 bottom-0 border-t p-2.5 sm:p-3"}`}
      style={
        keyboardPosition
          ? {
              left: keyboardPosition.left,
              top: keyboardPosition.top,
              width: keyboardPosition.width,
            }
          : undefined
      }
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="flex items-center text-[12px] font-medium text-white/90">
          <button
            type="button"
            aria-label="Drag to move keyboard"
            title="Drag to move · double-click to dock"
            className="mr-1 grid min-h-9 w-7 shrink-0 cursor-grab touch-none select-none place-items-center rounded-lg text-white/50 outline-none motion-safe:transition hover:bg-white/15 hover:text-white focus-visible:ring-2 focus-visible:ring-sky-300 active:cursor-grabbing"
            onPointerDown={onKeyboardGripPointerDown}
            onPointerMove={onKeyboardGripPointerMove}
            onPointerUp={onKeyboardGripPointerUp}
            onPointerCancel={onKeyboardGripPointerUp}
            onDoubleClick={() => setKeyboardPosition(null)}
          >
            <GripVertical size={16} />
          </button>
          Keyboard
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            aria-pressed={keyboardCompact}
            className="flex min-h-9 items-center rounded-lg bg-white/10 px-2.5 text-[11px] font-medium outline-none motion-safe:transition hover:bg-white/20 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95"
            onClick={toggleKeyboardCompact}
          >
            {keyboardCompact ? <Maximize size={14} /> : <Minimize size={14} />}
          </button>
          <button
            type="button"
            aria-label="Paste dashboard clipboard on remote PC"
            className="flex min-h-9 items-center gap-1.5 rounded-lg bg-white/10 px-2.5 text-[11px] font-medium outline-none motion-safe:transition hover:bg-white/20 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95 disabled:cursor-not-allowed disabled:opacity-45"
            disabled={
              !clipboardEnabled || clipboardUpdating || phase !== "active"
            }
            onClick={() => void sendDashboardClipboard()}
          >
            <Send size={14} />
          </button>
          <button
            type="button"
            aria-label="Copy latest remote clipboard"
            className="flex min-h-9 items-center gap-1.5 rounded-lg bg-white/10 px-2.5 text-[11px] font-medium outline-none motion-safe:transition hover:bg-white/20 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95 disabled:cursor-not-allowed disabled:opacity-45"
            disabled={
              !clipboardEnabled ||
              clipboardUpdating ||
              phase !== "active" ||
              !clipboardPayload
            }
            onClick={() => void copyRemoteClipboard()}
          >
            <Copy size={14} />
          </button>
          <button
            type="button"
            className="flex min-h-9 items-center gap-1 rounded-lg bg-sky-600 px-3 text-[11px] font-medium outline-none motion-safe:transition hover:bg-sky-500 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95"
            onClick={toggleKeyboard}
          >
            <ChevronDown size={14} /> Done
          </button>
        </div>
      </div>
      <div className="overflow-x-auto pb-0.5">
        <div
          className={`${keyboardCompact ? "min-w-[500px]" : "min-w-[560px]"} space-y-1`}
          aria-label="On-screen keyboard"
        >
          {MOBILE_KEY_ROWS.map((row, rowIndex) => (
            <div key={rowIndex} className="flex gap-1">
              {row.map((key) => (
                <button
                  key={`${key.code}-${key.label}`}
                  type="button"
                  disabled={phase !== "active"}
                  aria-pressed={mobileModifiers.includes(key.code)}
                  className={`${keyboardCompact ? "min-h-8 text-[11px]" : "min-h-11 text-[12px]"} min-w-0 flex-1 touch-manipulation select-none rounded-lg border border-white/10 px-1 font-medium shadow-[inset_0_1px_0_rgba(255,255,255,0.08),0_1px_2px_rgba(0,0,0,0.45)] outline-none motion-safe:transition disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95 ${mobileModifiers.includes(key.code) ? "bg-sky-600 shadow-[0_0_12px_rgba(2,132,199,0.45)]" : "bg-white/10 hover:bg-white/20 active:bg-sky-600"} ${heldMobileKeys.includes(key.code) ? "bg-sky-500" : ""}`}
                  style={key.wide ? { flexGrow: key.wide } : undefined}
                  onPointerDown={(event) =>
                    startMobileKeyPress(event, key.code)
                  }
                  onPointerUp={endMobileKeyPress}
                  onPointerCancel={endMobileKeyPress}
                  onLostPointerCapture={endMobileKeyPress}
                  onClick={() => {
                    if (suppressMobileClickRef.current) {
                      suppressMobileClickRef.current = false;
                      return;
                    }
                    pressMobileKey(key.code);
                  }}
                >
                  {key.label}
                </button>
              ))}
            </div>
          ))}
        </div>
      </div>
      {keyboardStatus && (
        <p className="mb-0 mt-2 px-1 text-[11px] text-white/70" role="status">
          {keyboardStatus}
        </p>
      )}
    </div>
  );

  return (
    <Panel>
      <PanelTitle>Remote access</PanelTitle>
      <div
        ref={stageRef}
        className={`relative mt-3 aspect-video overflow-hidden [container-type:size] overscroll-contain rounded-2xl border border-black/30 bg-[radial-gradient(120%_120%_at_50%_0%,#1e293b_0%,#020617_55%,#000000_100%)] shadow-[0_24px_60px_-24px_rgba(2,6,23,0.55)] ring-1 ring-black/20 dark:border-white/10 dark:ring-white/10 ${isFullscreen ? "h-screen w-screen aspect-auto rounded-none border-0 shadow-none ring-0 dark:ring-0" : ""}`}
      >
        {active ? (
          <div
            className="relative h-full w-full outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-sky-400/70"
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
                delta_x: Math.max(
                  -1200,
                  Math.min(1200, Math.round(event.deltaX)),
                ),
                delta_y: Math.max(
                  -1200,
                  Math.min(1200, Math.round(event.deltaY)),
                ),
              });
            }}
            onKeyDown={onKeyDown}
            onKeyUp={onKeyUp}
            onBlur={(event) => {
              if (
                !event.currentTarget.contains(
                  event.relatedTarget as Node | null,
                )
              )
                releasePressedInput();
            }}
            onContextMenu={(event) => event.preventDefault()}
          >
            {session?.video_transport === "mjpeg" ? (
              <img
                ref={imageRef}
                className="h-full w-full select-none object-contain"
                src={`${devicesApi.remoteDesktopVideoUrl(deviceId, session.session_id)}?reconnect=${mjpegReconnectAttempt}`}
                alt="Remote desktop video"
                draggable={false}
                onLoad={() => {
                  if (sessionIdRef.current !== session.session_id) return;
                  setError(null);
                  setInputError(null);
                  setPhase("active");
                  void enableClipboardSharing();
                }}
                onError={() => {
                  if (
                    sessionIdRef.current !== session.session_id ||
                    mjpegReconnectTimerRef.current !== null
                  )
                    return;
                  setPhase("connecting");
                  setError(
                    "The Remote Desktop stream was interrupted. Reconnecting…",
                  );
                  const delay = Math.min(
                    1000 * 2 ** Math.min(mjpegReconnectAttempt, 4),
                    15000,
                  );
                  mjpegReconnectTimerRef.current = window.setTimeout(() => {
                    mjpegReconnectTimerRef.current = null;
                    if (sessionIdRef.current === session.session_id) {
                      setMjpegReconnectAttempt((attempt) => attempt + 1);
                    }
                  }, delay);
                }}
              />
            ) : (
              <video
                ref={videoRef}
                className="h-full w-full select-none object-contain"
                autoPlay
                muted
                playsInline
                aria-label="Remote desktop video"
              />
            )}
            {(secureDesktopActive ||
              inputDesktopState?.error ||
              phase !== "active" ||
              videoPaused ||
              inputError) && (
              <div className="pointer-events-none absolute inset-x-3 top-3 z-10 flex justify-center">
                <div
                  className={`max-w-xl rounded-xl border px-4 py-3 text-center shadow-xl backdrop-blur-md ${secureDesktopActive || inputDesktopState?.error || inputError ? "border-amber-300/30 bg-slate-950/85 text-amber-100" : "border-white/15 bg-slate-950/80 text-white"}`}
                  role="status"
                  aria-live="polite"
                >
                  <p className="m-0 text-[12px] font-semibold">
                    {secureDesktopActive
                      ? "Windows security prompt is active"
                      : inputDesktopState?.error
                        ? "Windows desktop access is restricted"
                        : phase !== "active"
                          ? "Reconnecting to the remote computer"
                          : videoPaused
                            ? "Remote video paused"
                            : "Remote input needs attention"}
                  </p>
                  <p className="mb-0 mt-1 text-[11px] leading-relaxed text-white/75">
                    {secureDesktopActive
                      ? "You can answer this prompt right here. If the picture pauses for a few seconds, wait — it comes back on its own."
                      : inputDesktopState?.error
                        ? "Windows restricted access to the active desktop. Complete any prompt on the PC, then wait for the desktop to return."
                        : phase !== "active"
                          ? (error ??
                            "The remote connection is being restored.")
                          : videoPaused
                            ? "Windows stopped sending desktop frames. Waiting for the screen stream to resume."
                            : inputError}
                  </p>
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="relative flex h-full overflow-y-auto overscroll-contain bg-[radial-gradient(90%_90%_at_50%_0%,#1e293b_0%,#020617_60%,#000000_100%)] px-4 py-4 text-white">
            <div className="m-auto w-full max-w-md rounded-3xl border border-white/10 bg-white/[0.04] px-6 py-6 text-center shadow-2xl shadow-black/40 ring-1 ring-white/5 backdrop-blur sm:px-8">
              <Monitor
                className={`mx-auto mb-3 text-sky-300/80 ${phase === "starting" ? "motion-safe:animate-pulse" : ""}`}
                size={36}
              />
              <h3 className="mb-2 text-lg font-semibold tracking-tight">
                {phase === "starting"
                  ? "Starting remote access"
                  : "Ready to connect"}
              </h3>
              <p className="mb-5 text-[13px] leading-relaxed text-slate-400">
                {phase === "starting"
                  ? "Waiting for the computer to respond."
                  : !allowed
                    ? "An administrator account is required to start remote access."
                    : "Start a session to access this computer."}
              </p>
              <div className="mb-5 grid gap-3 text-left sm:grid-cols-2">
                <label className="grid gap-1 text-[12px] font-medium text-white/80">
                  Connection type
                  <select
                    className="min-h-9 cursor-pointer rounded-lg border border-white/15 bg-white/10 px-2.5 text-[12px] text-white outline-none motion-safe:transition hover:border-white/30 focus-visible:ring-2 focus-visible:ring-sky-300 disabled:cursor-not-allowed disabled:opacity-45 [&>option]:text-slate-900"
                    value={videoTransport}
                    disabled={settingsLocked}
                    onChange={(event) =>
                      setVideoTransport(
                        event.target.value === "mjpeg" ? "mjpeg" : "webrtc",
                      )
                    }
                  >
                    <option value="webrtc">WebRTC (recommended)</option>
                    <option value="mjpeg">MJPEG (server relay)</option>
                  </select>
                </label>
                <label className="grid gap-1 text-[12px] font-medium text-white/80">
                  Screen size
                  <select
                    className="min-h-9 cursor-pointer rounded-lg border border-white/15 bg-white/10 px-2.5 text-[12px] text-white outline-none motion-safe:transition hover:border-white/30 focus-visible:ring-2 focus-visible:ring-sky-300 disabled:cursor-not-allowed disabled:opacity-45 [&>option]:text-slate-900"
                    value={resolution}
                    disabled={settingsLocked}
                    onChange={(event) =>
                      setResolution(
                        event.target.value === "1080p" ? "1080p" : "720p",
                      )
                    }
                  >
                    <option value="720p">Standard</option>
                    <option value="1080p">High</option>
                  </select>
                </label>
                <label className="grid gap-1 text-[12px] font-medium text-white/80 sm:col-span-2">
                  <span className="flex items-center justify-between">
                    Image quality
                    <span className="font-normal text-white/55">{quality}</span>
                  </span>
                  <input
                    type="range"
                    min={20}
                    max={80}
                    step={5}
                    value={quality}
                    disabled={settingsLocked}
                    className="w-full cursor-pointer accent-sky-400 disabled:cursor-not-allowed disabled:opacity-45"
                    aria-label="Remote Desktop source image quality"
                    onChange={(event) => setQuality(Number(event.target.value))}
                  />
                  <span className="text-[11px] font-normal text-white/45">
                    Higher quality may use more data.
                  </span>
                </label>
              </div>
              <Button
                disabled={
                  !allowed ||
                  phase === "starting" ||
                  phase === "stopping" ||
                  stopRequestPending
                }
                onClick={() => void start()}
              >
                <MousePointer2 size={14} />{" "}
                {phase === "starting" ? "Starting…" : "Start remote access"}
              </Button>
            </div>
          </div>
        )}
        <div
          data-remote-actions
          className="pointer-events-none absolute inset-0 z-20 text-white"
          onPointerDown={(event) => event.stopPropagation()}
          onPointerMove={(event) => event.stopPropagation()}
          onPointerUp={(event) => event.stopPropagation()}
          onPointerCancel={(event) => event.stopPropagation()}
          onWheel={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
          onKeyUp={(event) => event.stopPropagation()}
          onContextMenu={(event) => event.preventDefault()}
        >
          {active && keyboardOpen ? keyboardPanel : active ? toolsMenu : null}
        </div>
        {error && (!active || phase === "active") && (
          <div
            className="pointer-events-none absolute bottom-3 left-3 z-10 max-w-[min(24rem,calc(100%-5rem))] rounded-xl border border-red-300/30 bg-slate-950/85 px-3 py-2 text-[12px] leading-relaxed text-red-200 shadow-xl backdrop-blur-md"
            role="alert"
          >
            {error}
          </div>
        )}
      </div>
    </Panel>
  );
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
  void devicesApi
    .stopRemoteDesktop(deviceId, sessionId)
    .catch((error: unknown) => {
      console.error(
        "Could not stop the interactive Remote Desktop session.",
        error,
      );
    });
}
