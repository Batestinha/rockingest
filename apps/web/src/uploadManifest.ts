import { SourceUploadManifestSchema, type SourceUploadManifest } from "@topomare/rockingest-core";

export async function hashSourceUpload(file: File, mediaType: string, onProgress: (percentage: number) => void,
  signal?: AbortSignal): Promise<{ manifest: SourceUploadManifest; manifestSha256: string }> {
  signal?.throwIfAborted();
  const worker = new Worker(new URL("./uploadHash.worker.ts", import.meta.url), { type: "module" });
  return new Promise((resolve, reject) => {
    const cleanup = () => { worker.terminate(); signal?.removeEventListener("abort", abort); };
    const abort = () => { cleanup(); reject(new DOMException("Upload paused.", "AbortError")); };
    signal?.addEventListener("abort", abort, { once: true });
    worker.onerror = () => { cleanup(); reject(new Error("Could not read the source for integrity checks.")); };
    worker.onmessage = (event: MessageEvent<Record<string, unknown>>) => {
      if (event.data.type === "progress") onProgress(Number(event.data.percent));
      else if (event.data.type === "complete") {
        cleanup();
        const parsed = SourceUploadManifestSchema.safeParse(event.data.manifest);
        if (parsed.success && typeof event.data.manifestSha256 === "string" && /^[a-f0-9]{64}$/u.test(event.data.manifestSha256)) {
          resolve({ manifest: parsed.data, manifestSha256: event.data.manifestSha256 });
        } else reject(new Error("Invalid source checksum manifest."));
      } else if (event.data.type === "error") { cleanup(); reject(new Error(String(event.data.message))); }
    };
    worker.postMessage({ file, mediaType });
  });
}
