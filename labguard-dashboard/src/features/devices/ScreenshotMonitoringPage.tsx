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
    <article className="group overflow-hidden rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] shadow-sm motion-safe:transition-all motion-safe:duration-300 motion-safe:hover:-translate-y-1 hover:shadow-lg">
      <div className="relative aspect-video overflow-hidden bg-[var(--color-surface-subtle)]">
        {imageUrl ? <a className="block h-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)]" href={imageUrl} target="_blank" rel="noreferrer"><img className="h-full w-full object-contain motion-safe:transition-transform motion-safe:duration-500 motion-safe:group-hover:scale-[1.03]" src={imageUrl} alt={`Screen capture from ${capture.device_name}`} /></a>
          : <div className="grid h-full place-items-center text-[var(--color-muted)]"><span className="grid h-14 w-14 place-items-center rounded-2xl bg-[var(--color-surface)] shadow-sm ring-1 ring-[var(--color-border)]" aria-hidden="true"><Image size={24} /></span></div>}
      </div>
      <div className="space-y-2.5 p-4">
        <div className="flex items-center justify-between gap-2"><strong className="truncate text-[12px] font-semibold tracking-tight text-[var(--color-foreground)]">{capture.device_name}</strong><StatusBadge value={capture.status} /></div>
        <p className="m-0 text-[12px] leading-relaxed text-[var(--color-muted)]">
          {capture.captured_at ? `Captured ${new Date(capture.captured_at).toLocaleString()}` : `Requested ${new Date(capture.created_at).toLocaleString()}`}
          {capture.status === "READY" && ` · Expires ${new Date(capture.expires_at).toLocaleString()}`}
          {capture.error_code && ` · ${screenshotError(capture.error_code)}`}
        </p>
        <Button className="min-h-8 border-red-200 px-2.5 text-[12px] text-red-700 shadow-sm motion-safe:transition-colors hover:bg-red-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950" disabled={deleting} onClick={() => {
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
    return <><PageHeader eyebrow="MONITORING" title="Screenshot Monitoring" /><Panel><p className="m-0 text-[13px] leading-relaxed text-[var(--color-muted)]">LAB_ADMIN access is required to request or view captures.</p></Panel></>;
  }
  return <>
    <PageHeader eyebrow="MONITORING" title="Screenshot Monitoring" description="Review and delete captures requested from individual device dashboards. Captures are kept for 24 hours." />
    {captures.isError && <QueryError error={captures.error} />}
    <Panel>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2"><h2 className="m-0 text-sm font-bold tracking-tight text-[var(--color-foreground)]">Recent captures</h2><span className="rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">Auto-delete after 24 hours</span></div>
      {captures.isLoading ? <Skeleton rows={4} /> : captures.data?.length ?
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">{captures.data.map((capture) => <CaptureCard key={capture.id} capture={capture} deleting={remove.isPending} onDelete={() => remove.mutate(capture.id)} />)}</div>
        : <Empty title="No screenshots captured" detail="Request a capture from a device's Screenshots tab." />}
    </Panel>
  </>;
}

