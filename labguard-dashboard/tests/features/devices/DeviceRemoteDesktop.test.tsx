import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceRemoteDesktop } from "../../../src/features/devices/DeviceRemoteDesktop";

const mocks = vi.hoisted(() => ({
  start: vi.fn(),
  negotiate: vi.fn(),
  setClipboard: vi.fn(),
  videoUrl: vi.fn(),
  stop: vi.fn(),
}));
const originalClipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, "clipboard");

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: {
    startRemoteDesktop: mocks.start,
    negotiateRemoteDesktop: mocks.negotiate,
    setRemoteDesktopClipboardSharing: mocks.setClipboard,
    remoteDesktopVideoUrl: mocks.videoUrl,
    stopRemoteDesktop: mocks.stop,
  },
}));
vi.mock("../../../src/features/auth/AuthProvider", () => ({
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
  mocks.start.mockImplementation(async (
    _deviceId: string,
    settings: { video_transport: "webrtc" | "mjpeg" },
  ) => ({
    session_id: "session-1",
    expires_at: "2099-01-01T12:00:00Z",
    video_transport: settings.video_transport,
  }));
  mocks.negotiate.mockResolvedValue({ type: "answer", sdp: "v=0" });
  mocks.setClipboard.mockImplementation(async (_deviceId: string, _sessionId: string, enabled: boolean) => ({ enabled }));
  mocks.videoUrl.mockReturnValue("/api/v1/devices/device-1/remote-desktop/session-1/video");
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
  if (originalClipboardDescriptor) {
    Object.defineProperty(navigator, "clipboard", originalClipboardDescriptor);
  } else {
    Reflect.deleteProperty(navigator, "clipboard");
  }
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
      resolution: "720p",
      quality: 70,
      video_transport: "webrtc",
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

  it("closes the local view immediately while server cleanup finishes", async () => {
    let resolveStop: (() => void) | undefined;
    mocks.stop.mockReturnValue(new Promise<void>((resolve) => {
      resolveStop = resolve;
    }));
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));
    await user.click(await screen.findByRole("button", { name: "Stop Remote Desktop" }));

    expect(mocks.stop).toHaveBeenCalledWith("device-1", "session-1");
    expect(screen.getByText("Session closed; server cleanup finishing")).toBeTruthy();
    expect(screen.getByRole("button", {
      name: "Authorize and start control",
    })).toHaveProperty("disabled", true);

    await act(async () => resolveStop?.());

    expect(screen.getByText("Stopped")).toBeTruthy();
    expect(screen.getByRole("button", {
      name: "Authorize and start control",
    })).toHaveProperty("disabled", false);
  });

  it("asks the administrator to approve Windows elevation on the endpoint during startup", async () => {
    let resolveStart: ((result: {
      session_id: string;
      expires_at: string;
      video_transport: "webrtc" | "mjpeg";
    }) => void) | undefined;
    mocks.start.mockReturnValue(new Promise((resolve) => {
      resolveStart = resolve;
    }));
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));

    expect(screen.getByText(
      "Approve Windows elevation on the PC (waiting up to 5 minutes)",
    )).toBeTruthy();
    await act(async () => resolveStart?.({
      session_id: "session-1",
      expires_at: "2099-01-01T12:00:00Z",
      video_transport: "webrtc",
    }));
    expect(await screen.findByRole("button", { name: "Stop Remote Desktop" })).toBeTruthy();
  });

  it("shows endpoint elevation failures as a visible alert", async () => {
    mocks.start.mockRejectedValue(new Error(
      "The endpoint did not approve elevated Remote Desktop control.",
    ));
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));

    expect((await screen.findByRole("alert")).textContent).toContain(
      "The endpoint did not approve elevated Remote Desktop control.",
    );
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

  it("maps touchscreen taps and drags to remote mouse input", async () => {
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
    Object.defineProperty(remoteDesktop, "setPointerCapture", {
      configurable: true,
      value: vi.fn(),
    });
    vi.spyOn(remoteDesktop, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 0, 100, 100),
    );
    expect(remoteDesktop.style.touchAction).toBe("none");

    fireEvent.pointerDown(remoteDesktop, {
      pointerId: 1,
      pointerType: "touch",
      button: 0,
      clientX: 20,
      clientY: 30,
    });
    expect(FakePeerConnection.latest?.channel.messages).toHaveLength(0);
    fireEvent.pointerUp(remoteDesktop, {
      pointerId: 1,
      pointerType: "touch",
      button: 0,
      clientX: 20,
      clientY: 30,
    });

    let inputEvents = FakePeerConnection.latest?.channel.messages.map(
      (message) => JSON.parse(message),
    ) ?? [];
    expect(inputEvents).toContainEqual(
      expect.objectContaining({ kind: "pointer.button", button: "left", pressed: true }),
    );
    expect(inputEvents).toContainEqual(
      expect.objectContaining({ kind: "pointer.button", button: "left", pressed: false }),
    );

    const channel = FakePeerConnection.latest?.channel;
    if (!channel) throw new Error("Remote Desktop input channel was not created.");
    channel.messages = [];
    fireEvent.pointerDown(remoteDesktop, {
      pointerId: 2,
      pointerType: "touch",
      button: 0,
      clientX: 20,
      clientY: 30,
    });
    fireEvent.pointerMove(remoteDesktop, {
      pointerId: 2,
      pointerType: "touch",
      button: -1,
      clientX: 40,
      clientY: 50,
    });
    fireEvent.pointerUp(remoteDesktop, {
      pointerId: 2,
      pointerType: "touch",
      button: 0,
      clientX: 40,
      clientY: 50,
    });

    inputEvents = FakePeerConnection.latest?.channel.messages.map(
      (message) => JSON.parse(message),
    ) ?? [];
    expect(inputEvents).toContainEqual(
      expect.objectContaining({ kind: "pointer.button", button: "left", pressed: true }),
    );
    expect(inputEvents).toContainEqual(
      expect.objectContaining({ kind: "pointer.button", button: "left", pressed: false }),
    );
    expect(inputEvents).toContainEqual(
      expect.objectContaining({ kind: "pointer.move", x: 0.4, y: 0.5 }),
    );
  });

  it("maps two-finger touchscreen movement to remote scrolling without clicking", async () => {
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
    Object.defineProperty(remoteDesktop, "setPointerCapture", {
      configurable: true,
      value: vi.fn(),
    });
    vi.spyOn(remoteDesktop, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, 0, 100, 100),
    );

    fireEvent.pointerDown(remoteDesktop, {
      pointerId: 1,
      pointerType: "touch",
      button: 0,
      clientX: 20,
      clientY: 30,
    });
    fireEvent.pointerDown(remoteDesktop, {
      pointerId: 2,
      pointerType: "touch",
      button: 0,
      clientX: 80,
      clientY: 70,
    });
    fireEvent.pointerMove(remoteDesktop, {
      pointerId: 1,
      pointerType: "touch",
      button: -1,
      clientX: 20,
      clientY: 25,
    });

    const inputEvents = FakePeerConnection.latest?.channel.messages.map(
      (message) => JSON.parse(message),
    ) ?? [];
    expect(inputEvents).toContainEqual(
      expect.objectContaining({ kind: "pointer.wheel", delta_x: 0, delta_y: -5 }),
    );
    expect(inputEvents.some((event) => event.kind === "pointer.button")).toBe(false);
  });

  it("uses the selected resolution and source quality when starting", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.selectOptions(screen.getByLabelText("Resolution"), "1080p");
    fireEvent.change(screen.getByRole("slider", {
      name: "Remote Desktop source image quality",
    }), { target: { value: "65" } });
    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));

    expect(mocks.start).toHaveBeenCalledWith("device-1", {
      authorized: true,
      resolution: "1080p",
      quality: 65,
      video_transport: "webrtc",
    });
  });

  it("starts MJPEG video without requiring browser H.264 support", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.stubGlobal("RTCRtpSender", undefined);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.selectOptions(screen.getByLabelText("Video transport"), "mjpeg");
    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));

    expect(mocks.start).toHaveBeenCalledWith("device-1", {
      authorized: true,
      resolution: "720p",
      quality: 70,
      video_transport: "mjpeg",
    });
    const image = await screen.findByAltText("Remote desktop video");
    expect(image.getAttribute("src")).toBe(
      "/api/v1/devices/device-1/remote-desktop/session-1/video",
    );
    expect(FakePeerConnection.latest?.channel).toBeTruthy();
  });

  it("requires session opt-in and provides deliberate clipboard transfer in both directions", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const clipboard = {
      readText: vi.fn().mockResolvedValue("dashboard text"),
      writeText: vi.fn().mockResolvedValue(undefined),
    };
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: clipboard,
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <DeviceRemoteDesktop deviceId="device-1" />
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Authorize and start control" }));
    await screen.findByRole("button", { name: "Stop Remote Desktop" });
    act(() => FakePeerConnection.latest?.channel.onopen?.());

    const optIn = screen.getByRole("checkbox", {
      name: "Enable clipboard sharing for this session",
    });
    expect(optIn).toHaveProperty("checked", false);
    await user.click(optIn);
    expect(mocks.setClipboard).toHaveBeenCalledWith("device-1", "session-1", true);
    await screen.findByText("Clipboard sharing is enabled for this session.");

    await user.click(screen.getByRole("button", { name: "Paste dashboard clipboard on remote PC" }));
    expect(clipboard.readText).toHaveBeenCalledOnce();
    expect(FakePeerConnection.latest?.channel.messages.map((message) => JSON.parse(message))).toContainEqual(
      expect.objectContaining({ kind: "clipboard.write" }),
    );

    const remoteTextBase64 = btoa("remote text");
    act(() => FakePeerConnection.latest?.channel.onmessage?.({
      data: JSON.stringify({ kind: "clipboard.changed", text_base64: remoteTextBase64 }),
    }));
    await user.click(screen.getByRole("button", { name: "Copy latest remote clipboard" }));
    expect(clipboard.writeText).toHaveBeenCalledWith("remote text");
  });

  it("sends Unicode text from the mobile keyboard through the input channel", async () => {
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
    act(() => FakePeerConnection.latest?.channel.onopen?.());
    await user.click(screen.getByRole("button", { name: "Keyboard" }));

    const textInput = screen.getByRole("textbox", { name: "Type on the remote PC" });
    expect(document.activeElement).toBe(textInput);
    await user.type(textInput, "hello \u{1F30D}");
    await user.click(screen.getByRole("button", { name: "Send text" }));

    const event = FakePeerConnection.latest?.channel.messages
      .map((message) => JSON.parse(message))
      .find((message) => message.kind === "keyboard.text");
    expect(event).toBeTruthy();
    const bytes = Uint8Array.from(atob(event.text_base64), (character) => character.charCodeAt(0));
    expect(new TextDecoder().decode(bytes)).toBe("hello \u{1F30D}");
  });

  it("uses the remote client's cursor style in the interactive desktop view", async () => {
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
    act(() => FakePeerConnection.latest?.channel.onmessage?.({
      data: JSON.stringify({ kind: "cursor", cursor: "text" }),
    }));

    expect(remoteDesktop.style.cursor).toBe("text");

    const cursorImage = btoa("\x89PNG\r\n\x1a\nimage");
    act(() => FakePeerConnection.latest?.channel.onmessage?.({
      data: JSON.stringify({
        kind: "cursor",
        cursor: "default",
        image_base64: cursorImage,
        hotspot_x: 2,
        hotspot_y: 3,
      }),
    }));

    expect(remoteDesktop.style.cursor).toBe(
      `url("data:image/png;base64,${cursorImage}") 2 3, default`,
    );
  });
});
