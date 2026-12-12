import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceScreenshotPanel } from "./ScreenshotMonitoringPage";

const mocks = vi.hoisted(() => ({
  screenshots: vi.fn(),
  requestScreenshot: vi.fn(),
  screenshotImage: vi.fn(),
  deleteScreenshot: vi.fn(),
  startScreenStream: vi.fn(),
  screenStreamUrl: vi.fn(),
  stopScreenStream: vi.fn(),
}));

vi.mock("./api", () => ({
  devicesApi: {
    screenshots: mocks.screenshots,
    requestScreenshot: mocks.requestScreenshot,
    screenshotImage: mocks.screenshotImage,
    deleteScreenshot: mocks.deleteScreenshot,
    startScreenStream: mocks.startScreenStream,
    screenStreamUrl: mocks.screenStreamUrl,
    stopScreenStream: mocks.stopScreenStream,
  },
}));
vi.mock("../auth/AuthProvider", () => ({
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

beforeEach(() => {
  mocks.screenshots.mockResolvedValue([]);
  mocks.requestScreenshot.mockResolvedValue(capture);
  mocks.screenshotImage.mockResolvedValue(new Blob(["image"]));
  mocks.deleteScreenshot.mockResolvedValue(undefined);
  mocks.startScreenStream.mockResolvedValue({
    stream_id: "stream-1",
    target_fps: 24,
    recorded: false,
  });
  mocks.screenStreamUrl.mockReturnValue("/api/v1/devices/device-1/screen-stream/stream-1");
  mocks.stopScreenStream.mockResolvedValue(undefined);
});
afterEach(() => {
  cleanup();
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

    await user.selectOptions(screen.getByLabelText("Resolution"), "1080p");
    fireEvent.change(screen.getByRole("slider", { name: "JPEG quality" }), {
      target: { value: "65" },
    });
    await user.click(screen.getByRole("button", { name: "Start live preview" }));

    expect(await screen.findByRole("img", { name: "Live client screen preview" })).toBeTruthy();
    expect(mocks.startScreenStream).toHaveBeenCalledWith("device-1", {
      resolution: "1080p",
      quality: 65,
    });
    expect(mocks.screenStreamUrl).toHaveBeenCalledWith("device-1", "stream-1");

    await user.click(screen.getByRole("button", { name: "Stop preview" }));
    expect(await screen.findByRole("button", { name: "Start live preview" })).toBeTruthy();
    await waitFor(() => expect(mocks.stopScreenStream).toHaveBeenCalledWith("device-1", "stream-1"));
  });
});
