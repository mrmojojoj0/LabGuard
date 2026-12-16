import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { DeviceStorage } from "../../../src/features/devices/DeviceStorage";
import type { StorageEntry, StorageOperationResponse } from "../../../src/lib/types";

const mocks = vi.hoisted(() => ({
  scanStorage: vi.fn(),
  scanStorageFolder: vi.fn(),
  quarantineStorageEntry: vi.fn(),
  listStorageQuarantine: vi.fn(),
  restoreStorageQuarantine: vi.fn(),
  purgeStorageQuarantine: vi.fn(),
  toast: vi.fn(),
}));

vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: {
    scanStorage: mocks.scanStorage,
    scanStorageFolder: mocks.scanStorageFolder,
    quarantineStorageEntry: mocks.quarantineStorageEntry,
    listStorageQuarantine: mocks.listStorageQuarantine,
    restoreStorageQuarantine: mocks.restoreStorageQuarantine,
    purgeStorageQuarantine: mocks.purgeStorageQuarantine,
  },
}));
vi.mock("../../../src/components/Toast", () => ({ useToast: () => mocks.toast }));

const scanResult = {
  request_id: "scan-1",
  scan_id: "scan-1",
  device_id: "device-1",
  action: "SCAN" as const,
  status: "COMPLETE" as const,
  result_code: null,
  scan_approach: "OPTIMIZED" as const,
  duration_ms: 0,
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

const rootScanResult = { ...scanResult, entries: [scanResult.entries[0]] };

function folderResult(scanId: string, entries: StorageEntry[]): StorageOperationResponse {
  return {
    ...scanResult,
    action: "SCAN_FOLDER" as const,
    scan_id: scanId,
    volumes: [],
    entries,
  };
}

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
  it("refreshes the current folder and shows only its direct contents", async () => {
    const user = userEvent.setup();
    const users = rootScanResult.entries[0];
    const alice = {
      ...scanResult.entries[1],
    };
    const note = {
      path: "C:\\Users\\readme.txt",
      parent_path: "C:\\Users",
      volume_root: "C:\\",
      name: "readme.txt",
      size_bytes: 24,
      depth: 2,
      kind: "FILE" as const,
      quarantinable: false,
    };
    let completeFolderScan: (result: StorageOperationResponse) => void = () => {};
    mocks.scanStorage.mockResolvedValue(rootScanResult);
    mocks.scanStorageFolder
      .mockReturnValueOnce(new Promise<StorageOperationResponse>((resolve) => {
        completeFolderScan = resolve;
      }))
      .mockResolvedValueOnce(folderResult("scan-3", [users, alice, note]));
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Scan mounted volumes" }));
    await user.click(await screen.findByRole("button", { name: "Users" }));
    expect(await screen.findByRole("status", { name: "Scanning folder sizes" })).toBeTruthy();
    expect(screen.queryByRole("img", { name: /Folder size chart/ })).toBeNull();
    completeFolderScan(folderResult("scan-2", [users, alice, note]));
    expect(await screen.findByText("readme.txt")).toBeTruthy();
    expect(screen.getByText("24 B")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Scan folder/ })).toBeNull();

    await user.click(screen.getByRole("button", { name: "Refresh current folder" }));
    await waitFor(() => expect(mocks.scanStorageFolder).toHaveBeenLastCalledWith(
      "device-1", "scan-2", "C:\\Users",
    ));
  });

  it("selects and scans another detected mounted volume", async () => {
    const user = userEvent.setup();
    const secondVolume = {
      root: "D:\\",
      total_bytes: 2000,
      used_bytes: 1200,
      free_bytes: 800,
    };
    const dataFolder: StorageEntry = {
      path: "D:\\Data",
      parent_path: "D:\\",
      volume_root: "D:\\",
      name: "Data",
      size_bytes: 750,
      depth: 1,
      kind: "DIRECTORY",
      quarantinable: false,
    };
    mocks.scanStorage.mockResolvedValue({
      ...rootScanResult,
      volumes: [...rootScanResult.volumes, secondVolume],
    });
    mocks.scanStorageFolder.mockResolvedValue(folderResult("scan-2", [dataFolder]));
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Scan mounted volumes" }));
    await user.click(screen.getByRole("button", { name: "Select volume D:\\" }));

    expect(await screen.findByRole("button", { name: "Data" })).toBeTruthy();
    expect(mocks.scanStorageFolder).toHaveBeenCalledWith(
      "device-1", "scan-1", "D:\\",
    );
    expect(screen.getAllByText("750 B").length).toBeGreaterThan(0);
  });

  it("lists and scans mounted volumes even when capacity is unavailable", async () => {
    const user = userEvent.setup();
    const mountedVolume = {
      root: "D:\\",
      total_bytes: null,
      used_bytes: null,
      free_bytes: null,
    };
    const dataFolder: StorageEntry = {
      path: "D:\\Data",
      parent_path: "D:\\",
      volume_root: "D:\\",
      name: "Data",
      size_bytes: 4096,
      depth: 1,
      kind: "DIRECTORY",
      quarantinable: false,
    };
    mocks.scanStorage.mockResolvedValue({
      ...scanResult,
      duration_ms: 1234,
      volumes: [...scanResult.volumes, mountedVolume],
      entries: rootScanResult.entries,
    });
    mocks.scanStorageFolder.mockResolvedValue({
      ...folderResult("scan-2", [dataFolder]),
      duration_ms: 1234,
    });
    renderStorage();

    await user.click(screen.getByRole("button", { name: "Scan mounted volumes" }));
    await user.click(await screen.findByRole("button", { name: "Select volume D:\\" }));

    expect(await screen.findByRole("button", { name: "Data" })).toBeTruthy();
    expect(mocks.scanStorage).toHaveBeenCalledWith("device-1");
    expect(mocks.scanStorageFolder).toHaveBeenCalledWith(
      "device-1", "scan-1", "D:\\",
    );
    expect(screen.queryByRole("textbox", { name: "Scan selected local drive or folder" })).toBeNull();
    expect(screen.getByText(/Unavailable free · Unavailable used/)).toBeTruthy();
    expect(screen.getByText(/Optimized · client scan 1\.23 s/)).toBeTruthy();
  });

  it("opens folders, lists immediate files, and offers quarantine for an eligible file", async () => {
    const user = userEvent.setup();
    const users = scanResult.entries[0];
    const alice = scanResult.entries[1];
    const downloads = scanResult.entries[2];
    const oldFiles = scanResult.entries[3];
    const traceFile = {
      path: "C:\\Users\\alice\\Downloads\\old-files\\trace.log",
      parent_path: "C:\\Users\\alice\\Downloads\\old-files",
      volume_root: "C:\\",
      name: "trace.log",
      size_bytes: 20,
      depth: 5,
      kind: "FILE" as const,
      quarantinable: true,
    };
    mocks.scanStorage.mockResolvedValue(rootScanResult);
    mocks.scanStorageFolder.mockImplementation((_deviceId, scanId, path) => {
      const responseScanId = `${scanId}-next`;
      if (path === "C:\\Users") {
        return Promise.resolve(folderResult(responseScanId, [users, alice]));
      }
      if (path === "C:\\Users\\alice") {
        return Promise.resolve(folderResult(responseScanId, [alice, downloads]));
      }
      if (path === "C:\\Users\\alice\\Downloads") {
        return Promise.resolve(folderResult(responseScanId, [downloads, oldFiles]));
      }
      return Promise.resolve(folderResult(responseScanId, [oldFiles, traceFile]));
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

    await user.click(screen.getByRole("button", { name: "Scan mounted volumes" }));
    await user.click(await screen.findByRole("button", { name: "Users" }));
    await user.click(await screen.findByRole("button", { name: "alice" }));
    await user.click(await screen.findByRole("button", { name: "Downloads" }));
    await user.click(await screen.findByRole("button", { name: "old-files" }));
    expect(await screen.findByText("trace.log")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Scan folder/ })).toBeNull();

    await user.click(screen.getByRole("button", { name: "Quarantine file trace.log" }));
    await waitFor(() => expect(mocks.quarantineStorageEntry).toHaveBeenCalledWith(
      "device-1", "scan-1-next-next-next-next", "C:\\Users\\alice\\Downloads\\old-files\\trace.log",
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
    expect(screen.queryByRole("button", { name: "Scan mounted volumes" })).toBeNull();
  });
});