export function DeviceScreenshotPanel({ deviceId, view = "live" }: { deviceId: string; view?: "live" | "captures" }) {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const allowed = admin?.role === "LAB_ADMIN" || admin?.role === "SUPER_ADMIN";
  const [transport, setTransport] = useState<"mjpeg" | "webrtc">("webrtc");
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
  if (!allowed) return <Panel><p className="m-0 p-2 text-[13px] leading-relaxed text-[var(--color-muted)]">Screenshot capture requires lab-admin access.</p></Panel>;
  if (view === "captures") return <div className="grid gap-4">
    <Panel>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="m-0 flex items-center gap-2 text-sm font-bold tracking-tight text-[var(--color-foreground)]"><span className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true"><Camera size={15} /></span> Screen captures</h2>
          <p className="mb-0 mt-1.5 text-[13px] leading-relaxed text-[var(--color-muted)]">Save a still image from this computer. Captures are kept for 24 hours.</p>
        </div>
        <Button disabled={request.isPending} onClick={() => request.mutate()}><Camera size={14} /> {request.isPending ? "Capturing…" : "Capture screen"}</Button>
      </div>
      {request.isError && <p className="mb-0 mt-3 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-[13px] leading-relaxed text-red-700 shadow-sm dark:border-red-900 dark:bg-red-950 dark:text-red-300" role="alert">{request.error.message}</p>}
    </Panel>
    {captures.isError && <QueryError error={captures.error} />}
    <Panel>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2"><h2 className="m-0 text-sm font-bold tracking-tight text-[var(--color-foreground)]">Recent captures</h2><span className="rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">Auto-delete after 24 hours</span></div>
      {captures.isLoading ? <Skeleton rows={3} /> : captures.data?.length ?
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">{captures.data.map((capture) => <CaptureCard key={capture.id} capture={capture} deleting={remove.isPending} onDelete={() => remove.mutate(capture.id)} />)}</div>
        : <Empty title="No captures yet" detail="Capture the screen to save an image here." />}
    </Panel>
  </div>;
  const streamErrorMessage = streamError ?? startStream.error?.message;
  return <div className="grid gap-4">
    <Panel>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="m-0 flex flex-wrap items-center gap-2 text-sm font-bold tracking-tight text-[var(--color-foreground)]"><span className="grid h-8 w-8 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true"><Monitor size={15} /></span> Remote screen <span className="rounded-full bg-[var(--color-primary-soft)] px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide text-[var(--color-primary)] ring-1 ring-[var(--color-border)]">View only</span></h2>
          <p className="mb-0 mt-1.5 text-[13px] leading-relaxed text-[var(--color-muted)]">Watch this computer without controlling it.</p>
        </div>
        {streamId && <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-2 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-[12px] font-semibold text-emerald-800 shadow-sm dark:border-emerald-900 dark:bg-emerald-950 dark:text-emerald-300" role="status"><span className="relative flex h-2 w-2 shrink-0" aria-hidden="true"><span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 motion-safe:animate-ping" /><span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" /></span>{stopStream.isPending ? "Ending preview…" : "Live preview"}</span>
          <Button disabled={stopStream.isPending} onClick={() => stopStream.mutate(streamId)}><Square size={13} /> Stop preview</Button>
        </div>}
      </div>
      {!streamId && <details className="mb-4 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-4 py-3 shadow-sm motion-safe:transition-shadow hover:shadow">
        <summary className="cursor-pointer select-none rounded text-[13px] font-semibold text-[var(--color-foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]">Connection settings</summary>
        <div className="mt-3 flex flex-wrap items-end gap-5">
          <label className="grid gap-1.5 text-[12px] font-semibold text-[var(--color-foreground)]">
            Connection type
            <select className="min-h-10 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-[13px] font-normal shadow-sm motion-safe:transition-colors hover:border-[var(--color-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]" value={transport} disabled={startStream.isPending} onChange={(event) => setTransport(event.target.value === "mjpeg" ? "mjpeg" : "webrtc")}>
              <option value="webrtc">WebRTC (recommended)</option>
              <option value="mjpeg">MJPEG (server relay)</option>
            </select>
          </label>
          <label className="grid gap-1.5 text-[12px] font-semibold text-[var(--color-foreground)]">
            Screen size
            <select className="min-h-10 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-[13px] font-normal shadow-sm motion-safe:transition-colors hover:border-[var(--color-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]" value={resolution} disabled={startStream.isPending} onChange={(event) => setResolution(event.target.value === "1080p" ? "1080p" : "720p")}>
              <option value="720p">Standard</option>
              <option value="1080p">High</option>
            </select>
          </label>
          <label className="grid min-w-48 gap-1.5 text-[12px] font-semibold text-[var(--color-foreground)]">
            Image quality
            <input className="cursor-pointer accent-[var(--color-primary)]" type="range" min={20} max={80} step={5} value={quality} aria-label="Image quality" disabled={startStream.isPending} onChange={(event) => setQuality(Number(event.target.value))} />
            <span className="text-[11px] font-normal text-[var(--color-muted)]">Higher quality may use more data.</span>
          </label>
        </div>
      </details>}
      <div className="aspect-video overflow-hidden rounded-2xl border border-[var(--color-border)] bg-slate-950 shadow-inner ring-1 ring-black/10 dark:ring-white/10">
        {streamId
          ? activeTransport === "mjpeg"
            ? <img className="h-full w-full object-contain" src={devicesApi.screenStreamUrl(deviceId, streamId)} alt="Live computer screen" onError={() => {
                if (imageErrorStreamRef.current === streamId) return;
                imageErrorStreamRef.current = streamId;
                setStreamError("The live screen could not be loaded.");
                stopLivePreview(streamId);
              }} />
            : <video ref={videoRef} className="h-full w-full object-contain" autoPlay muted playsInline aria-label="Live computer screen" />
          : <div className="grid h-full place-items-center px-4 text-center text-white">
              <div>
                <span className="mx-auto mb-4 grid h-16 w-16 place-items-center rounded-2xl bg-white/5 ring-1 ring-white/10" aria-hidden="true"><Monitor className="text-slate-300" size={32} /></span>
                <h3 className="mb-2 text-lg font-semibold tracking-tight">{startStream.isPending ? "Starting preview" : "Ready to connect"}</h3>
                <p className="mx-auto mb-5 max-w-sm text-[13px] leading-relaxed text-slate-400">{startStream.isPending ? "Waiting for the computer to respond." : "Start a session to view this computer's screen."}</p>
                <Button disabled={startStream.isPending} onClick={() => startStream.mutate()}><Monitor size={14} /> {startStream.isPending ? "Starting…" : "Start preview"}</Button>
              </div>
            </div>}
      </div>
      {streamErrorMessage && <p className="mb-0 mt-3 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-[13px] leading-relaxed text-red-700 shadow-sm dark:border-red-900 dark:bg-red-950 dark:text-red-300" role="alert">{streamErrorMessage}</p>}
    </Panel>
  </div>;
}
