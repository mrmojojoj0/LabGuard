import { useEffect, useRef, useState } from "react";
import { Camera, Image, Monitor, Square, Trash2 } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Empty, PageHeader, Panel, QueryError, Skeleton, StatusBadge } from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { devicesApi } from "./api";
import type { ScreenshotCapture } from "../../lib/types";

const baseUrl = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

function screenshotError(code: string | null): string | null {
  if (!code) return null;
  const messages: Record<string, string> = {
    no_active_session: "No active Windows console session was found.",
    desktop_access_denied: "Windows denied access to the desktop or capture runtime.",
    required_windows_privilege_missing: "The agent service is missing a required Windows privilege. Reinstall it as LocalSystem.",
    python_runtime_unavailable: "The agent's Python runtime could not be started in the desktop session.",
    windows_capture_dependencies_missing: "The client is missing a required Windows capture dependency. Rebuild and reinstall it.",
    screenshot_dependency_missing: "Pillow is missing from the client environment. Rebuild and reinstall the client dependencies.",
    desktop_capture_failed: "Windows could not capture the active desktop. Confirm a user is signed in at the console.",
    screenshot_temp_conflict: "A temporary capture file already exists. Retry the request.",
    screenshot_temp_unavailable: "Windows could not write the temporary image.",
    screenshot_output_unavailable: "The capture helper did not leave a readable image for the service.",
    capture_timeout: "Screen capture took too long and was stopped.",
    capture_internal_error: "The agent encountered an unexpected capture error. Check C:\\ProgramData\\LabGuard\\labguard-agent.log after updating the client.",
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
    void fetch(`${baseUrl}/api/v1/screenshots/${capture.id}/image`, { credentials: "include" })
      .then((response) => response.ok ? response.blob() : Promise.reject())
      .then((blob) => {
        current = URL.createObjectURL(blob);
        setUrl(current);
      }).catch(() => setUrl(null));
    return () => { if (current) URL.revokeObjectURL(current); };
  }, [capture.id, capture.status]);
  return url;
}

function CaptureCard({ capture, onDelete, deleting }: { capture: ScreenshotCapture; onDelete: () => void; deleting: boolean }) {
  const imageUrl = useImage(capture);
  return (
    <article className="overflow-hidden rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)]">
      <div className="aspect-video bg-[var(--color-surface-subtle)]">
        {imageUrl ? <a href={imageUrl} target="_blank" rel="noreferrer"><img className="h-full w-full object-contain" src={imageUrl} alt={`Screen capture from ${capture.device_name}`} /></a>
          : <div className="grid h-full place-items-center text-[var(--color-muted)]"><Image size={28} /></div>}
      </div>
      <div className="space-y-2 p-3">
        <div className="flex items-center justify-between gap-2"><strong className="truncate text-[11px]">{capture.device_name}</strong><StatusBadge value={capture.status} /></div>
        <p className="m-0 text-[12px] leading-relaxed text-[var(--color-muted)]">
          {capture.captured_at ? `Captured ${new Date(capture.captured_at).toLocaleString()}` : `Requested ${new Date(capture.created_at).toLocaleString()}`}
          {capture.status === "READY" && ` · Expires ${new Date(capture.expires_at).toLocaleString()}`}
          {capture.error_code && ` · ${screenshotError(capture.error_code)}`}
        </p>
        <Button className="min-h-8 border-red-200 px-2 text-[12px] text-red-700 dark:border-red-900 dark:text-red-300" disabled={deleting} onClick={() => {
          if (window.confirm(`Permanently delete the screenshot from ${capture.device_name}?`)) onDelete();
        }}><Trash2 size={13} /> Delete capture</Button>
      </div>
    </article>
  );
}

export function ScreenshotMonitoringPage() {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const captures = useQuery({ queryKey: ["screenshots"], queryFn: () => devicesApi.screenshots(),
    refetchInterval: (query) => query.state.data?.some((item) => item.status === "PENDING") ? 1500 : 10_000 });
  const remove = useMutation({ mutationFn: devicesApi.deleteScreenshot,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["screenshots"] }) });
  if (admin?.role !== "LAB_ADMIN" && admin?.role !== "SUPER_ADMIN") {
    return <><PageHeader eyebrow="MONITORING" title="Screenshot Monitoring" /><Panel><p className="m-0 text-xs text-[var(--color-muted)]">LAB_ADMIN access is required to request or view captures.</p></Panel></>;
  }
  return <>
    <PageHeader eyebrow="MONITORING" title="Screenshot Monitoring" description="Review and delete captures requested from individual device dashboards. Captures are kept for 24 hours." />
    {captures.isError && <QueryError error={captures.error} />}
    <Panel>
      <div className="mb-4 flex items-center justify-between"><h2 className="m-0 text-[13px] font-bold">Recent captures</h2><span className="text-[12px] text-[var(--color-muted)]">Auto-delete after 24 hours</span></div>
      {captures.isLoading ? <Skeleton rows={4} /> : captures.data?.length ?
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{captures.data.map((capture) => <CaptureCard key={capture.id} capture={capture} deleting={remove.isPending} onDelete={() => remove.mutate(capture.id)} />)}</div>
        : <Empty title="No screenshots captured" detail="Request a capture from a device's Screenshots tab." />}
    </Panel>
  </>;
}

