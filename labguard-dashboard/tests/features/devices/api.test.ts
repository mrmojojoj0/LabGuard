import { afterEach, expect, it, vi } from "vitest";
import { devicesApi } from "../../../src/features/devices/api";

afterEach(() => vi.unstubAllGlobals());

it("keeps Remote Desktop stop requests alive during page navigation", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", fetchMock);

  await devicesApi.stopRemoteDesktop("device-1", "session-1");

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/devices/device-1/remote-desktop/session-1/stop",
    expect.objectContaining({
      method: "POST",
      body: "{}",
      credentials: "include",
      keepalive: true,
    }),
  );
});
