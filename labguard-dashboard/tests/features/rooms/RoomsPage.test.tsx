import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RoomsPage } from "../../../src/features/rooms/RoomsPage";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  layout: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  saveLayout: vi.fn(),
  devices: vi.fn(),
  statuses: vi.fn(),
  startScreenStream: vi.fn(),
  stopScreenStream: vi.fn(),
  negotiateScreenStream: vi.fn(),
  screenStreamUrl: vi.fn(),
  toast: vi.fn(),
  role: { value: "LAB_ADMIN" as string },
}));

vi.mock("../../../src/features/rooms/api", () => ({
  roomsApi: {
    list: mocks.list,
    layout: mocks.layout,
    create: mocks.create,
    update: mocks.update,
    saveLayout: mocks.saveLayout,
  },
}));

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: {
    list: mocks.devices,
    statuses: mocks.statuses,
    startScreenStream: mocks.startScreenStream,
    stopScreenStream: mocks.stopScreenStream,
    negotiateScreenStream: mocks.negotiateScreenStream,
    screenStreamUrl: mocks.screenStreamUrl,
  },
}));

vi.mock("../../../src/features/auth/AuthProvider", () => ({
  useAuth: () => ({ admin: { role: mocks.role.value } }),
}));

vi.mock("../../../src/components/Toast", () => ({
  useToast: () => mocks.toast,
}));

const room = {
  id: "room-1",
  name: "Computer Lab 1",
  description: "Main lab",
  grid_rows: 2,
  grid_columns: 2,
};

const layout = {
  room,
  assignments: [
    { device_id: "device-1", row: 0, column: 0 },
    { device_id: "device-2", row: 0, column: 1 },
  ],
};

const devices = [
  {
    id: "device-1",
    assigned_name: "Lab PC 01",
    hostname: "LAB-PC-01",
    enrollment_state: "APPROVED",
    enabled: true,
    agent_version: "0.7.0",
  },
  {
    id: "device-2",
    assigned_name: "Lab PC 02",
    hostname: "LAB-PC-02",
    enrollment_state: "APPROVED",
    enabled: true,
    agent_version: "0.7.0",
  },
];

