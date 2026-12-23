import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import {
  Camera,
  Image,
  Maximize,
  Monitor,
  MoreHorizontal,
  Square,
  Trash2,
} from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Button,
  Empty,
  PageHeader,
  Panel,
  QueryError,
  Skeleton,
  StatusBadge,
} from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { devicesApi } from "./api";
import type { ScreenshotCapture } from "../../lib/types";

const baseUrl = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

function screenshotError(code: string | null): string | null {
  if (!code) return null;
  const messages: Record<string, string> = {
    no_active_session: "No active Windows console session was found.",
    desktop_access_denied:
      "Windows denied access to the desktop or capture runtime.",
    required_windows_privilege_missing:
      "The agent service is missing a required Windows privilege. Reinstall it as LocalSystem.",
    python_runtime_unavailable:
      "The agent's Python runtime could not be started in the desktop session.",
    windows_capture_dependencies_missing:
      "The client is missing a required Windows capture dependency. Rebuild and reinstall it.",
    screenshot_dependency_missing:
      "Pillow is missing from the client environment. Rebuild and reinstall the client dependencies.",
    desktop_capture_failed:
      "Windows could not capture the active desktop. Confirm a user is signed in at the console.",
    screenshot_temp_conflict:
      "A temporary capture file already exists. Retry the request.",
    screenshot_temp_unavailable: "Windows could not write the temporary image.",
    screenshot_output_unavailable:
      "The capture helper did not leave a readable image for the service.",
    capture_timeout: "Screen capture took too long and was stopped.",
    capture_internal_error:
      "The agent encountered an unexpected capture error. Check C:\\ProgramData\\LabGuard\\labguard-agent.log after updating the client.",
  };
  return messages[code] ?? code.replaceAll("_", " ");
}

export function waitForIceGathering(peer: RTCPeerConnection): Promise<void> {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    const cleanup = () => {
      window.clearTimeout(timeout);
      peer.removeEventListener("icegatheringstatechange", onStateChange);
    };
    const onStateChange = () => {
      if (peer.iceGatheringState === "complete") {
        cleanup();
        resolve();
      }
    };
    const timeout = window.setTimeout(() => {
      cleanup();
      reject(new Error("Timed out gathering WebRTC network candidates."));
    }, 15_000);
    peer.addEventListener("icegatheringstatechange", onStateChange);
  });
}

function useImage(capture: ScreenshotCapture) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (capture.status !== "READY") return;
    let current: string | null = null;
    void fetch(`${baseUrl}/api/v1/screenshots/${capture.id}/image`, {
      credentials: "include",
    })
      .then((response) => (response.ok ? response.blob() : Promise.reject()))
      .then((blob) => {
        current = URL.createObjectURL(blob);
        setUrl(current);
      })
      .catch(() => setUrl(null));
    return () => {
      if (current) URL.revokeObjectURL(current);
    };
  }, [capture.id, capture.status]);
  return url;
}

