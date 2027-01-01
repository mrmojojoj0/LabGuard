import { afterEach, describe, expect, it, vi } from "vitest";
import { softwareApi } from "../../../src/features/software/api";

afterEach(() => vi.unstubAllGlobals());

describe("software discovery API paths", () => {
  it("calls the implemented repository search endpoint with encoded query and source", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ results: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await softwareApi.searchWingetRepository("Firefox & VLC", "winget");

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/software/discovery/search?query=Firefox%20%26%20VLC&source=winget",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("imports a discovered package through the existing catalog import endpoint", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ created: true }), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const body = {
      package_id: "Mozilla.Firefox", source: "winget", discovery_id: "discovery-1",
      supported_scopes: ["MACHINE"] as Array<"MACHINE" | "USER">,
    };

    await softwareApi.importWingetPackage(body);

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/software/discovery/import",
      expect.objectContaining({ method: "POST", body: JSON.stringify(body), credentials: "include" }),
    );
  });

  it("includes discovery and client IDs when fetching package details", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ package_id: "Vendor.Editor" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await softwareApi.wingetPackageDetails("Vendor.Editor", "discovery/1", "device&1");

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/software/discovery/package/Vendor.Editor?discovery_id=discovery%2F1&device_id=device%261",
      expect.objectContaining({ credentials: "include" }),
    );
  });
});
