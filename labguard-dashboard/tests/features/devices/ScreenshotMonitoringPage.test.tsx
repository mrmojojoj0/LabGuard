import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceScreenshotPanel } from "../../../src/features/devices/ScreenshotMonitoringPage";

const mocks = vi.hoisted(() => ({
  screenshots: vi.fn(),
  requestScreenshot: vi.fn(),
  screenshotImage: vi.fn(),
  deleteScreenshot: vi.fn(),
  startScreenStream: vi.fn(),
  screenStreamUrl: vi.fn(),
  negotiateScreenStream: vi.fn(),
  stopScreenStream: vi.fn(),
}));

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: {
    screenshots: mocks.screenshots,
    requestScreenshot: mocks.requestScreenshot,
    screenshotImage: mocks.screenshotImage,
    deleteScreenshot: mocks.deleteScreenshot,
    startScreenStream: mocks.startScreenStream,
    screenStreamUrl: mocks.screenStreamUrl,
    negotiateScreenStream: mocks.negotiateScreenStream,
    stopScreenStream: mocks.stopScreenStream,
  },
}));
vi.mock("../../../src/features/auth/AuthProvider", () => ({
  useAuth: () => ({ admin: { role: "LAB_ADMIN" } }),
}));

const capture = {
  id: "capture-1",
  device_id: "device-1",
  device_name: "Lab PC 01",
  status: "READY" as const,
  error_code: null,
  image_size_bytes: 128,
  created_at: "2026-01-01T00:00:00Z",
  captured_at: "2026-01-01T00:00:01Z",
  expires_at: "2026-01-02T00:00:00Z",
  sha256: null,
};

class MockPeerConnection {
  iceGatheringState = "complete";
  connectionState = "new";
  localDescription: { type: string; sdp: string } | null = null;
  ontrack: ((event: { streams: MediaStream[]; track: MediaStreamTrack }) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;

  addTransceiver() {
    return { setCodecPreferences: vi.fn() };
  }

  async createOffer() {
    return { type: "offer", sdp: "test-offer" };
  }

  async setLocalDescription(description: { type: string; sdp: string }) {
    this.localDescription = description;
  }

  async setRemoteDescription() {}
  addEventListener() {}
  removeEventListener() {}
  close() {
    this.connectionState = "closed";
  }
}

beforeEach(() => {
  vi.stubGlobal("RTCPeerConnection", MockPeerConnection);
  vi.stubGlobal("RTCRtpSender", {
    getCapabilities: () => ({ codecs: [{ mimeType: "video/H264" }] }),
  });
  mocks.screenshots.mockResolvedValue([]);
  mocks.requestScreenshot.mockResolvedValue(capture);
  mocks.screenshotImage.mockResolvedValue(new Blob(["image"]));
  mocks.deleteScreenshot.mockResolvedValue(undefined);
  mocks.startScreenStream.mockResolvedValue({
    stream_id: "stream-1",
    target_fps: 24,
    recorded: false,
    transport: "webrtc",
  });
  mocks.screenStreamUrl.mockReturnValue("/api/v1/devices/device-1/screen-stream/stream-1");
  mocks.negotiateScreenStream.mockResolvedValue({ type: "answer", sdp: "test-answer" });
  mocks.stopScreenStream.mockResolvedValue(undefined);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("device live screen preview", () => {
  it("starts and stops a live-only stream on request", async () => {
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={new QueryClient({
        defaultOptions: { queries: { retry: false } },
      })}>
        <DeviceScreenshotPanel deviceId="device-1" />
      </QueryClientProvider>,
    );

    expect(
      (screen.getByRole("slider", { name: "Source image quality" }) as HTMLInputElement).value,
    ).toBe("70");
    await user.selectOptions(screen.getByLabelText("Video transport"), "webrtc");
    await user.selectOptions(screen.getByLabelText("Resolution"), "1080p");
    fireEvent.change(screen.getByRole("slider", { name: "Source image quality" }), {
      target: { value: "65" },
    });
    await user.click(screen.getByRole("button", { name: "Start Remote Screen" }));

    expect(await screen.findByLabelText("Live client screen preview")).toBeTruthy();
    expect(mocks.startScreenStream).toHaveBeenCalledWith("device-1", {
      resolution: "1080p",
      quality: 65,
      transport: "webrtc",
    });
    await waitFor(() => expect(mocks.negotiateScreenStream).toHaveBeenCalledWith(
      "device-1",
      "stream-1",
      { type: "offer", sdp: "test-offer" },
    ));

    await user.click(screen.getByRole("button", { name: "Stop Remote Screen" }));
    expect(await screen.findByRole("button", { name: "Start Remote Screen" })).toBeTruthy();
    await waitFor(() => expect(mocks.stopScreenStream).toHaveBeenCalledWith("device-1", "stream-1"));
  });

  it("uses the original MJPEG stream by default without WebRTC negotiation", async () => {
    const user = userEvent.setup();
    mocks.startScreenStream.mockResolvedValue({
      stream_id: "stream-1",
      target_fps: 24,
      recorded: false,
      transport: "mjpeg",
    });
    render(
      <QueryClientProvider client={new QueryClient({
        defaultOptions: { queries: { retry: false } },
      })}>
        <DeviceScreenshotPanel deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Start Remote Screen" }));

    expect(await screen.findByRole("img", { name: "Live client screen preview" })).toBeTruthy();
    expect(mocks.startScreenStream).toHaveBeenCalledWith("device-1", {
      resolution: "720p",
      quality: 70,
      transport: "mjpeg",
    });
    expect(mocks.negotiateScreenStream).not.toHaveBeenCalled();
  });

  it("requests stop only once when the MJPEG image errors repeatedly", async () => {
    const user = userEvent.setup();
    mocks.startScreenStream.mockResolvedValue({
      stream_id: "stream-1",
      target_fps: 24,
      recorded: false,
      transport: "mjpeg",
    });
    render(
      <QueryClientProvider client={new QueryClient({
        defaultOptions: { queries: { retry: false } },
      })}>
        <DeviceScreenshotPanel deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Start Remote Screen" }));
    const image = await screen.findByRole("img", { name: "Live client screen preview" });
    fireEvent.error(image);
    fireEvent.error(image);

    await waitFor(() => expect(mocks.stopScreenStream).toHaveBeenCalledTimes(1));
  });
});
