import { afterEach, describe, expect, it, vi } from "vitest";
import { filesApi } from "../../../src/features/files/api";

describe("file upload API", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends large files as bounded sequential chunks", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        upload_id: "upload-id",
        chunk_size: 4,
      }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        id: "file-id",
        original_filename: "large.zip",
        file_size: 10,
        uploaded_at: "2026-12-30T00:00:00Z",
        expires_at: "2026-12-31T00:00:00Z",
        agent_version: null,
        status: "UPLOADED",
        error_code: null,
        message: null,
      }), { status: 200 }));
    const uploadedChunks: Blob[] = [];

    class FakeXMLHttpRequest {
      upload: { onprogress: ((event: { loaded: number }) => void) | null } = {
        onprogress: null,
      };
      onerror: (() => void) | null = null;
      onload: (() => void) | null = null;
      status = 0;
      responseText = "";

      open(method: string, url: string) {
        expect(method).toBe("PUT");
        expect(url).toMatch(/\/chunks\/\d+$/);
      }

      setRequestHeader() {}

      send(body: Blob) {
        uploadedChunks.push(body);
        this.upload.onprogress?.({ loaded: body.size });
        this.status = 200;
        this.onload?.();
      }
    }

    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("XMLHttpRequest", FakeXMLHttpRequest);
    const progress = vi.fn();
    const file = new File([new Uint8Array(10)], "large.zip");

    const results = await filesApi.upload([file], progress);

    expect(uploadedChunks.map((chunk) => chunk.size)).toEqual([4, 4, 2]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(results[0].status).toBe("UPLOADED");
    expect(progress).toHaveBeenLastCalledWith({
      percent: 100,
      bytesPerSecond: expect.any(Number),
    });
  });
});
