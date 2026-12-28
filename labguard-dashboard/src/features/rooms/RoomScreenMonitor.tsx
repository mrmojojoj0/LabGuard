import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { createPortal } from "react-dom";
import {
  AlertCircle,
  Loader2,
  Monitor,
  RefreshCw,
  Square,
} from "lucide-react";
import { Button, Panel, Skeleton } from "../../components/ui";
import { devicesApi } from "../devices/api";
import { waitForIceGathering } from "../devices/ScreenshotMonitoringPage";
import type { Device, DeviceStatus } from "../../lib/types";

export type RoomScreenDevice = {
  device: Device;
  status: DeviceStatus | null;
  coordinate: string;
  row: number;
  column: number;
};

const ROOM_STREAM_SETTINGS = {
  resolution: "720p" as const,
  quality: 20,
  transport: "webrtc" as const,
};
const ZOOM_HOVER_DELAY_MS = 500;
const TOUCH_DOUBLE_TAP_DELAY_MS = 360;
const TOUCH_TAP_DISTANCE_PX = 44;

function deviceLabel(device: Device) {
  return device.assigned_name || device.hostname;
}

function canAutoStart(device: Device, status: DeviceStatus | null) {
  if (!device.enabled || device.enrollment_state !== "APPROVED") return false;
  if (!status) return true;
  return status.agent_state === "ONLINE" || status.agent_state === "DELAYED";
}

function unavailableText(device: Device, status: DeviceStatus | null) {
  if (!device.enabled) return "This device is disabled.";
  if (device.enrollment_state !== "APPROVED") return "This device is waiting for approval.";
  if (status?.agent_state === "OFFLINE" || status?.agent_state === "NEVER_CONNECTED")
    return "This device is offline. A live screen is available when it reconnects.";
  return "This device is not available for live monitoring.";
}

function statusLabel(device: Device, status: DeviceStatus | null) {
  if (!device.enabled) return "Disabled";
  if (device.enrollment_state !== "APPROVED") return "Pending approval";
  if (!status) return "Unknown";
  return status.agent_state === "NEVER_CONNECTED"
    ? "Never connected"
    : status.agent_state.charAt(0) + status.agent_state.slice(1).toLowerCase();
}

function statusTone(device: Device, status: DeviceStatus | null) {
  if (!device.enabled || device.enrollment_state !== "APPROVED")
    return "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
  if (status?.agent_state === "ONLINE")
    return "bg-[var(--color-success-soft)] text-[var(--color-success)]";
  if (status?.agent_state === "DELAYED")
    return "bg-[var(--color-warning-soft)] text-[var(--color-warning)]";
  return "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
}

function TileHeader({
  device,
  status,
  coordinate,
}: {
  device: Device;
  status: DeviceStatus | null;
  coordinate: string;
}) {
  const label = deviceLabel(device);
  return (
    <div className="flex items-center justify-between gap-1.5 border-b border-[var(--color-border)] px-2 py-1.5">
      <div className="min-w-0">
        <strong
          className="block truncate text-[11px] font-bold leading-tight text-[var(--color-foreground)]"
          title={label}
        >
          {label}
        </strong>
        <span className="block font-mono text-[8px] font-medium uppercase tracking-wide text-[var(--color-muted)]">
          {coordinate}
        </span>
      </div>
      <span
        className={`inline-flex shrink-0 items-center gap-1 rounded-full px-1.5 py-0.5 text-[9px] font-semibold ${statusTone(device, status)}`}
      >
        <span className="h-1 w-1 rounded-full bg-current" aria-hidden="true" />
        {statusLabel(device, status)}
      </span>
    </div>
  );
}

function UnavailableTile({ item }: { item: RoomScreenDevice }) {
  const { device, status, coordinate } = item;
  return (
    <article className="overflow-hidden rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] shadow-sm">
      <TileHeader device={device} status={status} coordinate={coordinate} />
      <div className="grid aspect-video place-items-center bg-[var(--color-surface-subtle)] px-4 text-center">
        <div className="grid justify-items-center gap-2 text-[var(--color-muted)]">
          <span
            className="grid h-11 w-11 place-items-center rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)]"
            aria-hidden="true"
          >
            <Monitor size={20} />
          </span>
          <span className="max-w-[250px] text-[12px] leading-relaxed">
            {unavailableText(device, status)}
          </span>
        </div>
      </div>
    </article>
  );
}

