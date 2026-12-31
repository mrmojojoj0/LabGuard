import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { FilesPage } from "../../../src/features/files/FilesPage";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  remove: vi.fn(),
  deliveries: vi.fn(),
  sendToDevices: vi.fn(),
  upload: vi.fn(),
  devices: vi.fn(),
  toast: vi.fn(),
}));

vi.mock("../../../src/features/files/api", () => ({
  filesApi: {
    list: mocks.list,
    remove: mocks.remove,
    deliveries: mocks.deliveries,
    sendToDevices: mocks.sendToDevices,
    upload: mocks.upload,
  },
}));
vi.mock("../../../src/features/devices/api", () => ({
  devicesApi: { list: mocks.devices },
}));
vi.mock("../../../src/features/auth/AuthProvider", () => ({
  useAuth: () => ({ admin: { role: "LAB_ADMIN" } }),
}));
vi.mock("../../../src/components/Toast", () => ({
  useToast: () => mocks.toast,
}));

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <FilesPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mocks.list.mockResolvedValue([]);
  mocks.remove.mockResolvedValue(undefined);
  mocks.deliveries.mockResolvedValue([]);
  mocks.sendToDevices.mockResolvedValue([]);
  mocks.upload.mockResolvedValue([]);
  mocks.devices.mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("file uploads", () => {
  it("queues selected files when crypto.randomUUID is unavailable", async () => {
    vi.stubGlobal("crypto", {});
    const { container } = renderPage();
    const file = new File(["installer"], "setup.msi", {
      type: "application/octet-stream",
    });

    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [file] },
    });

    expect(await screen.findByText("Upload queue")).toBeTruthy();
    expect(screen.getByText(/setup\.msi/)).toBeTruthy();
  });

  it("shows upload percentage and transfer speed", async () => {
    mocks.upload.mockImplementation((_files, onProgress) => {
      onProgress({ percent: 44, bytesPerSecond: 2 * 1024 * 1024 });
      return new Promise(() => {});
    });
    const { container } = renderPage();
    const file = new File(["installer"], "setup.msi", {
      type: "application/octet-stream",
    });

    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [file] },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Upload file" }));

    expect(await screen.findByText("2.0 MB/s · 44%")).toBeTruthy();
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("44");
  });
});