export function DeviceScreenshotPanel({ deviceId }: { deviceId: string }) {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const allowed = admin?.role === "LAB_ADMIN" || admin?.role === "SUPER_ADMIN";
  const [transport, setTransport] = useState<"mjpeg" | "webrtc">("mjpeg");
  const [activeTransport, setActiveTransport] = useState<"mjpeg" | "webrtc">("mjpeg");
  const [streamId, setStreamId] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [resolution, setResolution] = useState<"720p" | "1080p">("720p");
  const [quality, setQuality] = useState(70);
  const streamIdRef = useRef<string | null>(null);
  const imageErrorStreamRef = useRef<string | null>(null);
  const mountedRef = useRef(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const captures = useQuery({ queryKey: ["screenshots", deviceId], queryFn: () => devicesApi.screenshots(deviceId),
    refetchInterval: (query) => query.state.data?.some((item) => item.status === "PENDING") ? 1500 : 10_000,
    enabled: allowed });
  useEffect(() => {
    if (!allowed) return;
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const activeId = streamIdRef.current;
      streamIdRef.current = null;
      if (activeId) {
        void devicesApi.stopScreenStream(deviceId, activeId).catch((error: unknown) => {
          console.error("Could not stop the live screen preview after leaving the device page.", error);
        });
      }
    };
  }, [allowed, deviceId]);
  const startStream = useMutation({
    mutationFn: () => devicesApi.startScreenStream(deviceId, { resolution, quality, transport }),
    onSuccess: (result) => {
      if (!mountedRef.current) {
        void devicesApi.stopScreenStream(deviceId, result.stream_id).catch((error: unknown) => {
          console.error("Could not stop a screen preview that started after the page closed.", error);
        });
        return;
      }
      streamIdRef.current = result.stream_id;
      imageErrorStreamRef.current = null;
      setActiveTransport(result.transport ?? transport);
      setStreamId(result.stream_id);
      setStreamError(null);
    },
  });
  const stopStream = useMutation({
    mutationFn: (id: string) => devicesApi.stopScreenStream(deviceId, id),
    onSuccess: (_result, stoppedId) => {
      if (streamIdRef.current === stoppedId) streamIdRef.current = null;
      setStreamId((current) => current === stoppedId ? null : current);
    },
    onError: (error: Error) => setStreamError(error.message),
  });
  const stopLivePreview = stopStream.mutate;
  const request = useMutation({ mutationFn: () => devicesApi.requestScreenshot(deviceId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["screenshots"] }) });
  const remove = useMutation({ mutationFn: devicesApi.deleteScreenshot,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["screenshots"] }) });
  useEffect(() => {
    if (!streamId || activeTransport !== "webrtc") {
      if (videoRef.current) videoRef.current.srcObject = null;
      return;
    }
    if (
      typeof RTCPeerConnection === "undefined"
      || typeof RTCRtpSender === "undefined"
      || typeof RTCRtpSender.getCapabilities !== "function"
    ) {
      setStreamError("This browser does not support WebRTC screen preview.");
      stopLivePreview(streamId);
      return;
    }
    let disposed = false;
    const peer = new RTCPeerConnection({ iceServers: [] });
    const transceiver = peer.addTransceiver("video", { direction: "recvonly" });
    const h264Codecs = RTCRtpSender.getCapabilities("video")?.codecs.filter(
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
        videoRef.current.srcObject = event.streams[0] ?? new MediaStream([event.track]);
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
      if (!peer.localDescription) throw new Error("The browser did not create a WebRTC offer.");
      const answer = await devicesApi.negotiateScreenStream(deviceId, streamId, {
        type: "offer",
        sdp: peer.localDescription.sdp,
      });
      if (!disposed) await peer.setRemoteDescription(answer);
    };
    void connect().catch((error: unknown) => {
      if (disposed) return;
      stopAfterFailure(
        error instanceof Error ? error.message : "Could not establish the WebRTC screen connection.",
      );
    });
    return () => {
      disposed = true;
      peer.close();
      if (videoRef.current) videoRef.current.srcObject = null;
    };
  }, [activeTransport, deviceId, stopLivePreview, streamId]);
  if (!allowed) return <Panel><p className="m-0 p-2 text-[12px] text-[var(--color-muted)]">Screenshot capture requires lab-admin access.</p></Panel>;
  const streamErrorMessage = streamError ?? startStream.error?.message;
  return <div className="grid gap-4">
    <Panel>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="m-0 flex items-center gap-2 text-[13px] font-bold"><Monitor size={15} /> Remote Screen <span className="rounded bg-[var(--color-surface-subtle)] px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">View-only</span></h2>
          <p className="mb-0 mt-1 text-[12px] text-[var(--color-muted)]">View-only Remote Screen · target up to 24 FPS · no mouse or keyboard control and no recording. It runs until you stop it or leave this page.</p>
        </div>
        {streamId
          ? <Button className="border-sky-300 text-sky-800" disabled={stopStream.isPending} onClick={() => stopStream.mutate(streamId)}><Square size={13} /> {stopStream.isPending ? "Stopping…" : "Stop Remote Screen"}</Button>
          : <Button className="border-sky-300 text-sky-800" disabled={startStream.isPending || request.isPending} onClick={() => startStream.mutate()}><Monitor size={14} /> {startStream.isPending ? "Starting…" : "Start Remote Screen"}</Button>}
      </div>
      <div className="mb-3 flex flex-wrap items-end gap-5">
        <label className="grid gap-1 text-[12px] font-medium">
          Video transport
          <select
            className="min-h-9 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]"
            value={transport}
            disabled={Boolean(streamId) || startStream.isPending}
            onChange={(event) => setTransport(event.target.value === "webrtc" ? "webrtc" : "mjpeg")}
          >
            <option value="mjpeg">Original MJPEG (consistent quality)</option>
            <option value="webrtc">H.264 WebRTC (lower bandwidth)</option>
          </select>
        </label>
        <label className="grid gap-1 text-[12px] font-medium">
          Resolution
          <select
            className="min-h-9 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px]"
            value={resolution}
            disabled={Boolean(streamId) || startStream.isPending}
            onChange={(event) => setResolution(event.target.value === "1080p" ? "1080p" : "720p")}
          >
            <option value="720p">720p (1280×720)</option>
            <option value="1080p">1080p (1920×1080)</option>
          </select>
        </label>
        <label className="grid min-w-48 gap-1 text-[12px] font-medium">
          <span className="flex items-center justify-between gap-3">Source image quality <output>{quality}</output></span>
          <input
            type="range"
            min={20}
            max={80}
            step={5}
            value={quality}
            aria-label="Source image quality"
            disabled={Boolean(streamId) || startStream.isPending}
            onChange={(event) => setQuality(Number(event.target.value))}
          />
          <span className="text-[11px] font-normal text-[var(--color-muted)]">{transport === "webrtc" ? "Controls source detail before H.264 encoding." : "Controls JPEG frame detail for the original stream."}</span>
        </label>
      </div>
      <p className="mb-3 mt-0 text-[11px] text-[var(--color-muted)]">{transport === "webrtc" ? "H.264 WebRTC is relayed through the server and may adapt to network conditions." : "MJPEG sends each captured JPEG frame directly through the server without an H.264 re-encode."}</p>
      <div className="aspect-video overflow-hidden rounded-lg border border-[var(--color-border)] bg-black">
        {streamId
          ? activeTransport === "mjpeg"
            ? <img
                className="h-full w-full object-contain"
                src={devicesApi.screenStreamUrl(deviceId, streamId)}
                alt="Live client screen preview"
                onError={() => {
                  if (imageErrorStreamRef.current === streamId) return;
                  imageErrorStreamRef.current = streamId;
                  setStreamError("The live screen stream stopped or could not be loaded.");
                  stopLivePreview(streamId);
                }}
              />
            : <video
              ref={videoRef}
              className="h-full w-full object-contain"
              autoPlay
              muted
              playsInline
              aria-label="Live client screen preview"
            />
          : <div className="grid h-full place-items-center px-4 text-center text-[12px] text-white/70"><div><Monitor className="mx-auto mb-2" size={28} /><p className="m-0">{startStream.isPending ? "Connecting to device…" : "Preview is stopped."}</p></div></div>}
      </div>
      <p className="mb-0 mt-2 text-[12px] text-[var(--color-muted)]" role="status">{streamId ? "Preview is active. Actual frame rate depends on device performance and network speed." : "Preview is stopped."}</p>
      {streamErrorMessage && <p className="mb-0 mt-2 text-[12px] text-red-600" role="alert">{streamErrorMessage}</p>}
    </Panel>
    <Panel>
      <div className="flex flex-wrap items-center gap-3">
        <Button disabled={request.isPending || Boolean(streamId) || startStream.isPending} onClick={() => request.mutate()}><Camera size={14} /> {request.isPending ? "Requesting…" : "Capture screen"}</Button>
        <span className="text-[12px] text-[var(--color-muted)]">Requires an online device with an active Windows desktop session.</span>
      </div>
      {request.isError && <p className="mb-0 mt-2 text-[12px] text-red-600">{request.error.message}</p>}
    </Panel>
    {captures.isError && <QueryError error={captures.error} />}
    <Panel>
      <div className="mb-4 flex items-center justify-between"><h2 className="m-0 text-[13px] font-bold">Device captures</h2><span className="text-[12px] text-[var(--color-muted)]">Auto-delete after 24 hours</span></div>
      {captures.isLoading ? <Skeleton rows={3} /> : captures.data?.length ?
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{captures.data.map((capture) => <CaptureCard key={capture.id} capture={capture} deleting={remove.isPending} onDelete={() => remove.mutate(capture.id)} />)}</div>
        : <Empty title="No screenshots captured" detail="Request a screen capture for this device." />}
    </Panel>
  </div>;
}
