import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { DeviceDetailPage } from "../../../src/features/devices/DeviceDetailPage";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  status: vi.fn(),
  telemetry: vi.fn(),
  remove: vi.fn(),
  toast: vi.fn(),
  role: { value: "LAB_ADMIN" as string },
}));

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: { list: mocks.list, status: mocks.status, telemetry: mocks.telemetry, remove: mocks.remove },
}));
vi.mock("../../../src/features/auth/AuthProvider", () => ({
  useAuth: () => ({
    admin: { id: "admin-1", username: "admin", role: mocks.role.value },
  }),
}));
vi.mock("../../../src/components/Toast", () => ({ useToast: () => mocks.toast }));
vi.mock("../../../src/features/devices/SystemTelemetry", () => ({
  OperatingSystemUptime: () => null,
  SystemTelemetry: () => <div data-testid="performance-panel" />,
  SystemTelemetrySummary: () => <div data-testid="telemetry-summary" />,
}));
vi.mock("../../../src/features/devices/DeviceResourceWarnings", () => ({
  DeviceResourceWarnings: () => null,
}));

const device = {
  id: "device-1",
  assigned_name: "Lab PC 01",
  hostname: "LAB-PC-01",
  enrollment_state: "APPROVED",
  enabled: true,
  agent_version: "0.4.0",
};

function CurrentPath() {
  return <output data-testid="path">{useLocation().pathname}</output>;
}

function renderPage(
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  }),
  initialEntry = "/devices/device-1",
) {
  return {
    queryClient,
    ...render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[initialEntry]}>
          <CurrentPath />
          <Routes>
            <Route path="/devices/:id" element={<DeviceDetailPage />} />
            <Route path="/devices" element={<div>Device list</div>} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    ),
  };
}

beforeEach(() => {
  mocks.role.value = "LAB_ADMIN";
  mocks.list.mockResolvedValue([device]);
  mocks.status.mockResolvedValue({
    device_id: device.id,
    agent_state: "OFFLINE",
    network_state: "UNKNOWN",
    last_heartbeat_at: null,
    last_seen_at: null,
    changed_at: new Date().toISOString(),
    connected: false,
  });
  mocks.telemetry.mockResolvedValue({ snapshot: { operating_system: { username: "LAB-PC-01\\student" } } });
  mocks.remove.mockReset();
  mocks.toast.mockReset();
});
afterEach(() => cleanup());

describe("device detail navigation", () => {
  it("shows every section and supports arrow-key tab navigation", async () => {
    const user = userEvent.setup();
    renderPage();

    const overviewTab = await screen.findByRole("tab", { name: "Overview" });
    expect(screen.getByRole("tab", { name: "Processes" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Storage" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Remote Access" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Diagnostics" })).toBeTruthy();
    expect(screen.getByTestId("telemetry-summary")).toBeTruthy();
    await user.click(overviewTab);
    await user.keyboard("{ArrowRight}");

    const performanceTab = screen.getByRole("tab", { name: "Performance" });
    expect(performanceTab.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(performanceTab);
    expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(
      performanceTab.id,
    );
    expect(screen.getByTestId("performance-panel")).toBeTruthy();
  });

  it("routes legacy Hardware tab links to Performance", async () => {
    renderPage(undefined, "/devices/device-1?tab=Hardware");

    expect(
      (await screen.findByRole("tab", { name: "Performance" })).getAttribute(
        "aria-selected",
      ),
    ).toBe("true");
  });

  it("routes legacy Screenshots tab links to Remote Access in view-only mode", async () => {
    renderPage(undefined, "/devices/device-1?tab=Screenshots");

    expect(
      (await screen.findByRole("tab", { name: "Remote Access" })).getAttribute(
        "aria-selected",
      ),
    ).toBe("true");
  });

  it("keeps old device tab URLs working after renaming remote actions", async () => {
    renderPage(undefined, "/devices/device-1?tab=Remote%20Access");

    expect(
      (await screen.findByRole("tab", { name: "Remote Access" })).getAttribute(
        "aria-selected",
      ),
    ).toBe("true");
  });
});

describe("device deletion", () => {
  it("shows the endpoint-reported username in device information", async () => {
    mocks.status.mockResolvedValueOnce({
      device_id: device.id,
      agent_state: "ONLINE",
      network_state: "REACHABLE",
      last_heartbeat_at: null,
      last_seen_at: null,
      changed_at: new Date().toISOString(),
      connected: true,
    });
    renderPage();
    expect(await screen.findByText("student")).toBeTruthy();
  });

  it("confirms identity and permanence, prevents double submission, then clears and refreshes device data", async () => {
    const user = userEvent.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    queryClient.setQueryData(["room-layout", "room-1"], {
      assignments: [{ device_id: device.id }],
    });
    let finishDelete!: () => void;
    mocks.remove.mockReturnValue(
      new Promise<void>((resolve) => {
        finishDelete = resolve;
      }),
    );
    renderPage(queryClient);

    await user.click(
      await screen.findByRole("button", { name: /remove device/i }),
    );
    const dialog = screen.getByRole("alertdialog");
    expect(dialog.textContent).toContain("Lab PC 01");
    expect(dialog.textContent).toContain(device.id);
    expect(dialog.textContent).toMatch(/permanently removes/i);
    expect(dialog.textContent).toMatch(/enrolled and approved again/i);

    const confirm = screen.getByRole("button", { name: /permanently delete/i });
    await user.click(confirm);
    expect(confirm.hasAttribute("disabled")).toBe(true);
    await user.click(confirm);
    expect(mocks.remove).toHaveBeenCalledTimes(1);
    mocks.list.mockResolvedValueOnce([]);
    finishDelete();

    await waitFor(() =>
      expect(screen.getByTestId("path").textContent).toContain("/devices"),
    );
    await waitFor(() =>
      expect(queryClient.getQueryData(["devices"])).toEqual([]),
    );
    expect(
      queryClient.getQueryState(["room-layout", "room-1"])?.isInvalidated,
    ).toBe(true);
    expect(mocks.toast).toHaveBeenCalledWith(
      expect.stringMatching(/permanently deleted/i),
    );
  });

  it("does not expose the deletion action to viewers", async () => {
    mocks.role.value = "VIEWER";
    renderPage();
    await screen.findByText("LAB-PC-01");
    expect(screen.queryByRole("button", { name: /delete device/i })).toBeNull();
  });
});
