import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SystemTelemetry } from "../../../src/features/devices/SystemTelemetry";

const mocks = vi.hoisted(() => ({
  telemetry: vi.fn(),
  telemetryHistory: vi.fn(),
}));

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: {
    telemetry: mocks.telemetry,
    telemetryHistory: mocks.telemetryHistory,
  },
}));

describe("system performance telemetry", () => {
  it("shows GPU utilization, adapter, memory, and driver details", async () => {
    mocks.telemetry.mockResolvedValue({
      device_id: "device-1",
      stale: false,
      stale_after_seconds: 30,
      snapshot: {
        collected_at: "2026-01-01T00:00:00Z",
        received_at: "2026-01-01T00:00:01Z",
        cpu: {
          processor_name: "Test CPU",
          logical_processors: 8,
          physical_cores: 4,
          utilization_percent: 12.5,
        },
        memory: {
          total_bytes: 16_000_000_000,
          used_bytes: 8_000_000_000,
          available_bytes: 8_000_000_000,
          utilization_percent: 50,
        },
        gpu: {
          utilization_percent: 37.5,
          dedicated_memory_used_bytes: 536_870_912,
          adapters: [{ name: "Test Graphics Adapter", driver_version: "42.1" }],
        },
        storage_partitions: [],
        operating_system: {
          edition: "Windows",
          version: "11",
          build_number: "1",
          architecture: "AMD64",
          hostname: "TEST-PC",
          username: null,
          agent_account: null,
        },
        boot_time: "2025-12-31T00:00:00Z",
        uptime_seconds: 86_400,
        network_interfaces: [],
        network_connections: [],
      },
    });
    mocks.telemetryHistory.mockResolvedValue({ device_id: "device-1", samples: [] });
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });

    render(
      <QueryClientProvider client={queryClient}>
        <SystemTelemetry id="device-1" isOnline />
      </QueryClientProvider>,
    );

    expect(await screen.findByText("GPU utilization")).toBeTruthy();
    expect(screen.getByText("37.5%")).toBeTruthy();
    expect(screen.getByText("Test Graphics Adapter")).toBeTruthy();
    expect(screen.getByText(/Dedicated memory in use: 512\.0 MB/)).toBeTruthy();
    expect(screen.getByText("Driver 42.1 · peak engine")).toBeTruthy();
  });
});
