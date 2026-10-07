import { constants } from "node:fs";
import { link, mkdir, open, realpath, unlink } from "node:fs/promises";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";
import sharp from "sharp";
import { z } from "zod";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { EvidenceReviewError, evidenceHash, evidenceRow, type EvidenceClient } from "./evidenceReviewStore.js";

const MAX_BYTES = 64 * 1024 * 1024, MAX_PIXELS = 25_000_000;
export const SourceAssetCropRequestSchema = z.object({ requestId: z.string().uuid(),
  rectangle: z.object({ x: z.number().int().nonnegative(), y: z.number().int().nonnegative(),
    width: z.number().int().positive(), height: z.number().int().positive() }).strict(),
  orientationDegrees: z.union([z.literal(0), z.literal(90), z.literal(180), z.literal(270)])
}).strict().refine(value => value.rectangle.width * value.rectangle.height <= MAX_PIXELS, "Crop exceeds 25 megapixels");

/** Pixel-centre coordinates: x'=a*x+b*y+c, y'=d*x+e*y+f. Rotations are clockwise. */
export function sourceCropTransform(rectangle: { x: number; y: number; width: number; height: number }, angle: 0 | 90 | 180 | 270): number[] {
  const { x, y, width, height } = rectangle;
  if (angle === 90) return [0, -1, y + height - 1, 1, 0, -x];
  if (angle === 180) return [-1, 0, x + width - 1, 0, -1, y + height - 1];
  if (angle === 270) return [0, 1, -y, -1, 0, x + width - 1];
  return [1, 0, -x, 0, 1, -y];
}
async function boundedPage(storageRoot: string, filename: string): Promise<Buffer> {
  try { return await verifiedPage(storageRoot, filename); }
  catch (error) {
    if (error instanceof EvidenceReviewError) throw error;
    throw new EvidenceReviewError(409, "crop_source_unavailable", "The immutable source page is unavailable within the configured storage boundary");
  }
}
async function verifiedPage(storageRoot: string, filename: string): Promise<Buffer> {
  const root = await realpath(storageRoot), handle = await open(filename, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const relative = path.relative(root, await realpath(`/proc/self/fd/${handle.fd}`)), before = await handle.stat();
    if (!before.isFile() || !relative || relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative) || before.size <= 0 || before.size > MAX_BYTES) {
      throw new EvidenceReviewError(409, "crop_source_unavailable", "Page image must be a bounded immutable file inside source storage");
    }
    const buffer = Buffer.allocUnsafe(before.size); let offset = 0;
    while (offset < buffer.length) {
      const result = await handle.read(buffer, offset, buffer.length - offset, offset);
      if (!result.bytesRead) throw new EvidenceReviewError(409, "crop_source_changed", "Page image ended before its declared size");
      offset += result.bytesRead;
    }
    const after = await handle.stat();
    if (after.size !== before.size || after.mtimeMs !== before.mtimeMs || after.ctimeMs !== before.ctimeMs) throw new EvidenceReviewError(409, "crop_source_changed", "Page image changed while reading");
    return buffer;
  } finally { await handle.close(); }
}
async function storeCrop(storageRoot: string, bytes: Buffer, sha256: string): Promise<string> {
  const root = await realpath(storageRoot), directory = path.join(root, "derived", "source-crops");
  await mkdir(directory, { recursive: true, mode: 0o750 });
  if (await realpath(directory) !== directory) throw new EvidenceReviewError(409, "crop_storage_invalid", "Crop destination contains a symbolic link");
  const filename = path.join(directory, `${sha256}.png`), temporary = path.join(directory, `.pending-${randomUUID()}`);
  const handle = await open(temporary, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o440);
  try { await handle.writeFile(bytes); await handle.sync(); } finally { await handle.close(); }
  try {
    try { await link(temporary, filename); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error; }
    const existing = await boundedPage(root, filename);
    if (createHash("sha256").update(existing).digest("hex") !== sha256) throw new EvidenceReviewError(409, "crop_storage_conflict", "Existing immutable crop has a different byte hash");
  } finally { await unlink(temporary).catch(() => undefined); }
  return filename;
}
export async function createSourceAssetCrop(client: EvidenceClient, storageRoot: string, sourcePageId: string, input: unknown) {
  const request = SourceAssetCropRequestSchema.parse(input), id = z.string().uuid().parse(sourcePageId), requestHash = evidenceHash({ sourcePageId: id, request });
  const prior = (await client.query("SELECT * FROM source_asset_crop_requests WHERE request_id=$1", [request.requestId])).rows[0];
  if (prior) {
    if (prior.request_sha256 !== requestHash) throw new EvidenceReviewError(409, "idempotency_conflict", "Crop request ID already identifies different pixels or orientation");
    return prior.result_json;
  }
  const page = evidenceRow((await client.query(`SELECT p.*,d.sha256 AS source_document_sha256
    FROM source_pages p JOIN source_documents d ON d.id=p.source_document_id WHERE p.id=$1`, [id])).rows);
  if (typeof page.image_storage_path !== "string" || !page.ingestion_run_id) throw new EvidenceReviewError(409, "crop_page_not_ready", "Source page requires an immutable rendered image and ingestion run");
  const original = await boundedPage(storageRoot, page.image_storage_path), originalSha256 = createHash("sha256").update(original).digest("hex");
  const metadata = await sharp(original, { failOn: "warning", limitInputPixels: MAX_PIXELS, sequentialRead: true }).metadata();
  if (!["png", "jpeg", "webp"].includes(metadata.format ?? "") || (metadata.pages ?? 1) !== 1 || (metadata.orientation ?? 1) !== 1 ||
      !metadata.width || !metadata.height || metadata.width !== page.width || metadata.height !== page.height) {
    throw new EvidenceReviewError(409, "crop_page_shape_mismatch", "Rendered page dimensions or orientation differ from immutable source evidence");
  }
  const { x, y, width, height } = request.rectangle;
  if (x + width > metadata.width || y + height > metadata.height) throw new EvidenceReviewError(400, "crop_outside_page", "Crop rectangle exceeds the source page");
  // Sharp applies rotation before extraction in one pipeline. Materialize the exact crop first, then rotate that bounded crop.
  const cropped = await sharp(original, { failOn: "warning", limitInputPixels: MAX_PIXELS, sequentialRead: true })
    .extract({ left: x, top: y, width, height }).png().toBuffer();
  const rotated = await sharp(cropped, { failOn: "warning", limitInputPixels: MAX_PIXELS }).rotate(request.orientationDegrees).png().toBuffer({ resolveWithObject: true });
  if (rotated.data.length > MAX_BYTES) throw new EvidenceReviewError(409, "crop_output_bound", "Lossless crop exceeds 64 MiB; select a smaller rectangle");
  const sha256 = createHash("sha256").update(rotated.data).digest("hex"), filename = await storeCrop(storageRoot, rotated.data, sha256);
  const sourceToCrop = sourceCropTransform(request.rectangle, request.orientationDegrees);
  const existing = (await client.query(`SELECT source_asset_id,id FROM source_asset_evidence
    WHERE ingestion_run_id=$1 AND source_page_id=$2 AND sha256=$3 AND source_to_crop=$4::jsonb`, [page.ingestion_run_id, id, sha256, JSON.stringify(sourceToCrop)])).rows[0];
  const assetId = existing ? String(existing.source_asset_id) : request.requestId, evidenceId = existing ? String(existing.id) : randomUUID();
  const sourceLocator = { documentId: page.source_document_id, sourcePageId: id, pageNumber: page.page_number,
    sourceDocumentSha256: page.source_document_sha256, pageImageSha256: originalSha256,
    sourcePixelBox: [x, y, x + width, y + height], cropRequest: request, transformCoordinates: "pixel_centres" };
  if (!existing) {
    await client.query(`INSERT INTO source_assets(id,source_document_id,source_page_id,asset_type,media_type,storage_path,metadata)
      VALUES($1,$2,$3,'source_picture','image/png',$4,$5::jsonb)`, [assetId, page.source_document_id, id, filename, JSON.stringify({ sha256, sourceLocator })]);
    await client.query(`INSERT INTO source_asset_evidence(id,source_asset_id,ingestion_run_id,source_document_id,source_page_id,
      sha256,original_sha256,byte_size,width,height,orientation_degrees,source_to_crop,source_locator)
      VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::jsonb,$13::jsonb)`, [evidenceId, assetId, page.ingestion_run_id, page.source_document_id, id,
      sha256, originalSha256, rotated.data.length, rotated.info.width, rotated.info.height, request.orientationDegrees, JSON.stringify(sourceToCrop), JSON.stringify(sourceLocator)]);
  }
  const bound = evidenceRow((await client.query("SELECT * FROM source_asset_evidence WHERE source_asset_id=$1", [assetId])).rows);
  if (bound.original_sha256 !== originalSha256 || bound.sha256 !== sha256 || bound.width !== rotated.info.width || bound.height !== rotated.info.height) {
    throw new EvidenceReviewError(409, "crop_evidence_conflict", "Existing immutable crop does not match this exact source page and transform");
  }
  const result = { assetId, evidenceId, sourceDocumentId: page.source_document_id, sourcePageId: id, sha256, originalSha256,
    mimeType: "image/png", byteSize: Number(bound.byte_size), width: bound.width, height: bound.height,
    orientationDegrees: bound.orientation_degrees, sourceToCrop: bound.source_to_crop, sourceLocator: bound.source_locator };
  await client.query(`INSERT INTO source_asset_crop_requests(request_id,source_page_id,source_asset_id,request_sha256,request_json,result_json)
    VALUES($1,$2,$3,$4,$5::jsonb,$6::jsonb)`, [request.requestId, id, assetId, requestHash, canonicalJson({ sourcePageId: id, request }), canonicalJson(result)]);
  return result;
}