function CaptureCard({
  capture,
  onDelete,
  deleting,
}: {
  capture: ScreenshotCapture;
  onDelete: () => void;
  deleting: boolean;
}) {
  const imageUrl = useImage(capture);
  return (
    <article className="group overflow-hidden rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] shadow-sm motion-safe:transition-all motion-safe:duration-300 motion-safe:hover:-translate-y-1 hover:shadow-lg">
      <div className="relative aspect-video overflow-hidden bg-[var(--color-surface-subtle)]">
        {imageUrl ? (
          <a
            className="block h-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)]"
            href={imageUrl}
            target="_blank"
            rel="noreferrer"
          >
            <img
              className="h-full w-full object-contain motion-safe:transition-transform motion-safe:duration-500 motion-safe:group-hover:scale-[1.03]"
              src={imageUrl}
              alt={`Screen capture from ${capture.device_name}`}
            />
          </a>
        ) : (
          <div className="grid h-full place-items-center text-[var(--color-muted)]">
            <span
              className="grid h-14 w-14 place-items-center rounded-2xl bg-[var(--color-surface)] shadow-sm ring-1 ring-[var(--color-border)]"
              aria-hidden="true"
            >
              <Image size={24} />
            </span>
          </div>
        )}
      </div>
      <div className="space-y-2.5 p-4">
        <div className="flex items-center justify-between gap-2">
          <strong className="truncate text-[12px] font-semibold tracking-tight text-[var(--color-foreground)]">
            {capture.device_name}
          </strong>
          <StatusBadge value={capture.status} />
        </div>
        <p className="m-0 text-[12px] leading-relaxed text-[var(--color-muted)]">
          {capture.captured_at
            ? `Captured ${new Date(capture.captured_at).toLocaleString()}`
            : `Requested ${new Date(capture.created_at).toLocaleString()}`}
          {capture.status === "READY" &&
            ` · Expires ${new Date(capture.expires_at).toLocaleString()}`}
          {capture.error_code && ` · ${screenshotError(capture.error_code)}`}
        </p>
        <Button
          className="min-h-8 border-red-200 px-2.5 text-[12px] text-red-700 shadow-sm motion-safe:transition-colors hover:bg-red-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950"
          disabled={deleting}
          onClick={() => {
            if (
              window.confirm(
                `Permanently delete the screenshot from ${capture.device_name}?`,
              )
            )
              onDelete();
          }}
        >
          <Trash2 size={13} /> Delete capture
        </Button>
      </div>
    </article>
  );
}

export function ScreenshotMonitoringPage() {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const captures = useQuery({
    queryKey: ["screenshots"],
    queryFn: () => devicesApi.screenshots(),
    refetchInterval: (query) =>
      query.state.data?.some((item) => item.status === "PENDING")
        ? 1500
        : 10_000,
  });
  const remove = useMutation({
    mutationFn: devicesApi.deleteScreenshot,
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: ["screenshots"] }),
  });
  if (admin?.role !== "LAB_ADMIN" && admin?.role !== "SUPER_ADMIN") {
    return (
      <>
        <PageHeader eyebrow="MONITORING" title="Screenshot Monitoring" />
        <Panel>
          <p className="m-0 text-[13px] leading-relaxed text-[var(--color-muted)]">
            LAB_ADMIN access is required to request or view captures.
          </p>
        </Panel>
      </>
    );
  }
  return (
    <>
      <PageHeader
        eyebrow="MONITORING"
        title="Screenshot Monitoring"
        description="Review and delete captures requested from individual device dashboards. Captures are kept for 24 hours."
      />
      {captures.isError && <QueryError error={captures.error} />}
      <Panel>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="m-0 text-sm font-bold tracking-tight text-[var(--color-foreground)]">
            Recent captures
          </h2>
          <span className="rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
            Auto-delete after 24 hours
          </span>
        </div>
        {captures.isLoading ? (
          <Skeleton rows={4} />
        ) : captures.data?.length ? (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {captures.data.map((capture) => (
              <CaptureCard
                key={capture.id}
                capture={capture}
                deleting={remove.isPending}
                onDelete={() => remove.mutate(capture.id)}
              />
            ))}
          </div>
        ) : (
          <Empty
            title="No screenshots captured"
            detail="Request a capture from a device's Screenshots tab."
          />
        )}
      </Panel>
    </>
  );
}

