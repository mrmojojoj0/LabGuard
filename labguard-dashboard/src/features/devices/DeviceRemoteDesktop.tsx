import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import {
  Copy,
  GripVertical,
  Keyboard,
  Maximize,
  Monitor,
  MoreHorizontal,
  MousePointer2,
  Send,
  Square,
  X,
} from "lucide-react";
import { flushSync } from "react-dom";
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

type ToolsDrag = {
  pointerId: number;
  startX: number;
  startY: number;
  startLeft: number;
  startTop: number;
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
    { label: "↑", code: "ArrowUp" },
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
  const [toolsOpen, setToolsOpen] = useState(false);
  const [toolsPosition, setToolsPosition] = useState<{
    left: number;
    top: number;
  } | null>(null);
  const [keyboardStatus, setKeyboardStatus] = useState<string | null>(null);
  const [mobileKeyboardCompact, setMobileKeyboardCompact] = useState(true);
  const [mobileModifiers, setMobileModifiers] = useState<string[]>([]);
  const [heldMobileKeys, setHeldMobileKeys] = useState<string[]>([]);
  const [remoteCursor, setRemoteCursor] = useState("default");
  const [error, setError] = useState<string | null>(null);
  const [inputError, setInputError] = useState<string | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [stopRequestPending, setStopRequestPending] = useState(false);
  const sessionIdRef = useRef<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const mjpegReconnectTimerRef = useRef<number | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const toolsContainerRef = useRef<HTMLDivElement | null>(null);
  const toolsDragRef = useRef<ToolsDrag | null>(null);
  const suppressToolsClickRef = useRef(false);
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

  const flushServerInput = useCallback(async (sessionId: string) => {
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
            throw new Error("Some Remote Desktop input could not be sent.");
          }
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
  }, [deviceId]);

  const stopSession = useCallback(
    async (sessionId: string, reason?: string) => {
      if (sessionIdRef.current !== sessionId) return;
      await flushServerInput(sessionId);
      sessionIdRef.current = null;
      setSession(null);
      setKeyboardOpen(false);
      setToolsOpen(false);
      setKeyboardStatus(null);
      clipboardEnabledRef.current = false;
      setClipboardEnabled(false);
      setClipboardUpdating(false);
      setClipboardPayload(null);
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
              if (peer === nextPeer && nextPeer.connectionState === "disconnected") {
                scheduleReconnect("The Remote Desktop connection was interrupted.");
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
          if (message.kind === "ack" && message.accepted === false) {
            setInputError("Some input could not be sent. Please try again.");
          }
        } catch {
          setInputError("The connection had a problem. Please try again.");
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
        if (state.input_results.some((result) => result.accepted === false)) {
          setInputError("Some input could not be sent. Please try again.");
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
      (videoTransport === "webrtc" &&
        (typeof RTCPeerConnection === "undefined" ||
          typeof RTCRtpSender === "undefined" ||
          typeof RTCRtpSender.getCapabilities !== "function"))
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
    setMjpegReconnectAttempt(0);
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
    if (channel?.readyState !== "open") return false;
    channel.send(
      JSON.stringify({
        ...payload,
        event_id: createInputEventId(),
      }),
    );
    return true;
  };

  const openMobileKeyboard = () => {
    flushSync(() => {
      setToolsOpen(true);
      setKeyboardOpen(true);
    });
  };

  const toggleMobileKeyboard = () => {
    if (keyboardOpen) {
      for (const code of mobileModifiersRef.current)
        sendInput({ kind: "keyboard.key", code, pressed: false });
      mobileModifiersRef.current.clear();
      setMobileModifiers([]);
      setKeyboardOpen(false);
      return;
    }
    openMobileKeyboard();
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

  const onToolsPointerDown = (event: ReactPointerEvent<HTMLElement>) => {
    event.stopPropagation();
    if (
      event.currentTarget.tagName !== "BUTTON" &&
      event.target instanceof Element &&
      event.target.closest("button")
    )
      return;
    if (event.button !== 0) return;
    const stage = stageRef.current;
    const container = toolsContainerRef.current;
    if (!stage || !container) return;
    const stageBounds = stage.getBoundingClientRect();
    const containerBounds = container.getBoundingClientRect();
    toolsDragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      startLeft: containerBounds.left - stageBounds.left,
      startTop: containerBounds.top - stageBounds.top,
      moved: false,
    };
    if (typeof event.currentTarget.setPointerCapture === "function") {
      event.currentTarget.setPointerCapture(event.pointerId);
    }
  };

  const onToolsPointerMove = (event: ReactPointerEvent<HTMLElement>) => {
    event.stopPropagation();
    const drag = toolsDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const deltaX = event.clientX - drag.startX;
    const deltaY = event.clientY - drag.startY;
    if (!drag.moved && Math.hypot(deltaX, deltaY) < 4) return;
    drag.moved = true;
    event.preventDefault();
    const stage = stageRef.current;
    const container = toolsContainerRef.current;
    if (!stage || !container) return;
    const stageBounds = stage.getBoundingClientRect();
    const containerBounds = container.getBoundingClientRect();
    setToolsPosition({
      left: Math.max(
        0,
        Math.min(
          stageBounds.width - containerBounds.width,
          drag.startLeft + deltaX,
        ),
      ),
      top: Math.max(
        0,
        Math.min(
          stageBounds.height - containerBounds.height,
          drag.startTop + deltaY,
        ),
      ),
    });
  };

  const onToolsPointerUp = (event: ReactPointerEvent<HTMLElement>) => {
    event.stopPropagation();
    const drag = toolsDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    if (drag.moved && event.currentTarget.tagName === "BUTTON") {
      suppressToolsClickRef.current = true;
    }
    toolsDragRef.current = null;
  };

  const onToolsPointerCancel = (event: ReactPointerEvent<HTMLElement>) => {
    event.stopPropagation();
    toolsDragRef.current = null;
  };

  const onToolsClick = (event: ReactMouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    if (suppressToolsClickRef.current) {
      suppressToolsClickRef.current = false;
      return;
    }
    setToolsOpen((open) => !open);
  };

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
        fullscreenError instanceof Error &&
        document.fullscreenElement !== stage
          ? fullscreenError.message
          : "Fullscreen is active, but this browser could not capture Windows shortcuts. Use the on-screen Win key if Win+R opens your local desktop.",
      );
    }
  };

  const allowed = admin?.role === "LAB_ADMIN" || admin?.role === "SUPER_ADMIN";
  const active = Boolean(session);

  useEffect(() => {
    if (!active) return;
    const stage = stageRef.current;
    const container = toolsContainerRef.current;
    if (!stage || !container) return;
    const stageBounds = stage.getBoundingClientRect();
    const containerBounds = container.getBoundingClientRect();
    const maxLeft = Math.max(0, stage.clientWidth - container.offsetWidth);
    const maxTop = Math.max(0, stage.clientHeight - container.offsetHeight);
    setToolsPosition((position) => {
      const current = position ?? {
        left: containerBounds.left - stageBounds.left,
        top: containerBounds.top - stageBounds.top,
      };
      const left = Math.max(0, Math.min(current.left, maxLeft));
      const top = Math.max(0, Math.min(current.top, maxTop));
      if (left === current.left && top === current.top) return position;
      return { left, top };
    });
  }, [active, keyboardOpen, toolsOpen, toolsPosition]);

  useEffect(() => {
    if (!active) return;
    const stage = stageRef.current;
    if (!stage) return;
    const suppressPageScroll = (event: WheelEvent) => event.preventDefault();
    stage.addEventListener("wheel", suppressPageScroll, { passive: false });
    return () => stage.removeEventListener("wheel", suppressPageScroll);
  }, [active]);

  return (
    <Panel>
      <PanelTitle>Remote access</PanelTitle>
      <p className="my-3 max-w-prose text-[13px] leading-relaxed text-[var(--color-muted)]">
        Connect to and control this computer. Remote sessions are authorized and
        logged.
      </p>
      {!allowed && (
        <p className="mb-3 w-fit rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-2 text-[12px] text-[var(--color-muted)]">
          An administrator account is required to start remote access.
        </p>
      )}
      <div className="mb-3 flex flex-wrap items-center gap-2.5">
        {active ? (
          <>
            <Button
              disabled={phase === "stopping"}
              onClick={() => void stopSession(session!.session_id)}
            >
              <Square size={13} />{" "}
              {phase === "stopping" ? "Ending session…" : "End session"}
            </Button>
            <Button
              onClick={() => void toggleFullscreen()}
              title="Capture Windows shortcuts such as Win+R in supported browsers"
            >
              <Maximize size={14} />{" "}
              {isFullscreen ? "Exit full screen" : "Full screen"}
            </Button>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium shadow-sm ring-1 ring-inset ${phase === "active" ? "bg-emerald-50 text-emerald-800 ring-emerald-600/20 dark:bg-emerald-500/15 dark:text-emerald-300 dark:ring-emerald-400/25" : "bg-slate-100 text-slate-700 ring-slate-500/15 dark:bg-white/10 dark:text-slate-200 dark:ring-white/15"}`}
              role="status"
            >
              <span
                aria-hidden="true"
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${phase === "active" ? "bg-emerald-500 shadow-[0_0_0_3px_rgba(16,185,129,0.18)]" : "bg-amber-500 motion-safe:animate-pulse"}`}
              />
              {phase === "active"
                ? "Connected"
                : phase === "connecting"
                  ? "Connecting…"
                  : "Ending session…"}
            </span>
          </>
        ) : phase === "stopping" || stopRequestPending ? (
          <span
            className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-surface-subtle)] px-3 py-1 text-[12px] text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]"
            role="status"
          >
            <span
              aria-hidden="true"
              className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500 motion-safe:animate-pulse"
            />
            Closing session…
          </span>
        ) : null}
      </div>
      {active && clipboardStatus && (
        <p
          className="mb-3 w-fit rounded-full bg-[var(--color-surface-subtle)] px-3 py-1.5 text-[11px] text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]"
          role="status"
        >
          {clipboardEnabled ? "Clipboard sharing is on. " : ""}
          {clipboardStatus}
        </p>
      )}
      {!active && phase === "stopped" && !stopRequestPending && (
        <details className="group mb-3 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3.5 py-2.5 shadow-sm motion-safe:transition-colors hover:border-[var(--color-primary)]/40">
          <summary className="cursor-pointer select-none rounded-md text-[12px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]/50">
            Connection settings
          </summary>
          <div className="mt-3 flex flex-wrap items-end gap-5">
            <label className="grid gap-1 text-[12px] font-medium">
              Connection type
              <select
                className="min-h-9 cursor-pointer rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-[12px] shadow-sm outline-none motion-safe:transition hover:border-[var(--color-primary)]/50 focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]/50"
                value={videoTransport}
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
            <label className="grid gap-1 text-[12px] font-medium">
              Screen size
              <select
                className="min-h-9 cursor-pointer rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-[12px] shadow-sm outline-none motion-safe:transition hover:border-[var(--color-primary)]/50 focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]/50"
                value={resolution}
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
            <label className="grid min-w-48 gap-1 text-[12px] font-medium">
              Image quality
              <input
                type="range"
                min={20}
                max={80}
                step={5}
                value={quality}
                className="w-full cursor-pointer accent-[var(--color-primary)]"
                aria-label="Remote Desktop source image quality"
                onChange={(event) => setQuality(Number(event.target.value))}
              />
              <span className="text-[11px] font-normal text-[var(--color-muted)]">
                Higher quality may use more data.
              </span>
            </label>
          </div>
        </details>
      )}
      <div
        ref={stageRef}
        className={`aspect-video overflow-hidden overscroll-contain rounded-2xl border border-black/30 bg-[radial-gradient(120%_120%_at_50%_0%,#1e293b_0%,#020617_55%,#000000_100%)] shadow-[0_24px_60px_-24px_rgba(2,6,23,0.55)] ring-1 ring-black/20 dark:border-white/10 dark:ring-white/10 ${isFullscreen ? "h-screen w-screen aspect-auto rounded-none border-0 shadow-none ring-0 dark:ring-0" : ""}`}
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
                  setError("The Remote Desktop stream was interrupted. Reconnecting…");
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
            <div
              ref={toolsContainerRef}
              data-remote-actions
              className="absolute z-20 flex flex-col items-end gap-2 text-white"
              style={
                toolsPosition
                  ? { left: toolsPosition.left, top: toolsPosition.top }
                  : { right: "0.75rem", bottom: "0.75rem" }
              }
              onPointerDown={(event) => event.stopPropagation()}
              onPointerMove={(event) => event.stopPropagation()}
              onPointerUp={(event) => event.stopPropagation()}
              onPointerCancel={(event) => event.stopPropagation()}
              onWheel={(event) => event.stopPropagation()}
              onKeyDown={(event) => event.stopPropagation()}
              onKeyUp={(event) => event.stopPropagation()}
              onContextMenu={(event) => event.preventDefault()}
            >
              {toolsOpen &&
                (keyboardOpen ? (
                  <div
                    id="remote-desktop-tools-panel"
                    className={`${mobileKeyboardCompact ? "w-auto max-w-[calc(100vw-1rem)]" : "w-[min(48rem,calc(100vw-1rem))]"} rounded-2xl border border-white/15 bg-slate-950/90 p-2.5 text-white shadow-2xl shadow-black/50 ring-1 ring-white/10 backdrop-blur-xl`}
                    onPointerDown={onToolsPointerDown}
                    onPointerMove={onToolsPointerMove}
                    onPointerUp={onToolsPointerUp}
                    onPointerCancel={onToolsPointerCancel}
                  >
                    <div
                      className="mb-2 flex touch-none select-none cursor-move items-center justify-between gap-2"
                      title="Drag the keyboard to move it"
                    >
                      <span className="inline-flex items-center text-[12px] font-medium tracking-wide text-white/90">
                        <GripVertical
                          className="mr-1 inline-block align-middle text-white/45"
                          size={14}
                        />
                        {mobileKeyboardCompact
                          ? "Compact keyboard"
                          : "Remote keyboard"}
                      </span>
                      <div className="flex gap-1">
                        <button
                          type="button"
                          className="rounded-lg bg-white/5 px-2.5 py-1 text-[11px] font-medium ring-1 ring-inset ring-white/10 outline-none motion-safe:transition hover:bg-white/15 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95"
                          onClick={() =>
                            setMobileKeyboardCompact((current) => !current)
                          }
                        >
                          {mobileKeyboardCompact ? "Expand" : "Compact"}
                        </button>
                      </div>
                    </div>
                    <div
                      className={`${mobileKeyboardCompact ? "inline-flex max-w-[calc(100vw-1rem)] gap-y-1 flex-col items-center" : "w-full space-y-1 overflow-x-auto pb-1"}`}
                      aria-label={
                        mobileKeyboardCompact
                          ? "Compact full keyboard"
                          : "On-screen keyboard"
                      }
                    >
                      {MOBILE_KEY_ROWS.map((row, rowIndex) => (
                        <div
                          key={rowIndex}
                          className={`flex gap-1 ${mobileKeyboardCompact ? "w-full justify-center" : "min-w-[34rem]"}`}
                        >
                          {row.map((key) => (
                            <button
                              key={`${key.code}-${key.label}`}
                              type="button"
                              disabled={phase !== "active"}
                              aria-pressed={mobileModifiers.includes(key.code)}
                              className={`touch-manipulation select-none rounded-lg border border-white/10 font-medium shadow-[inset_0_1px_0_rgba(255,255,255,0.08),0_1px_2px_rgba(0,0,0,0.45)] outline-none motion-safe:transition disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95 ${mobileKeyboardCompact ? "min-h-7 w-7 flex-none px-0 text-[9px]" : "min-h-10 min-w-0 flex-1 px-1 text-[11px]"} ${mobileModifiers.includes(key.code) ? "bg-sky-600 shadow-[inset_0_1px_0_rgba(255,255,255,0.2),0_0_12px_rgba(2,132,199,0.45)]" : "bg-white/10 hover:bg-white/20 active:bg-sky-600"} ${heldMobileKeys.includes(key.code) ? "bg-sky-500" : ""}`}
                              style={
                                key.wide
                                  ? {
                                      ...(mobileKeyboardCompact
                                        ? {
                                            width: `${key.code === "Space" ? 96 : Math.max(36, 28 * key.wide)}px`,
                                            flex: "none",
                                          }
                                        : { flexGrow: key.wide }),
                                    }
                                  : undefined
                              }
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
                    {keyboardStatus && (
                      <p
                        className="mb-0 mt-2 px-1 text-[11px] text-white/70"
                        role="status"
                      >
                        {keyboardStatus}
                      </p>
                    )}
                  </div>
                ) : (
                  <div
                    id="remote-desktop-tools-panel"
                    className="flex items-center gap-1 rounded-2xl border border-white/15 bg-slate-950/70 p-1.5 shadow-2xl shadow-black/50 ring-1 ring-white/10 backdrop-blur-xl"
                  >
                    <button
                      type="button"
                      aria-label="Keyboard"
                      aria-expanded={keyboardOpen}
                      aria-controls="remote-desktop-tools-panel"
                      title="Open the on-screen keyboard"
                      className="mobile-remote-keyboard-button flex min-h-9 items-center gap-1.5 rounded-xl px-2.5 text-[11px] font-medium outline-none motion-safe:transition hover:bg-white/15 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95"
                      onClick={toggleMobileKeyboard}
                    >
                      <Keyboard size={14} /> Keyboard
                    </button>
                    <button
                      type="button"
                      aria-label="Paste dashboard clipboard on remote PC"
                      title="Paste the dashboard clipboard on the remote PC"
                      className="flex min-h-9 items-center gap-1.5 rounded-xl px-2.5 text-[11px] font-medium outline-none motion-safe:transition hover:bg-white/15 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95 disabled:cursor-not-allowed disabled:opacity-45 disabled:active:scale-100"
                      disabled={
                        !clipboardEnabled ||
                        clipboardUpdating ||
                        phase !== "active"
                      }
                      onClick={() => void sendDashboardClipboard()}
                    >
                      <Send size={14} /> Paste to PC
                    </button>
                    <button
                      type="button"
                      aria-label="Copy latest remote clipboard"
                      title="Copy the latest remote PC clipboard here"
                      className="flex min-h-9 items-center gap-1.5 rounded-xl px-2.5 text-[11px] font-medium outline-none motion-safe:transition hover:bg-white/15 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-95 disabled:cursor-not-allowed disabled:opacity-45 disabled:active:scale-100"
                      disabled={
                        !clipboardEnabled ||
                        clipboardUpdating ||
                        phase !== "active" ||
                        !clipboardPayload
                      }
                      onClick={() => void copyRemoteClipboard()}
                    >
                      <Copy size={14} /> Copy from PC
                    </button>
                    <button
                      type="button"
                      aria-label="Close remote tools"
                      title="Close remote tools"
                      className="grid h-8 w-8 shrink-0 place-items-center rounded-xl text-base text-white/70 outline-none motion-safe:transition hover:bg-white/15 hover:text-white focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-90"
                      onClick={() => setToolsOpen(false)}
                    >
                      <X size={14} />
                    </button>
                  </div>
                ))}
              <button
                type="button"
                aria-label="Remote tools"
                aria-expanded={toolsOpen}
                aria-controls="remote-desktop-tools-panel"
                title="Drag to move; tap to open or close tools"
                className={`remote-tools-glass-orb group relative grid h-11 w-11 shrink-0 touch-none select-none place-items-center overflow-hidden rounded-full border text-white outline-none backdrop-blur-xl [-webkit-tap-highlight-color:transparent] motion-safe:transition-[transform,box-shadow,background-color,border-color] motion-safe:duration-200 motion-safe:ease-out hover:shadow-[0_14px_34px_-10px_rgba(2,6,23,0.75)] focus-visible:ring-2 focus-visible:ring-sky-300 focus-visible:ring-offset-2 focus-visible:ring-offset-slate-950 motion-safe:hover:scale-105 motion-safe:active:scale-95 ${
                  toolsOpen
                    ? "cursor-grab border-sky-300/50 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(125,211,252,0.45),rgba(14,116,233,0.28)_45%,rgba(2,6,23,0.82)_100%)] shadow-[0_12px_30px_-10px_rgba(14,116,233,0.65)] active:cursor-grabbing"
                    : "cursor-grab border-white/25 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(255,255,255,0.28),rgba(100,116,139,0.32)_45%,rgba(2,6,23,0.78)_100%)] shadow-[0_12px_30px_-10px_rgba(2,6,23,0.8)] hover:border-white/45 active:cursor-grabbing"
                }`}
                onPointerDown={onToolsPointerDown}
                onPointerMove={onToolsPointerMove}
                onPointerUp={onToolsPointerUp}
                onPointerCancel={onToolsPointerCancel}
                onClick={onToolsClick}
              >
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-x-2 top-1 h-1/2 rounded-full bg-gradient-to-b from-white/35 to-transparent blur-[2px]"
                />
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-0 rounded-full shadow-[inset_0_1px_0_rgba(255,255,255,0.35),inset_0_-8px_16px_rgba(2,6,23,0.45)]"
                />
                <MoreHorizontal
                  size={20}
                  strokeWidth={2.4}
                  aria-hidden="true"
                  className={`relative drop-shadow-[0_1px_2px_rgba(2,6,23,0.8)] motion-safe:transition-transform motion-safe:duration-300 motion-safe:ease-out ${
                    toolsOpen ? "rotate-90" : "group-hover:scale-110"
                  }`}
                />
              </button>
            </div>
          </div>
        ) : (
          <div className="grid h-full place-items-center bg-[radial-gradient(90%_90%_at_50%_0%,#1e293b_0%,#020617_60%,#000000_100%)] px-4 py-8 text-white">
            <div className="w-full max-w-sm rounded-3xl border border-white/10 bg-white/[0.04] px-8 py-10 text-center shadow-2xl shadow-black/40 ring-1 ring-white/5 backdrop-blur">
              <Monitor
                className={`mx-auto mb-4 text-sky-300/80 ${phase === "starting" ? "motion-safe:animate-pulse" : ""}`}
                size={42}
              />
              <h3 className="mb-2 text-lg font-semibold tracking-tight">
                {phase === "starting"
                  ? "Starting remote access"
                  : "Ready to connect"}
              </h3>
              <p className="mb-6 text-[13px] leading-relaxed text-slate-400">
                {phase === "starting"
                  ? "Waiting for the computer to respond."
                  : "Start a session to access this computer."}
              </p>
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
      </div>
      {session && (
        <p className="mb-0 mt-2.5 max-w-prose text-[11px] leading-relaxed text-[var(--color-muted)]">
          Use the screen to interact. On touchscreens, use two fingers to scroll
          or tap with two fingers for right-click.
        </p>
      )}
      {inputError && (
        <p
          className="mb-0 mt-2.5 w-fit rounded-lg bg-amber-50 px-3 py-2 text-[12px] text-amber-800 ring-1 ring-inset ring-amber-600/20 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-400/25"
          role="status"
        >
          {inputError}
        </p>
      )}
      {error && (
        <p
          className="mb-0 mt-2.5 w-fit rounded-lg bg-red-50 px-3 py-2 text-[12px] text-red-700 ring-1 ring-inset ring-red-600/20 dark:bg-red-500/10 dark:text-red-300 dark:ring-red-400/25"
          role="alert"
        >
          {error}
        </p>
      )}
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
