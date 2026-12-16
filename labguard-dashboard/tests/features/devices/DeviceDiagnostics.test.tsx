import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceDiagnostics } from "../../../src/features/devices/DeviceDiagnostics";

const mocks = vi.hoisted(() => ({
  liveInterfaces: vi.fn(),
  requestProcessOperation: vi.fn(),
  processRequest: vi.fn(),
  refreshSnapshot: vi.fn(),
}));

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: {
    requestProcessOperation: mocks.requestProcessOperation,
    processRequest: mocks.processRequest,
  },
}));
vi.mock("../../../src/features/network/api", () => ({
  networkApi: { liveInterfaces: mocks.liveInterfaces },
}));

function renderDiagnostics() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <DeviceDiagnostics
        deviceId="device-1"
        isOnline
        snapshot={null}
        snapshotStale={false}
        refreshSnapshot={mocks.refreshSnapshot}
      />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mocks.liveInterfaces.mockReset();
  mocks.requestProcessOperation.mockReset();
  mocks.processRequest.mockReset();
  mocks.refreshSnapshot.mockReset();
});
afterEach(() => cleanup());

describe("device diagnostics", () => {
  it("runs a fixed live network check without exposing a command input", async () => {
    const user = userEvent.setup();
    mocks.liveInterfaces.mockResolvedValue({
      device_id: "device-1",
      collected_at: "2026-01-01T00:00:00Z",
      error_code: null,
      interfaces: [{
        name: "Ethernet",
        status: "UP",
        mac_address: null,
        ipv4_addresses: ["192.0.2.10"],
        ipv6_addresses: [],
        speed_mbps: null,
      }],
    });
    renderDiagnostics();

    await user.click(screen.getByRole("button", { name: "Network interfaces" }));
    await user.click(screen.getByRole("button", { name: "Run check" }));

    expect(await screen.findByText("192.0.2.10", { exact: false })).toBeTruthy();
    expect(mocks.liveInterfaces).toHaveBeenCalledWith("device-1");
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("requests only the read-only process-list operation", async () => {
    const user = userEvent.setup();
    mocks.requestProcessOperation.mockResolvedValue({ id: "request-1" });
    mocks.processRequest.mockResolvedValue({
      id: "request-1",
      device_id: "device-1",
      operation: "LIST",
      status: "COMPLETE",
      target_pid: null,
      target_created_at_us: null,
      result_code: null,
      processes: [{
        pid: 123,
        name: "example.exe",
        username: null,
        executable_path: null,
        cpu_percent: 2,
        memory_bytes: 4096,
        created_at_us: 100,
      }],
      created_at: "2026-01-01T00:00:00Z",
      expires_at: "2026-01-01T00:01:00Z",
      completed_at: "2026-01-01T00:00:01Z",
    });
    renderDiagnostics();

    await user.click(screen.getByRole("button", { name: "Process list" }));
    await user.click(screen.getByRole("button", { name: "Run check" }));

    expect(await screen.findByText("example.exe")).toBeTruthy();
    expect(mocks.requestProcessOperation).toHaveBeenCalledWith("device-1", "LIST");
    expect(screen.queryByRole("button", { name: /terminate|kill/i })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});