export function DeviceScreenshotPanel({
  deviceId,
  view = "live",
}: {
  deviceId: string;
  view?: "live" | "captures";
}) {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const allowed = admin?.role === "LAB_ADMIN" || admin?.role === "SUPER_ADMIN";
  const [transport, setTransport] = useState<"mjpeg" | "webrtc">("webrtc");
  const [activeTransport, setActiveTransport] = useState<"mjpeg" | "webrtc">(
    "mjpeg",
  );
  const [streamId, setStreamId] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [resolution, setResolution] = useState<"720p" | "1080p">("720p");
  const [quality, setQuality] = useState(70);
  const [menuOpen, setMenuOpen] = useState(false);
  const [toolbarPosition, setToolbarPosition] = useState<{
    left: number;
    top: number;
  } | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const streamIdRef = useRef<string | null>(null);
  const imageErrorStreamRef = useRef<string | null>(null);
  const mountedRef = useRef(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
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
  const captures = useQuery({
    queryKey: ["screenshots", deviceId],
    queryFn: () => devicesApi.screenshots(deviceId),
    refetchInterval: (query) =>
      query.state.data?.some((item) => item.status === "PENDING")
        ? 1500
        : 10_000,
    enabled: allowed,
  });
  useEffect(() => {
    if (!allowed) return;
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const activeId = streamIdRef.current;
      streamIdRef.current = null;
      if (activeId) {
        void devicesApi
          .stopScreenStream(deviceId, activeId)
          .catch((error: unknown) => {
            console.error(
              "Could not stop the live screen preview after leaving the device page.",
              error,
            );
          });
      }
    };
  }, [allowed, deviceId]);
  useEffect(() => {
    const updateFullscreen = () =>
      setIsFullscreen(document.fullscreenElement === stageRef.current);
    document.addEventListener("fullscreenchange", updateFullscreen);
    return () =>
      document.removeEventListener("fullscreenchange", updateFullscreen);
  }, []);
  // A stream that ends on its own should not leave the menu open for the next one.
  useEffect(() => {
    if (!streamId) setMenuOpen(false);
  }, [streamId]);
  const startStream = useMutation({
    mutationFn: () =>
      devicesApi.startScreenStream(deviceId, { resolution, quality, transport }),
    onSuccess: (result) => {
      if (!mountedRef.current) {
        void devicesApi
          .stopScreenStream(deviceId, result.stream_id)
          .catch((error: unknown) => {
            console.error(
              "Could not stop a screen preview that started after the page closed.",
              error,
            );
          });
        return;
      }
      streamIdRef.current = result.stream_id;
      imageErrorStreamRef.current = null;
      setActiveTransport(result.transport ?? transport);
      setStreamId(result.stream_id);
      setStreamError(null);
      setMenuOpen(false);
    },
  });
  const stopStream = useMutation({
    mutationFn: (id: string) => devicesApi.stopScreenStream(deviceId, id),
    onSuccess: (_result, stoppedId) => {
      if (streamIdRef.current === stoppedId) streamIdRef.current = null;
      setStreamId((current) => (current === stoppedId ? null : current));
      setMenuOpen(false);
    },
    onError: (error: Error) => setStreamError(error.message),
  });
  const stopLivePreview = stopStream.mutate;
  const request = useMutation({
    mutationFn: () => devicesApi.requestScreenshot(deviceId),
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: ["screenshots"] }),
  });
  const remove = useMutation({
    mutationFn: devicesApi.deleteScreenshot,
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: ["screenshots"] }),
  });
  useEffect(() => {
    if (!streamId || activeTransport !== "webrtc") {
      if (videoRef.current) videoRef.current.srcObject = null;
      return;
    }
    if (
      typeof RTCPeerConnection === "undefined" ||
      typeof RTCRtpSender === "undefined" ||
      typeof RTCRtpSender.getCapabilities !== "function"
    ) {
      setStreamError("This browser does not support WebRTC screen preview.");
      stopLivePreview(streamId);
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
      setStreamError("This browser does not support H.264 WebRTC video.");
      stopLivePreview(streamId);
      return () => peer.close();
    }
    let stopping = false;
    const stopAfterFailure = (message: string) => {
      if (disposed || stopping) return;
      stopping = true;
      setStreamError(message);
      stopLivePreview(streamId);
    };
    transceiver.setCodecPreferences(h264Codecs);
    peer.ontrack = (event) => {
      event.track.onended = () => {
        stopAfterFailure("The device stopped sending its screen video.");
      };
      if (videoRef.current) {
        videoRef.current.srcObject =
          event.streams[0] ?? new MediaStream([event.track]);
      }
    };
    peer.onconnectionstatechange = () => {
      if (peer.connectionState === "failed" && !disposed) {
        stopAfterFailure("The WebRTC screen connection failed.");
      }
    };
    const connect = async () => {
      const offer = await peer.createOffer();
      await peer.setLocalDescription(offer);
      await waitForIceGathering(peer);
      if (!peer.localDescription)
        throw new Error("The browser did not create a WebRTC offer.");
      const answer = await devicesApi.negotiateScreenStream(
        deviceId,
        streamId,
        {
          type: "offer",
          sdp: peer.localDescription.sdp,
        },
      );
      if (!disposed) await peer.setRemoteDescription(answer);
    };
    void connect().catch((error: unknown) => {
      if (disposed) return;
      stopAfterFailure(
        error instanceof Error
          ? error.message
          : "Could not establish the WebRTC screen connection.",
      );
    });
    return () => {
      disposed = true;
      peer.close();
      if (videoRef.current) videoRef.current.srcObject = null;
    };
  }, [activeTransport, deviceId, stopLivePreview, streamId]);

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
    setMenuOpen((open) => !open);
  };

  // Keep a dragged orb inside the stage when it resizes/fullscreens or the menu opens.
  useEffect(() => {
    if (!toolbarPosition) return;
    const onResize = () =>
      setToolbarPosition((position) =>
        position
          ? clampToolbarPosition(position.left, position.top)
          : position,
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
  }, [menuOpen]);

  const toggleFullscreen = async () => {
    const stage = stageRef.current;
    if (!stage) return;
    try {
      if (document.fullscreenElement === stage) {
        await document.exitFullscreen();
      } else {
        await stage.requestFullscreen();
      }
    } catch (fullscreenError) {
      setStreamError(
        fullscreenError instanceof Error
          ? fullscreenError.message
          : "Could not enter full screen.",
      );
    }
  };

  if (!allowed)
    return (
      <Panel>
        <p className="m-0 p-2 text-[13px] leading-relaxed text-[var(--color-muted)]">
          Screenshot capture requires lab-admin access.
        </p>
      </Panel>
    );
  if (view === "captures")
    return (
      <div className="grid gap-4">
        <Panel>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="m-0 flex items-center gap-2 text-sm font-bold tracking-tight text-[var(--color-foreground)]">
                <span
                  className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                  aria-hidden="true"
                >
                  <Camera size={15} />
                </span>{" "}
                Screen captures
              </h2>
              <p className="mb-0 mt-1.5 text-[13px] leading-relaxed text-[var(--color-muted)]">
                Save a still image from this computer. Captures are kept for 24
                hours.
              </p>
            </div>
            <Button
              disabled={request.isPending}
              onClick={() => request.mutate()}
            >
              <Camera size={14} />{" "}
              {request.isPending ? "Capturing…" : "Capture screen"}
            </Button>
          </div>
          {request.isError && (
            <p
              className="mb-0 mt-3 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-[13px] leading-relaxed text-red-700 shadow-sm dark:border-red-900 dark:bg-red-950 dark:text-red-300"
              role="alert"
            >
              {request.error.message}
            </p>
          )}
        </Panel>
        {captures.isError && <QueryError error={captures.error} />}
        <Panel>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <h2 className="m-0 text-sm font-bold tracking-tight text-[var(--color-foreground)]">
              Recent captures
            </h2>
            <span className="rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
              Auto-delete after 24 hours
            </span>
          </div>
          {captures.isLoading ? (
            <Skeleton rows={3} />
          ) : captures.data?.length ? (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {captures.data.map((capture) => (
                <CaptureCard
                  key={capture.id}
                  capture={capture}
                  deleting={remove.isPending}
                  onDelete={() => remove.mutate(capture.id)}
                />
              ))}
            </div>
          ) : (
            <Empty
              title="No captures yet"
              detail="Capture the screen to save an image here."
            />
          )}
        </Panel>
      </div>
    );

  const streamErrorMessage = streamError ?? startStream.error?.message;
  const settingsLocked = startStream.isPending;
  const orbStatusClass = stopStream.isPending
    ? "border-amber-300/50 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(251,191,36,0.45),rgba(217,119,6,0.28)_45%,rgba(2,6,23,0.82)_100%)] shadow-[0_12px_30px_-10px_rgba(245,158,11,0.65)] motion-safe:animate-pulse"
    : "border-emerald-300/50 bg-[radial-gradient(120%_120%_at_30%_20%,rgba(52,211,153,0.45),rgba(5,150,105,0.28)_45%,rgba(2,6,23,0.82)_100%)] shadow-[0_12px_30px_-10px_rgba(16,185,129,0.65)]";

  return (
    <div className="grid gap-4">
      <Panel>
        <div className="mb-4">
          <h2 className="m-0 flex flex-wrap items-center gap-2 text-sm font-bold tracking-tight text-[var(--color-foreground)]">
            <span
              className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
              aria-hidden="true"
            >
              <Monitor size={15} />
            </span>{" "}
            Remote screen{" "}
            <span className="rounded-full bg-[var(--color-primary-soft)] px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide text-[var(--color-primary)] ring-1 ring-[var(--color-border)]">
              View only
            </span>
          </h2>
        </div>
        <div
          ref={stageRef}
          className={`relative aspect-video overflow-hidden [container-type:size] overscroll-contain rounded-2xl border border-black/30 bg-[radial-gradient(120%_120%_at_50%_0%,#1e293b_0%,#020617_55%,#000000_100%)] shadow-[0_24px_60px_-24px_rgba(2,6,23,0.55)] ring-1 ring-black/20 dark:border-white/10 dark:ring-white/10 ${isFullscreen ? "h-screen w-screen aspect-auto rounded-none border-0 shadow-none ring-0 dark:ring-0" : ""}`}
        >
          {streamId ? (
            activeTransport === "mjpeg" ? (
              <img
                className="h-full w-full select-none object-contain"
                src={devicesApi.screenStreamUrl(deviceId, streamId)}
                alt="Live computer screen"
                draggable={false}
                onError={() => {
                  if (imageErrorStreamRef.current === streamId) return;
                  imageErrorStreamRef.current = streamId;
                  setStreamError("The live screen could not be loaded.");
                  stopLivePreview(streamId);
                }}
              />
            ) : (
              <video
                ref={videoRef}
                className="h-full w-full select-none object-contain"
                autoPlay
                muted
                playsInline
                aria-label="Live computer screen"
              />
            )
          ) : (
            <div className="relative flex h-full overflow-y-auto overscroll-contain px-4 py-4 text-white">
              <div className="m-auto w-full max-w-md rounded-3xl border border-white/10 bg-white/[0.04] px-6 py-6 text-center shadow-2xl shadow-black/40 ring-1 ring-white/5 backdrop-blur sm:px-8">
                <Monitor
                  className={`mx-auto mb-3 text-sky-300/80 ${startStream.isPending ? "motion-safe:animate-pulse" : ""}`}
                  size={36}
                />
                <h3 className="mb-2 text-lg font-semibold tracking-tight">
                  {startStream.isPending
                    ? "Starting preview"
                    : "Ready to connect"}
                </h3>
                <p className="mb-5 text-[13px] leading-relaxed text-slate-400">
                  {startStream.isPending
                    ? "Waiting for the computer to respond."
                    : "Start a session to view this computer's screen."}
                </p>
                <div className="mb-5 grid gap-3 text-left sm:grid-cols-2">
                  <label className="grid gap-1 text-[12px] font-medium text-white/80">
                    Connection type
                    <select
                      className="min-h-9 cursor-pointer rounded-lg border border-white/15 bg-white/10 px-2.5 text-[12px] text-white outline-none motion-safe:transition hover:border-white/30 focus-visible:ring-2 focus-visible:ring-sky-300 disabled:cursor-not-allowed disabled:opacity-45 [&>option]:text-slate-900"
                      value={transport}
                      disabled={settingsLocked}
                      onChange={(event) =>
                        setTransport(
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
                      <span className="font-normal text-white/55">
                        {quality}
                      </span>
                    </span>
                    <input
                      type="range"
                      min={20}
                      max={80}
                      step={5}
                      value={quality}
                      disabled={settingsLocked}
                      className="w-full cursor-pointer accent-sky-400 disabled:cursor-not-allowed disabled:opacity-45"
                      aria-label="Image quality"
                      onChange={(event) =>
                        setQuality(Number(event.target.value))
                      }
                    />
                    <span className="text-[11px] font-normal text-white/45">
                      Higher quality may use more data.
                    </span>
                  </label>
                </div>
                <Button
                  disabled={startStream.isPending}
                  onClick={() => startStream.mutate()}
                >
                  <Monitor size={14} />{" "}
                  {startStream.isPending ? "Starting…" : "Start preview"}
                </Button>
              </div>
            </div>
          )}
          {streamId && (
            <div
              ref={toolbarRef}
              className={`absolute z-20 flex flex-col items-end gap-2 text-white ${toolbarPosition ? "" : "bottom-3 right-3"}`}
              style={
                toolbarPosition
                  ? { left: toolbarPosition.left, top: toolbarPosition.top }
                  : undefined
              }
            >
              {menuOpen && (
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
                      className={`h-2 w-2 shrink-0 rounded-full ${stopStream.isPending ? "bg-amber-400 motion-safe:animate-pulse" : "bg-emerald-400 shadow-[0_0_0_3px_rgba(52,211,153,0.2)]"}`}
                    />
                    {stopStream.isPending
                      ? "Ending preview…"
                      : "Live preview"}
                  </p>
                  <button
                    type="button"
                    className="flex min-h-10 w-full items-center gap-2.5 rounded-xl px-3 text-left text-[13px] font-medium text-white outline-none motion-safe:transition hover:bg-white/10 focus-visible:ring-2 focus-visible:ring-sky-300 active:scale-[0.98]"
                    onClick={() => {
                      setMenuOpen(false);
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
                        {activeTransport === "mjpeg" ? "MJPEG" : "WebRTC"}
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
                      <dd className="m-0 font-medium text-white/90">
                        {quality}
                      </dd>
                    </div>
                  </dl>
                  <p className="mb-0 mt-2 px-1 text-[11px] leading-relaxed text-white/45">
                    Settings apply to the next preview.
                  </p>
                  <button
                    type="button"
                    disabled={stopStream.isPending}
                    className="mt-3 flex min-h-10 w-full items-center justify-center gap-2 rounded-xl bg-red-500/90 px-3 text-[13px] font-semibold text-white outline-none motion-safe:transition hover:bg-red-500 focus-visible:ring-2 focus-visible:ring-red-300 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45"
                    onClick={() => stopStream.mutate(streamId)}
                  >
                    <Square size={13} />{" "}
                    {stopStream.isPending
                      ? "Ending preview…"
                      : "Stop preview"}
                  </button>
                </div>
              )}
              <button
                type="button"
                aria-label="Preview tools"
                aria-expanded={menuOpen}
                title="Tap for tools · drag to move · double-click to reset"
                className={`relative grid h-11 w-11 shrink-0 cursor-grab touch-none select-none place-items-center overflow-hidden rounded-full border text-white outline-none backdrop-blur-xl [-webkit-tap-highlight-color:transparent] motion-safe:transition-[transform,box-shadow,background-color,border-color] motion-safe:duration-200 motion-safe:ease-out hover:shadow-[0_14px_34px_-10px_rgba(2,6,23,0.75)] focus-visible:ring-2 focus-visible:ring-sky-300 focus-visible:ring-offset-2 focus-visible:ring-offset-slate-950 motion-safe:hover:scale-105 motion-safe:active:scale-95 active:cursor-grabbing ${orbStatusClass}`}
                onPointerDown={onToolbarOrbPointerDown}
                onPointerMove={onToolbarOrbPointerMove}
                onPointerUp={onToolbarOrbPointerUp}
                onPointerCancel={onToolbarOrbPointerUp}
                onClick={onToolbarOrbClick}
                onDoubleClick={() => setToolbarPosition(null)}
              >
                <MoreHorizontal
                  size={20}
                  className={`motion-safe:transition-transform duration-500 ${menuOpen ? "rotate-90" : ""}`}
                />
              </button>
            </div>
          )}
          {streamErrorMessage && (
            <div
              className="pointer-events-none absolute bottom-3 left-3 z-10 max-w-[min(24rem,calc(100%-5rem))] rounded-xl border border-red-300/30 bg-slate-950/85 px-3 py-2 text-[12px] leading-relaxed text-red-200 shadow-xl backdrop-blur-md"
              role="alert"
            >
              {streamErrorMessage}
            </div>
          )}
        </div>
      </Panel>
    </div>
  );
}
