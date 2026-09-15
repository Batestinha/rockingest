import { constants } from "node:fs";
import { open, realpath } from "node:fs/promises";
import path from "node:path";
import { createHash } from "node:crypto";
import { z } from "zod";
import { decodeImageEvidence, verifyPixelDecoderKnownAnswer } from "./sourcePixelDecoder.js";
import { EvidenceReviewError, evidenceRow, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import { createSourceAssetCrop } from "./sourceAssetCrop.js";

export const SOURCE_ASSET_MAX_BYTES = 64 * 1024 * 1024;
export const SOURCE_ASSET_MAX_PIXELS = 25_000_000;
const AssetSchema = z.object({ id: z.string().uuid(), evidence_id: z.string().uuid(), storage_path: z.string().min(1),
  media_type: z.enum(["image/png", "image/jpeg", "image/webp"]), sha256: z.string().regex(/^[a-f0-9]{64}$/),
  byte_size: z.coerce.number().int().positive().max(SOURCE_ASSET_MAX_BYTES), width: z.number().int().positive(), height: z.number().int().positive(),
  source_document_id: z.string().uuid(), orientation_degrees: z.number(), source_to_crop: z.array(z.number()).length(6), source_locator: z.record(z.unknown())
}).strict().refine(value => value.width * value.height <= SOURCE_ASSET_MAX_PIXELS, "Source exceeds the bounded canonical decoder; create a reviewed crop first");
export type AttestationSourceAsset = z.infer<typeof AssetSchema>;
export async function loadAttestationSourceAsset(client: EvidenceClient, assetId: string): Promise<AttestationSourceAsset> {
  const row = evidenceRow((await client.query(`SELECT a.id,a.storage_path,a.media_type,e.id AS evidence_id,e.sha256,e.byte_size,e.width,e.height,
    e.source_document_id,e.orientation_degrees,e.source_to_crop,e.source_locator
    FROM source_assets a JOIN source_asset_evidence e ON e.source_asset_id=a.id WHERE a.id=$1`, [z.string().uuid().parse(assetId)])).rows);
  return AssetSchema.parse(row);
}
/** Bytes come only from the immutable source row, never from a request path or URL. */
export async function readSourceAssetBytes(storageRoot: string, asset: AttestationSourceAsset): Promise<Buffer> {
  try { return await readVerifiedSourceAsset(storageRoot, asset); }
  catch (error) {
    if (error instanceof EvidenceReviewError) throw error;
    throw new EvidenceReviewError(409, "source_bytes_unavailable", "The immutable source file is unavailable within the configured storage boundary");
  }
}
async function readVerifiedSourceAsset(storageRoot: string, asset: AttestationSourceAsset): Promise<Buffer> {
  const root = await realpath(storageRoot);
  const handle = await open(asset.storage_path, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const openedPath = await realpath(`/proc/self/fd/${handle.fd}`);
    const relative = path.relative(root, openedPath), before = await handle.stat();
    if (!before.isFile() || before.size !== asset.byte_size || before.size > SOURCE_ASSET_MAX_BYTES ||
        !relative || relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
      throw new EvidenceReviewError(409, "source_bytes_unavailable", "Source asset is outside the immutable bounded storage boundary");
    }
    const bytes = Buffer.allocUnsafe(asset.byte_size);
    let offset = 0;
    while (offset < bytes.length) {
      const result = await handle.read(bytes, offset, bytes.length - offset, offset);
      if (!result.bytesRead) throw new EvidenceReviewError(409, "source_bytes_changed", "Source asset ended before its sealed byte size");
      offset += result.bytesRead;
    }
    const after = await handle.stat();
    if (after.size !== before.size || after.mtimeMs !== before.mtimeMs || after.ctimeMs !== before.ctimeMs ||
        createHash("sha256").update(bytes).digest("hex") !== asset.sha256) {
      throw new EvidenceReviewError(409, "source_bytes_changed", "Source asset bytes differ from their immutable evidence");
    }
    return bytes;
  } finally { await handle.close(); }
}

export class SourceAssetAttestationService {
  private active = false;
  constructor(private readonly pool: EvidencePool, private readonly storageRoot: string) {}
  async crop(sourcePageId: string, input: unknown) {
    if (this.active) throw new EvidenceReviewError(429, "source_decoder_busy", "The bounded source decoder is occupied; retry this crop shortly");
    this.active = true;
    let client: Awaited<ReturnType<EvidencePool["connect"]>> | undefined;
    try {
      client = await this.pool.connect(); await client.query("BEGIN");
      await client.query("SET LOCAL lock_timeout='10s'");
      await client.query("SELECT pg_advisory_xact_lock(hashtext('rockingest-source-crops'))");
      const result = await createSourceAssetCrop(client, this.storageRoot, sourcePageId, input);
      await client.query("COMMIT"); return result;
    } catch (error) { await client?.query("ROLLBACK").catch(() => undefined); throw error; }
    finally { client?.release(); this.active = false; }
  }
  /** This bounded machine action does not create or replace a human Asset Stamp. */
  async attest(assetId: string) {
    if (this.active) throw new EvidenceReviewError(429, "source_decoder_busy", "The bounded source decoder is occupied; retry this asset shortly");
    this.active = true;
    let client: Awaited<ReturnType<EvidencePool["connect"]>> | undefined;
    try {
      client = await this.pool.connect();
      const asset = await loadAttestationSourceAsset(client, assetId);
      await verifyPixelDecoderKnownAnswer();
      const decoded = await decodeImageEvidence(await readSourceAssetBytes(this.storageRoot, asset), SOURCE_ASSET_MAX_PIXELS);
      if (decoded.mimeType !== asset.media_type || decoded.width !== asset.width || decoded.height !== asset.height) {
        throw new EvidenceReviewError(409, "source_decoder_mismatch", "Canonical orientation or dimensions differ from extraction; create matching immutable source evidence");
      }
      const values = [asset.id, asset.sha256, decoded.canonicalPixelSha256, decoded.pixelDecoderSha256, decoded.mimeType, asset.byte_size, decoded.width, decoded.height];
      await client.query(`INSERT INTO source_asset_pixel_attestations(source_asset_id,sha256,canonical_pixel_sha256,pixel_decoder_sha256,mime_type,byte_size,width,height)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(source_asset_id,pixel_decoder_sha256) DO NOTHING`, values);
      const attestation = evidenceRow((await client.query("SELECT * FROM source_asset_pixel_attestations WHERE source_asset_id=$1 AND pixel_decoder_sha256=$2", [asset.id, decoded.pixelDecoderSha256])).rows);
      if (attestation.sha256 !== asset.sha256 || attestation.canonical_pixel_sha256 !== decoded.canonicalPixelSha256 ||
          attestation.mime_type !== decoded.mimeType || Number(attestation.byte_size) !== asset.byte_size || attestation.width !== decoded.width || attestation.height !== decoded.height) {
        throw new EvidenceReviewError(409, "source_attestation_conflict", "Existing immutable pixel attestation differs from these verified bytes");
      }
      return { attestationId: String(attestation.id), assetId: asset.id, evidenceId: asset.evidence_id, sha256: asset.sha256,
        ...decoded, byteSize: asset.byte_size, orientationDegrees: asset.orientation_degrees,
        sourceToCrop: asset.source_to_crop, sourceLocator: asset.source_locator, sourceDocumentId: asset.source_document_id };
    } finally { client?.release(); this.active = false; }
  }
}
