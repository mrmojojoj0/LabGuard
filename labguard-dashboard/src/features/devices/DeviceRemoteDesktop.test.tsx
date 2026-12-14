import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceRemoteDesktop } from "./DeviceRemoteDesktop";

const mocks = vi.hoisted(() => ({
  start: vi.fn(),
  negotiate: vi.fn(),
  stop: vi.fn(),
}));

vi.mock("./api", () => ({
  devicesApi: {
    startRemoteDesktop: mocks.start,
    negotiateRemoteDesktop: mocks.negotiate,
    stopRemoteDesktop: mocks.stop,
  },
}));
vi.mock("../auth/AuthProvider", () => ({
  useAuth: () => ({ admin: { role: "LAB_ADMIN" } }),
}));

class FakeChannel {
  readyState = "open";
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  messages: string[] = [];
  close() {
    this.readyState = "closed";
  }
  send(message: string) {
    this.messages.push(message);
  }
}

class FakePeerConnection {
  static latest: FakePeerConnection | null = null;
  iceGatheringState = "complete";
  localDescription: { type: string; sdp: string } | null = null;
  connectionState = "new";
  ontrack: ((event: { streams: MediaStream[]; track: MediaStreamTrack }) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  channel = new FakeChannel();
  constructor() {
    FakePeerConnection.latest = this;
  }
  addTransceiver() {
    return { setCodecPreferences() {} };
  }
  createDataChannel() {
    return this.channel;
  }
  async createOffer() {
    return { type: "offer", sdp: "v=0" };
  }
  async setLocalDescription(description: { type: string; sdp: string }) {
    this.localDescription = description;
  }
  async setRemoteDescription() {}
  close() {
    this.channel.close();
  }
}

beforeEach(() => {
  mocks.start.mockResolvedValue({
    session_id: "session-1",
    expires_at: "2099-01-01T12:00:00Z",
  });
  mocks.negotiate.mockResolvedValue({ type: "answer", sdp: "v=0" });
  mocks.stop.mockResolvedValue(undefined);
  vi.stubGlobal("RTCPeerConnection", FakePeerConnection);
  vi.stubGlobal("RTCRtpSender", {
    getCapabilities: () => ({
      codecs: [{ mimeType: "video/H264" }],
    }),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("interactive Remote Desktop", () => {
  it("requires explicit administrator confirmation before requesting control", async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));

    expect(confirm).toHaveBeenCalledOnce();
    expect(mocks.start).not.toHaveBeenCalled();
  });

  it("opens a distinct interactive session with explicit authorization", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));

    expect(mocks.start).toHaveBeenCalledWith("device-1", {
      authorized: true,
      resolution: "1080p",
      quality: 70,
    });
    expect(mocks.negotiate).toHaveBeenCalledWith("device-1", "session-1", {
      type: "offer",
      sdp: "v=0",
    });
    expect(await screen.findByRole("button", { name: "Stop Remote Desktop" })).toBeTruthy();
    expect(screen.getByRole("application", {
      name: /Focus this view to send keyboard input/,
    })).toBeTruthy();
  });

  it("requests session cleanup when the page is refreshed or left", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));
    await screen.findByRole("button", { name: "Stop Remote Desktop" });
    fireEvent(window, new Event("pagehide"));

    expect(mocks.stop).toHaveBeenCalledOnce();
    expect(mocks.stop).toHaveBeenCalledWith("device-1", "session-1");
    expect(await screen.findByRole("button", { name: "Authorize and start control" })).toBeTruthy();
  });

  it("prevents browser scrolling while forwarding wheel input to the remote desktop", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));
    const remoteDesktop = await screen.findByRole("application", {
      name: /Focus this view to send keyboard input/,
    });
    const wheel = new WheelEvent("wheel", {
      bubbles: true,
      cancelable: true,
      deltaY: 120,
    });
    remoteDesktop.dispatchEvent(wheel);

    expect(wheel.defaultPrevented).toBe(true);
    expect(FakePeerConnection.latest?.channel.messages.map((message) => JSON.parse(message))).toContainEqual(
      expect.objectContaining({ kind: "pointer.wheel", delta_y: 120 }),
    );
  });
});