function status(deviceId: string, agentState: string) {
  return {
    device_id: deviceId,
    agent_state: agentState,
    network_state: "UNKNOWN",
    last_heartbeat_at: null,
    last_seen_at: null,
    changed_at: "2026-01-01T00:00:00Z",
    connected: agentState === "ONLINE",
  };
}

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

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <RoomsPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.stubGlobal("RTCPeerConnection", MockPeerConnection);
  vi.stubGlobal("RTCRtpSender", {
    getCapabilities: () => ({ codecs: [{ mimeType: "video/H264" }] }),
  });
  mocks.role.value = "LAB_ADMIN";
  mocks.list.mockResolvedValue([room]);
  mocks.layout.mockResolvedValue(layout);
  mocks.devices.mockResolvedValue(devices);
  mocks.statuses.mockResolvedValue([
    status("device-1", "ONLINE"),
    status("device-2", "ONLINE"),
  ]);
  mocks.startScreenStream.mockImplementation(async (deviceId: string) => ({
    stream_id: `${deviceId}-stream`,
    target_fps: 24,
    recorded: false,
    resolution: "720p",
    quality: 20,
    transport: "webrtc",
  }));
  mocks.stopScreenStream.mockResolvedValue(undefined);
  mocks.negotiateScreenStream.mockResolvedValue({
    type: "answer",
    sdp: "test-answer",
  });
  mocks.screenStreamUrl.mockImplementation(
    (deviceId: string, streamId: string) =>
      `/api/v1/devices/${deviceId}/screen-stream/${streamId}`,
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("rooms and labs", () => {
  it("opens in view mode and only enables layout editing after an explicit action", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(
      await screen.findByRole("heading", { name: "Computer Lab 1" }),
    ).toBeTruthy();
    expect(screen.queryByLabelText("Grid rows")).toBeNull();
    expect(screen.queryByRole("button", { name: "Drag Lab PC 01" })).toBeNull();
    expect(screen.queryByText("Unassigned")).toBeNull();
    expect(screen.getByRole("button", { name: /Screen monitor/i })).toBeTruthy();

    await user.click(screen.getByRole("button", { name: /Edit layout/i }));

    expect(screen.getByLabelText("Grid rows")).toBeTruthy();
    expect(screen.getByLabelText("Grid columns")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Drag Lab PC 01" }),
    ).toBeTruthy();
    expect(screen.getByText("Unassigned")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: /Done editing/i }));

    expect(screen.queryByLabelText("Grid rows")).toBeNull();
    expect(screen.queryByRole("button", { name: "Drag Lab PC 01" })).toBeNull();
  });

  it("starts live screen monitoring for every online device in the room and stops on exit", async () => {
    const user = userEvent.setup();
    renderPage();

    await screen.findByRole("heading", { name: "Computer Lab 1" });
    const monitorButton = screen.getByRole("button", {
      name: /Screen monitor/i,
    });
    await waitFor(() =>
      expect((monitorButton as HTMLButtonElement).disabled).toBe(false),
    );
    await user.click(monitorButton);

    expect(
      await screen.findByText("Live room screen monitoring"),
    ).toBeTruthy();
    await waitFor(() =>
      expect(mocks.startScreenStream).toHaveBeenCalledTimes(2),
    );
    expect(mocks.startScreenStream).toHaveBeenCalledWith("device-1", {
      resolution: "720p",
      quality: 20,
      transport: "webrtc",
    });
    expect(mocks.startScreenStream).toHaveBeenCalledWith("device-2", {
      resolution: "720p",
      quality: 20,
      transport: "webrtc",
    });

    await waitFor(() =>
      expect(mocks.negotiateScreenStream).toHaveBeenCalledTimes(2),
    );
    expect(mocks.negotiateScreenStream).toHaveBeenCalledWith(
      "device-1",
      "device-1-stream",
      { type: "offer", sdp: "test-offer" },
    );

    await user.click(
      screen.getByRole("button", { name: /Stop monitoring/i }),
    );
    await waitFor(() =>
      expect(mocks.stopScreenStream).toHaveBeenCalledTimes(2),
    );
    expect(mocks.stopScreenStream).toHaveBeenCalledWith(
      "device-1",
      "device-1-stream",
    );
    expect(mocks.stopScreenStream).toHaveBeenCalledWith(
      "device-2",
      "device-2-stream",
    );
  });

  it("shows an enlarged centered preview after hovering a live tile for two seconds", async () => {
    const user = userEvent.setup();
    renderPage();

    await screen.findByRole("heading", { name: "Computer Lab 1" });
    const monitorButton = screen.getByRole("button", {
      name: /Screen monitor/i,
    });
    await waitFor(() =>
      expect((monitorButton as HTMLButtonElement).disabled).toBe(false),
    );
    await user.click(monitorButton);

    const article = screen
      .getAllByText("Lab PC 01")[0]
      .closest("article") as HTMLElement;
    await waitFor(() =>
      expect(
        screen.getAllByLabelText("Live screen from Lab PC 01").length,
      ).toBeGreaterThan(0),
    );

    fireEvent.pointerEnter(article);
    expect(
      screen.queryByRole("dialog", {
        name: "Enlarged live screen from Lab PC 01",
      }),
    ).toBeNull();
    await waitFor(
      () =>
        expect(
          screen.getByRole("dialog", {
            name: "Enlarged live screen from Lab PC 01",
          }),
        ).toBeTruthy(),
      { timeout: 3000 },
    );

    fireEvent.pointerLeave(article);
    expect(
      screen.queryByRole("dialog", {
        name: "Enlarged live screen from Lab PC 01",
      }),
    ).toBeNull();
  });

  it("shows offline room devices without requesting a stream for them", async () => {
    const user = userEvent.setup();
    mocks.statuses.mockResolvedValue([
      status("device-1", "ONLINE"),
      status("device-2", "OFFLINE"),
    ]);
    renderPage();

    await screen.findByRole("heading", { name: "Computer Lab 1" });
    const monitorButton = screen.getByRole("button", {
      name: /Screen monitor/i,
    });
    await waitFor(() =>
      expect((monitorButton as HTMLButtonElement).disabled).toBe(false),
    );
    await user.click(monitorButton);

    expect(
      await screen.findByText(
        "This device is offline. A live screen is available when it reconnects.",
      ),
    ).toBeTruthy();
    await waitFor(() =>
      expect(mocks.startScreenStream).toHaveBeenCalledTimes(1),
    );
    expect(mocks.startScreenStream).toHaveBeenCalledWith(
      "device-1",
      expect.any(Object),
    );
  });
});
