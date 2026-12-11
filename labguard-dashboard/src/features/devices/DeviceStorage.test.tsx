import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceStorage } from "./DeviceStorage";

const mocks = vi.hoisted(() => ({
  scanStorage: vi.fn(),
  scanStorageFolder: vi.fn(),
  quarantineStorageEntry: vi.fn(),
  listStorageQuarantine: vi.fn(),
  restoreStorageQuarantine: vi.fn(),
  purgeStorageQuarantine: vi.fn(),
  toast: vi.fn(),
}));

vi.mock("./api", () => ({
  devicesApi: {
    scanStorage: mocks.scanStorage,
    scanStorageFolder: mocks.scanStorageFolder,
    quarantineStorageEntry: mocks.quarantineStorageEntry,
    listStorageQuarantine: mocks.listStorageQuarantine,
    restoreStorageQuarantine: mocks.restoreStorageQuarantine,
    purgeStorageQuarantine: mocks.purgeStorageQuarantine,
  },
}));
vi.mock("../../components/Toast", () => ({ useToast: () => mocks.toast }));

const scanResult = {
  request_id: "scan-1",
  scan_id: "scan-1",
  device_id: "device-1",
  action: "SCAN" as const,
  status: "COMPLETE" as const,
  result_code: null,
  collected_at: "2026-01-01T00:00:00Z",
  volumes: [{ root: "C:\\", total_bytes: 1000, used_bytes: 700, free_bytes: 300 }],
  entries: [
    { path: "C:\\Users", parent_path: "C:\\", volume_root: "C:\\", name: "Users", size_bytes: 300, depth: 1, kind: "DIRECTORY" as const, quarantinable: false },
    { path: "C:\\Users\\alice", parent_path: "C:\\Users", volume_root: "C:\\", name: "alice", size_bytes: 300, depth: 2, kind: "DIRECTORY" as const, quarantinable: false },
    { path: "C:\\Users\\alice\\Downloads", parent_path: "C:\\Users\\alice", volume_root: "C:\\", name: "Downloads", size_bytes: 300, depth: 3, kind: "DIRECTORY" as const, quarantinable: false },
    { path: "C:\\Users\\alice\\Downloads\\old-files", parent_path: "C:\\Users\\alice\\Downloads", volume_root: "C:\\", name: "old-files", size_bytes: 300, depth: 4, kind: "DIRECTORY" as const, quarantinable: true },
  ],
  quarantine_items: [],
  purge_results: [],
  quarantine_id: null,
  original_path: null,
  size_bytes: null,
  kind: null,
  quarantined_at: null,
  truncated: false,
  partial: false,
  batch_index: 0,
  batch_count: 1,
};