function LiveScreenTile({ item }: { item: RoomScreenDevice }) {
  const { device, status, coordinate } = item;
  const deviceId = device.id;
  const [attempt, setAttempt] = useState(0);
  const [streamId, setStreamId] = useState<string | null>(null);
  const [transport, setTransport] = useState<"webrtc" | "mjpeg">("webrtc");
  const [phase, setPhase] = useState<
    "starting" | "live" | "stopping" | "error"
  >("starting");
  const [error, setError] = useState<string | null>(null);
  const [remoteStream, setRemoteStream] = useState<MediaStream | null>(null);
  const [zoomOpen, setZoomOpen] = useState(false);
  const [zoomOpenedByTouch, setZoomOpenedByTouch] = useState(false);
  const streamIdRef = useRef<string | null>(null);
  const remoteStreamRef = useRef<MediaStream | null>(null);
  const imageErrorStreamRef = useRef<string | null>(null);
  const zoomTimerRef = useRef<number | null>(null);
  const touchStartRef = useRef<{ x: number; y: number } | null>(null);
  const lastTouchTapRef = useRef<{ at: number; x: number; y: number } | null>(null);
  const mountedRef = useRef(true);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const zoomVideoRef = useRef<HTMLVideoElement | null>(null);

  const clearZoomTimer = useCallback(() => {
    if (zoomTimerRef.current !== null) {
      window.clearTimeout(zoomTimerRef.current);
      zoomTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearZoomTimer();
    };
  }, [clearZoomTimer]);

  useEffect(() => {
    if (phase !== "live") {
      setZoomOpen(false);
      setZoomOpenedByTouch(false);
    }
  }, [phase]);

  useEffect(() => {
    const video = zoomVideoRef.current;
    if (!zoomOpen || !video || !remoteStream) return;
    video.srcObject = remoteStream;
    return () => {
      video.srcObject = null;
    };
  }, [remoteStream, zoomOpen]);

  useEffect(() => {
    let disposed = false;
    let startTimer: number | undefined;
    streamIdRef.current = null;
    remoteStreamRef.current = null;
    setStreamId(null);
    setRemoteStream(null);
    setZoomOpen(false);
    setZoomOpenedByTouch(false);
    setPhase("starting");
    setError(null);
    // Deferring the request avoids duplicate start calls during StrictMode's
    // development mount/cleanup cycle.
    startTimer = window.setTimeout(() => {
      void (async () => {
        try {
          const result = await devicesApi.startScreenStream(
            deviceId,
            ROOM_STREAM_SETTINGS,
          );
          if (disposed || !mountedRef.current) {
            await devicesApi
              .stopScreenStream(deviceId, result.stream_id)
              .catch(() => undefined);
            return;
          }
          streamIdRef.current = result.stream_id;
          imageErrorStreamRef.current = null;
          setTransport(result.transport ?? ROOM_STREAM_SETTINGS.transport);
          setStreamId(result.stream_id);
          setPhase("live");
        } catch (reason) {
          if (disposed || !mountedRef.current) return;
          setError(
            reason instanceof Error
              ? reason.message
              : "Could not start the live screen.",
          );
          setPhase("error");
        }
      })();
    }, 0);
    return () => {
      disposed = true;
      if (startTimer !== undefined) window.clearTimeout(startTimer);
      const activeId = streamIdRef.current;
      streamIdRef.current = null;
      if (activeId) {
        void devicesApi
          .stopScreenStream(deviceId, activeId)
          .catch((stopError: unknown) => {
            console.error(
              "Could not stop a room monitor screen stream.",
              stopError,
            );
          });
      }
    };
  }, [deviceId, attempt]);

  const failStream = useCallback(
    (message: string) => {
      const activeId = streamIdRef.current;
      streamIdRef.current = null;
      remoteStreamRef.current = null;
      clearZoomTimer();
      setStreamId(null);
      setRemoteStream(null);
      setZoomOpen(false);
      setZoomOpenedByTouch(false);
      setError(message);
      if (!activeId) {
        setPhase("error");
        return;
      }
      setPhase("stopping");
      void devicesApi
        .stopScreenStream(deviceId, activeId)
        .catch((stopError: unknown) => {
          console.error("Could not stop a failed room monitor stream.", stopError);
        })
        .finally(() => {
          if (mountedRef.current) setPhase("error");
        });
    },
    [clearZoomTimer, deviceId],
  );

  useEffect(() => {
    if (!streamId || transport !== "webrtc") {
      if (videoRef.current) videoRef.current.srcObject = null;
      return;
    }
    if (
      typeof RTCPeerConnection === "undefined" ||
      typeof RTCRtpSender === "undefined" ||
      typeof RTCRtpSender.getCapabilities !== "function"
    ) {
      failStream("This browser does not support WebRTC screen preview.");
      return;
    }
    let disposed = false;
    const peer = new RTCPeerConnection({ iceServers: [] });
    const transceiver = peer.addTransceiver("video", {
      direction: "recvonly",
    });
    const h264Codecs =
      RTCRtpSender.getCapabilities("video")?.codecs.filter(
        (codec) => codec.mimeType.toLowerCase() === "video/h264",
      ) ?? [];
    if (!h264Codecs.length) {
      peer.close();
      failStream("This browser does not support H.264 WebRTC video.");
      return;
    }
    transceiver.setCodecPreferences(h264Codecs);
    peer.ontrack = (event) => {
      event.track.onended = () => {
        if (!disposed) failStream("The device stopped sending its screen video.");
      };
      const mediaStream =
        event.streams[0] ?? new MediaStream([event.track]);
      remoteStreamRef.current = mediaStream;
      setRemoteStream(mediaStream);
      if (videoRef.current) {
        videoRef.current.srcObject = mediaStream;
      }
    };
    peer.onconnectionstatechange = () => {
      if (!disposed && peer.connectionState === "failed") {
        failStream("The WebRTC screen connection failed.");
      }
    };
    const connect = async () => {
      const offer = await peer.createOffer();
      await peer.setLocalDescription(offer);
      await waitForIceGathering(peer);
      if (!peer.localDescription)
        throw new Error("The browser did not create a WebRTC offer.");
      const answer = await devicesApi.negotiateScreenStream(deviceId, streamId, {
        type: "offer",
        sdp: peer.localDescription.sdp,
      });
      if (!disposed) await peer.setRemoteDescription(answer);
    };
    void connect().catch((reason: unknown) => {
      if (disposed) return;
      failStream(
        reason instanceof Error
          ? reason.message
          : "Could not establish the WebRTC screen connection.",
      );
    });
    return () => {
      disposed = true;
      remoteStreamRef.current = null;
      peer.close();
      if (videoRef.current) videoRef.current.srcObject = null;
    };
  }, [deviceId, failStream, streamId, transport]);

  const label = deviceLabel(device);
  const handlePointerEnter = (event: ReactPointerEvent<HTMLElement>) => {
    if (event.pointerType === "touch") return;
    if (zoomTimerRef.current !== null) return;
    zoomTimerRef.current = window.setTimeout(() => {
      zoomTimerRef.current = null;
      if (streamIdRef.current) {
        setZoomOpenedByTouch(false);
        setZoomOpen(true);
      }
    }, ZOOM_HOVER_DELAY_MS);
  };
  const handlePointerLeave = (event: ReactPointerEvent<HTMLElement>) => {
    clearZoomTimer();
    if (event.pointerType !== "touch") {
      setZoomOpen(false);
      setZoomOpenedByTouch(false);
    }
  };
  const handleTouchPointerDown = (event: ReactPointerEvent<HTMLElement>) => {
    if (event.pointerType === "touch") {
      touchStartRef.current = { x: event.clientX, y: event.clientY };
    }
  };
  const handleTouchPointerUp = (event: ReactPointerEvent<HTMLElement>) => {
    if (event.pointerType !== "touch") return;
    const start = touchStartRef.current;
    touchStartRef.current = null;
    if (
      !start ||
      Math.hypot(event.clientX - start.x, event.clientY - start.y) > 18 ||
      phase !== "live" ||
      !streamIdRef.current
    ) {
      lastTouchTapRef.current = null;
      return;
    }

    const previous = lastTouchTapRef.current;
    const isDoubleTap =
      previous !== null &&
      event.timeStamp - previous.at <= TOUCH_DOUBLE_TAP_DELAY_MS &&
      Math.hypot(event.clientX - previous.x, event.clientY - previous.y) <=
        TOUCH_TAP_DISTANCE_PX;
    if (isDoubleTap) {
      lastTouchTapRef.current = null;
      clearZoomTimer();
      setZoomOpenedByTouch(true);
      setZoomOpen(true);
      return;
    }
    lastTouchTapRef.current = {
      at: event.timeStamp,
      x: event.clientX,
      y: event.clientY,
    };
  };
  return (
    <>
      <article
        className="overflow-hidden rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] shadow-sm motion-safe:transition-shadow motion-safe:hover:shadow-md"
        onPointerEnter={handlePointerEnter}
        onPointerLeave={handlePointerLeave}
        onPointerDown={handleTouchPointerDown}
        onPointerUp={handleTouchPointerUp}
        onPointerCancel={() => {
          touchStartRef.current = null;
          lastTouchTapRef.current = null;
        }}
        style={{ touchAction: "manipulation" }}
      >
        <TileHeader device={device} status={status} coordinate={coordinate} />
        <div className="relative aspect-video overflow-hidden bg-[radial-gradient(120%_120%_at_50%_0%,#1e293b_0%,#020617_55%,#000000_100%)] text-white">
        {phase === "live" && streamId ? (
          transport === "mjpeg" ? (
            <img
              className="h-full w-full select-none object-contain"
              src={devicesApi.screenStreamUrl(deviceId, streamId)}
              alt={`Live screen from ${label}`}
              draggable={false}
              onError={() => {
                if (imageErrorStreamRef.current === streamId) return;
                imageErrorStreamRef.current = streamId;
                failStream("The live screen could not be loaded.");
              }}
            />
          ) : (
            <video
              ref={videoRef}
              className="h-full w-full select-none object-contain"
              autoPlay
              muted
              playsInline
              aria-label={`Live screen from ${label}`}
            />
          )
        ) : phase === "error" ? (
          <div className="grid h-full place-items-center px-4 text-center">
            <div className="grid max-w-[280px] justify-items-center gap-2">
              <AlertCircle size={24} className="text-red-300" aria-hidden="true" />
              <p className="m-0 text-[12px] leading-relaxed text-red-100" role="alert">
                {error ?? "The live screen could not be started."}
              </p>
              <Button
                className="min-h-9 border-white/20 bg-white/10 px-3 text-[12px] text-white hover:bg-white/20"
                onClick={() => setAttempt((value) => value + 1)}
              >
                <RefreshCw size={13} /> Retry
              </Button>
            </div>
          </div>
        ) : (
          <div className="grid h-full place-items-center px-4 text-center">
            <div className="grid justify-items-center gap-2 text-slate-300">
              <Loader2
                size={24}
                className="motion-safe:animate-spin text-sky-300"
                aria-hidden="true"
              />
              <p className="m-0 text-[12px] font-medium">
                {phase === "stopping"
                  ? "Stopping preview…"
                  : "Starting live view…"}
              </p>
              <p className="m-0 text-[11px] text-slate-400">
                Waiting for the computer to respond.
              </p>
            </div>
          </div>
        )}
        {phase === "live" && streamId && (
          <span className="absolute left-2 top-2 inline-flex items-center gap-1.5 rounded-full bg-slate-950/75 px-2 py-1 text-[10px] font-bold uppercase tracking-wide text-emerald-300 backdrop-blur">
            <span
              className="h-1.5 w-1.5 rounded-full bg-emerald-400 shadow-[0_0_0_3px_rgba(52,211,153,0.2)]"
              aria-hidden="true"
            />
            Live
          </span>
        )}
        </div>
      </article>
      {zoomOpen &&
        streamId &&
        createPortal(
          <div
            className={`room-screen-modal-backdrop fixed inset-0 z-[120] grid place-items-center bg-slate-950/65 p-4 backdrop-blur-sm ${zoomOpenedByTouch ? "pointer-events-auto" : "pointer-events-none"}`}
            role="dialog"
            aria-label={`Enlarged live screen from ${label}`}
            aria-modal={zoomOpenedByTouch}
            onPointerUp={(event) => {
              if (
                zoomOpenedByTouch &&
                event.pointerType === "touch" &&
                event.target === event.currentTarget
              ) {
                setZoomOpen(false);
                setZoomOpenedByTouch(false);
              }
            }}
          >
            <div className="room-screen-modal-pop w-[min(92vw,960px)] overflow-hidden rounded-2xl border border-white/15 bg-slate-950 text-white shadow-2xl">
              <div className="flex items-center justify-between gap-3 border-b border-white/10 px-4 py-2.5">
                <strong className="truncate text-[13px] font-bold">
                  {label}
                </strong>
                <span className="shrink-0 font-mono text-[10px] uppercase tracking-wide text-slate-300">
                  {coordinate}
                </span>
                {zoomOpenedByTouch && (
                  <button
                    type="button"
                    className="min-h-9 shrink-0 rounded-lg border border-white/15 bg-white/10 px-3 text-[12px] font-semibold text-white hover:bg-white/20"
                    onClick={() => {
                      setZoomOpen(false);
                      setZoomOpenedByTouch(false);
                    }}
                  >
                    Close
                  </button>
                )}
              </div>
              <div className="relative aspect-video bg-black">
                {transport === "mjpeg" ? (
                  <img
                    className="h-full w-full select-none object-contain"
                    src={devicesApi.screenStreamUrl(deviceId, streamId)}
                    alt={`Enlarged live screen from ${label}`}
                    draggable={false}
                  />
                ) : (
                  <video
                    ref={zoomVideoRef}
                    className="h-full w-full select-none object-contain"
                    autoPlay
                    muted
                    playsInline
                    aria-label={`Enlarged live screen from ${label}`}
                  />
                )}
              </div>
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}

function RoomScreenTile({ item }: { item: RoomScreenDevice }) {
  if (!canAutoStart(item.device, item.status))
    return <UnavailableTile item={item} />;
  return <LiveScreenTile item={item} />;
}

export function RoomScreenMonitor({
  roomName,
  gridRows,
  gridColumns,
  items,
  statusesLoading,
  onExit,
}: {
  roomName: string;
  gridRows: number;
  gridColumns: number;
  items: RoomScreenDevice[];
  statusesLoading: boolean;
  onExit: () => void;
}) {
  const onlineCount = items.filter((item) =>
    canAutoStart(item.device, item.status),
  ).length;
  const tileBySeat = new Map(
    items.map((item) => [`${item.row}:${item.column}`, item]),
  );
  const seatCount = Math.max(0, gridRows * gridColumns);
  return (
    <div className="grid gap-4">
      <Panel className="overflow-hidden p-0">
        <div className="flex flex-col gap-3 border-b border-[var(--color-border)] p-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
          <div className="flex min-w-0 items-center gap-3">
            <span
              className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
              aria-hidden="true"
            >
              <Monitor size={20} />
            </span>
            <div className="min-w-0">
              <span className="text-[10px] font-bold uppercase tracking-[1.3px] text-[var(--color-muted)]">
                Live room screen monitoring
              </span>
              <h2 className="my-0.5 truncate text-[17px] font-bold tracking-tight text-[var(--color-foreground)]">
                {roomName}
              </h2>
              <p className="m-0 text-[12px] text-[var(--color-muted)]">
                {items.length} device{items.length === 1 ? "" : "s"} ·{" "}
                {gridRows} × {gridColumns} layout
                {statusesLoading
                  ? ""
                  : ` · ${onlineCount} available for live view`}
              </p>
            </div>
          </div>
          <Button
            className="min-h-10 shrink-0 border-red-200 bg-red-50 text-red-700 hover:bg-red-100 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300 dark:hover:bg-red-950/60"
            onClick={onExit}
          >
            <Square size={13} /> Stop monitoring
          </Button>
        </div>
        <div className="bg-[var(--color-surface-subtle)] px-4 py-3 text-[12px] leading-relaxed text-[var(--color-muted)]">
          View-only live screens start automatically for online devices in this
          room. Leaving this view stops every stream.
        </div>
      </Panel>

      {!items.length ? (
        <Panel>
          <div className="grid min-h-[220px] place-items-center text-center">
            <div>
              <strong className="block text-sm font-bold text-[var(--color-foreground)]">
                No devices assigned to this room
              </strong>
              <p className="mb-0 mt-1 text-[12px] text-[var(--color-muted)]">
                Add computers to the floor plan before starting screen monitoring.
              </p>
            </div>
          </div>
        </Panel>
      ) : statusesLoading ? (
        <Panel className="p-3.5">
          <Skeleton rows={5} />
        </Panel>
      ) : (
        <div className="overflow-x-auto pb-1">
          <div
            className="grid w-full gap-2"
            style={{
              gridTemplateColumns: `repeat(${gridColumns}, minmax(clamp(128px, 20vw, 160px), 1fr))`,
              minWidth: `max(100%, calc(${Math.max(1, gridColumns)} * clamp(128px, 20vw, 160px) + ${Math.max(0, gridColumns - 1) * 8}px))`,
            }}
          >
            {Array.from({ length: seatCount }, (_, index) => {
              const row = Math.floor(index / gridColumns);
              const column = index % gridColumns;
              const item = tileBySeat.get(`${row}:${column}`);
              if (!item) {
                return (
                  <div
                    key={`seat-${row}-${column}`}
                    className="min-h-[88px] rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface)]/40"
                    aria-hidden="true"
                  />
                );
              }
              return (
                <div key={item.device.id} className="min-w-0">
                  <RoomScreenTile item={item} />
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
