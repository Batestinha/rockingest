import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SOURCE_UPLOAD_CHUNK_BYTES, type SourceUploadManifest } from "@topomare/rockingest-core";
import { cancelDocumentUpload, MAX_UPLOAD_BYTES, uploadDocument } from "./api.js";
import { hashSourceUpload } from "./uploadManifest.js";

vi.mock("./uploadManifest.js", () => ({ hashSourceUpload: vi.fn() }));
const uploadId = "11111111-1111-4111-8111-111111111111";
const documentId = "22222222-2222-4222-8222-222222222222";
const manifestSha256 = "a".repeat(64);
const storage = new Map<string, string>();
const manifest: SourceUploadManifest = { fileName: "guide.pdf", mediaType: "application/pdf", sizeBytes: 12,
  chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES, chunkSha256s: ["b".repeat(64)] };
const file = new File(["%PDF-content"], "guide.pdf", { lastModified: 1, type: "application/pdf" });
const uploaded = { document: { id: documentId, originalFilename: "guide.pdf", mediaType: "application/pdf", sha256: "c".repeat(64),
  sourceRights: "unknown", sourceKind: "file_upload", status: "queued", createdAt: "2026-09-15T00:00:00Z", updatedAt: "2026-09-15T00:00:00Z" },
  ingestionRun: null, reusedExisting: false };
const checkpoint = (requestId: string, committedBytes = 0) => ({ uploadId, requestId, manifestSha256,
  sizeBytes: file.size, chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES, committedBytes, status: "active", expiresAt: "2026-09-16T00:00:00Z" });
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });

beforeEach(() => {
  storage.clear();
  vi.stubGlobal("document", { cookie: "__Host-topomare-csrf=csrf" });
  vi.stubGlobal("localStorage", { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => storage.set(key, value), removeItem: (key: string) => storage.delete(key) });
  vi.mocked(hashSourceUpload).mockResolvedValue({ manifest, manifestSha256 });
});
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

it("uploads bounded chunks with CSRF and resumes from the server after a lost chunk response", async () => {
  let requestId = "";
  let chunks = 0;
  let resumed = false;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    expect(init.credentials).toBe("same-origin");
    expect(init.headers ?? {}).not.toHaveProperty("authorization");
    if (url.endsWith("/uploads")) {
      const payload = JSON.parse(String(init.body));
      requestId = payload.requestId;
      expect(payload.manifest).toEqual(manifest);
      return json(checkpoint(requestId));
    }
    if (url.includes("/chunks/")) {
      chunks++;
      expect(init.headers).toMatchObject({ "x-topomare-csrf": "csrf", "x-upload-sha256": manifest.chunkSha256s[0] });
      expect(init.body).toBeInstanceOf(Blob);
      throw new TypeError("connection lost after commit");
    }
    if (url.endsWith(uploadId)) { resumed = true; return json(checkpoint(requestId, file.size)); }
    if (url.endsWith("/complete")) return json(uploaded);
    throw new Error(`Unexpected request ${url}`);
  });
  vi.stubGlobal("fetch", fetcher);
  await expect(uploadDocument(file)).rejects.toThrow("connection lost");
  expect(storage.size).toBe(1);
  expect((await uploadDocument(file)).document.id).toBe(documentId);
  expect(resumed).toBe(true);
  expect(chunks).toBe(1);
  expect(hashSourceUpload).toHaveBeenCalledTimes(2);
  expect(storage.size).toBe(0);
});

it("does not resume a different source manifest and keeps oversized files out of hashing", async () => {
  const key = `rockingest.upload.v1:${JSON.stringify([file.name, file.size, file.lastModified])}`;
  storage.set(key, JSON.stringify({ uploadId, requestId: documentId, manifestSha256: "d".repeat(64) }));
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    expect(url).toBe("/api/workspace/v1/uploads");
    expect(JSON.parse(String(init.body)).requestId).not.toBe(documentId);
    return json({ error: "test stop" }, 507);
  });
  vi.stubGlobal("fetch", fetcher);
  await expect(uploadDocument(file)).rejects.toThrow("test stop");
  vi.mocked(hashSourceUpload).mockClear();
  const oversized = { size: MAX_UPLOAD_BYTES + 1 } as File;
  await expect(uploadDocument(oversized)).rejects.toThrow("10,000,000,000");
  expect(hashSourceUpload).not.toHaveBeenCalled();
});

it("cancels the persisted session without requiring the original tab's memory", async () => {
  const key = `rockingest.upload.v1:${JSON.stringify([file.name, file.size, file.lastModified])}`;
  storage.set(key, JSON.stringify({ uploadId, requestId: documentId, manifestSha256 }));
  const fetcher = vi.fn(async () => json({ ...checkpoint(documentId), status: "cancelled" }));
  vi.stubGlobal("fetch", fetcher);
  await cancelDocumentUpload(file);
  expect(fetcher).toHaveBeenCalledWith(`/api/workspace/v1/uploads/${uploadId}/cancel`, expect.objectContaining({ method: "POST" }));
  expect(storage.size).toBe(0);
});