function renderStorage(isSuperAdmin = true) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <DeviceStorage deviceId="device-1" isOnline isSuperAdmin={isSuperAdmin} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mocks.scanStorage.mockReset();
  mocks.scanStorageFolder.mockReset();
  mocks.quarantineStorageEntry.mockReset();
  mocks.listStorageQuarantine.mockReset();
  mocks.restoreStorageQuarantine.mockReset();
  mocks.purgeStorageQuarantine.mockReset();
  mocks.toast.mockReset();
  vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("device storage explorer", () => {
  it("scans folders and quarantines only a scanned eligible path after confirmation", async () => {
    const user = userEvent.setup();
    mocks.scanStorage
      .mockResolvedValueOnce(scanResult)
      .mockResolvedValueOnce({ ...scanResult, entries: [] });
    mocks.quarantineStorageEntry.mockResolvedValue({
      ...scanResult,
      action: "QUARANTINE",
      volumes: [],
      entries: [],
      quarantine_id: "quarantine-1",
      original_path: "C:\\Users\\alice\\Downloads\\old-files",
      size_bytes: 300,
      kind: "DIRECTORY",
      quarantined_at: "2026-01-01T00:00:01Z",
    });
    mocks.listStorageQuarantine.mockResolvedValue({
      ...scanResult,
      action: "LIST_QUARANTINE",
      volumes: [],
      entries: [],
      quarantine_items: [{
        quarantine_id: "quarantine-1",
        original_path: "C:\\Users\\alice\\Downloads\\old-files",
        size_bytes: 300,
        kind: "DIRECTORY",
        quarantined_at: "2026-01-01T00:00:01Z",
      }],
    });
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Scan fixed volumes" }));
    await user.click(await screen.findByRole("button", { name: "Users" }));
    await user.click(await screen.findByRole("button", { name: "alice" }));
    await user.click(await screen.findByRole("button", { name: "Downloads" }));
    expect(await screen.findByRole("img", { name: /folder size chart/i })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Quarantine folder old-files" }));

    await waitFor(() => expect(mocks.quarantineStorageEntry).toHaveBeenCalledWith(
      "device-1", "scan-1", "C:\\Users\\alice\\Downloads\\old-files",
    ));
    expect(window.confirm).toHaveBeenCalled();
    expect(await screen.findByText(/old-files/)).toBeTruthy();
    expect(screen.getByRole("button", {
      name: /Permanently delete folder C:\\Users\\alice\\Downloads\\old-files/,
    })).toBeTruthy();
  });

  it("scans a selected folder and offers quarantine for its files", async () => {
    const user = userEvent.setup();
    mocks.scanStorage.mockResolvedValue(scanResult);
    mocks.scanStorageFolder.mockResolvedValue({
      ...scanResult,
      action: "SCAN_FOLDER",
      scan_id: "scan-2",
      volumes: [],
      entries: [
        scanResult.entries[3],
        {
          path: "C:\\Users\\alice\\Downloads\\old-files\\trace.log",
          parent_path: "C:\\Users\\alice\\Downloads\\old-files",
          volume_root: "C:\\",
          name: "trace.log",
          size_bytes: 20,
          depth: 2,
          kind: "FILE",
          quarantinable: true,
        },
      ],
    });
    mocks.quarantineStorageEntry.mockResolvedValue({
      ...scanResult,
      action: "QUARANTINE",
      volumes: [],
      entries: [],
      quarantine_id: "quarantine-file",
      original_path: "C:\\Users\\alice\\Downloads\\old-files\\trace.log",
      size_bytes: 20,
      kind: "FILE",
      quarantined_at: "2026-01-01T00:00:01Z",
    });
    mocks.listStorageQuarantine.mockResolvedValue({
      ...scanResult,
      action: "LIST_QUARANTINE",
      volumes: [],
      entries: [],
      quarantine_items: [],
    });
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Scan fixed volumes" }));
    await user.click(await screen.findByRole("button", { name: "Users" }));
    await user.click(await screen.findByRole("button", { name: "alice" }));
    await user.click(await screen.findByRole("button", { name: "Downloads" }));
    await user.click(screen.getByRole("button", { name: "Scan folder old-files" }));
    expect(await screen.findByText("trace.log")).toBeTruthy();
    expect(mocks.scanStorageFolder).toHaveBeenCalledWith(
      "device-1", "scan-1", "C:\\Users\\alice\\Downloads\\old-files",
    );

    await user.click(screen.getByRole("button", { name: "Quarantine file trace.log" }));
    await waitFor(() => expect(mocks.quarantineStorageEntry).toHaveBeenCalledWith(
      "device-1", "scan-2", "C:\\Users\\alice\\Downloads\\old-files\\trace.log",
    ));
    expect(window.confirm).toHaveBeenCalled();
  });

  it("permanently deletes a selected quarantined item after confirmation", async () => {
    const user = userEvent.setup();
    const item = {
      quarantine_id: "quarantine-file",
      original_path: "C:\\Users\\alice\\Downloads\\trace.log",
      size_bytes: 20,
      kind: "FILE" as const,
      quarantined_at: "2026-01-01T00:00:01Z",
    };
    mocks.listStorageQuarantine
      .mockResolvedValueOnce({
        ...scanResult,
        action: "LIST_QUARANTINE",
        quarantine_items: [item],
      })
      .mockResolvedValueOnce({
        ...scanResult,
        action: "LIST_QUARANTINE",
        quarantine_items: [],
      });
    mocks.purgeStorageQuarantine.mockResolvedValue({
      ...scanResult,
      action: "PURGE",
      purge_results: [{
        quarantine_id: item.quarantine_id,
        status: "PURGED",
        result_code: null,
      }],
    });
    mocks.scanStorage.mockResolvedValue(scanResult);
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Quarantine (0)" }));
    await user.click(await screen.findByRole("button", {
      name: `Permanently delete file ${item.original_path}`,
    }));

    await waitFor(() => expect(mocks.purgeStorageQuarantine).toHaveBeenCalledWith(
      "device-1", [item.quarantine_id],
    ));
    expect(window.confirm).toHaveBeenCalled();
  });

  it("clears every listed quarantine item in one confirmed bulk request", async () => {
    const user = userEvent.setup();
    const items = ["one", "two"].map((id) => ({
      quarantine_id: `quarantine-${id}`,
      original_path: `C:\\Users\\alice\\Downloads\\${id}.tmp`,
      size_bytes: 20,
      kind: "FILE" as const,
      quarantined_at: "2026-01-01T00:00:01Z",
    }));
    mocks.listStorageQuarantine
      .mockResolvedValueOnce({
        ...scanResult,
        action: "LIST_QUARANTINE",
        quarantine_items: items,
      })
      .mockResolvedValueOnce({
        ...scanResult,
        action: "LIST_QUARANTINE",
        quarantine_items: [],
      });
    mocks.purgeStorageQuarantine.mockResolvedValue({
      ...scanResult,
      action: "PURGE",
      purge_results: items.map((item) => ({
        quarantine_id: item.quarantine_id,
        status: "PURGED" as const,
        result_code: null,
      })),
    });
    mocks.scanStorage.mockResolvedValue(scanResult);
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Quarantine (0)" }));
    await screen.findByText(/one\.tmp/);
    await user.click(screen.getByRole("button", { name: /Clear all/ }));

    await waitFor(() => expect(mocks.purgeStorageQuarantine).toHaveBeenCalledWith(
      "device-1", items.map((item) => item.quarantine_id),
    ));
    expect(window.confirm).toHaveBeenCalled();
  });

  it("does not expose storage operations to non-super-admins", () => {
    renderStorage(false);
    expect(screen.getByText(/require Super Admin access/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Scan fixed volumes" })).toBeNull();
  });
});
