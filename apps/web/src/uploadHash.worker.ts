import { canonicalUploadManifest, SOURCE_UPLOAD_CHUNK_BYTES, SourceUploadManifestSchema } from "@topomare/rockingest-core";

function hex(bytes: ArrayBuffer): string {
  return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

self.onmessage = async (event: MessageEvent<{ file: File; mediaType: string }>) => {
  try {
    const { file, mediaType } = event.data;
    const chunkSha256s: string[] = [];
    for (let offset = 0; offset < file.size; offset += SOURCE_UPLOAD_CHUNK_BYTES) {
      const bytes = await file.slice(offset, offset + SOURCE_UPLOAD_CHUNK_BYTES).arrayBuffer();
      chunkSha256s.push(hex(await crypto.subtle.digest("SHA-256", bytes)));
      self.postMessage({ type: "progress", percent: Math.floor(Math.min(offset + SOURCE_UPLOAD_CHUNK_BYTES, file.size) / file.size * 100) });
    }
    const manifest = SourceUploadManifestSchema.parse({ fileName: file.name, mediaType, sizeBytes: file.size,
      chunkSizeBytes: SOURCE_UPLOAD_CHUNK_BYTES, chunkSha256s });
    const manifestSha256 = hex(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonicalUploadManifest(manifest))));
    self.postMessage({ type: "complete", manifest, manifestSha256 });
  } catch (error) {
    self.postMessage({ type: "error", message: error instanceof Error ? error.message : "Source hashing failed." });
  }
};
