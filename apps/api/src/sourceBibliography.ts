import { EvidenceReviewError, evidenceRow, registerEvidenceCitation, type EvidenceClient } from "./evidenceReviewStore.js";

export function bibliographyCandidates(text: string): Record<string, string[]> {
  const lines = text.slice(0, 64_000).split(/\r?\n/u).map((line) => line.trim()).filter(Boolean).slice(0, 512);
  const select = (pattern: RegExp) => [...new Set(lines.flatMap((line) => { const found = pattern.exec(line); return found?.[1] ? [found[1].trim().slice(0, 500)] : []; }))].slice(0, 20);
  return {
    titleCandidates: select(/^(?:title|t[ií]tulo)\s*[:=]\s*(.{1,500})$/iu),
    authorCandidates: select(/^(?:authors?|autores?|by|por)\s*[:=]\s*(.{1,500})$/iu),
    publisherCandidates: select(/^(?:publisher|published by|editora|editor)\s*[:=]\s*(.{1,500})$/iu),
    editionLabelCandidates: select(/^(.{0,80}\b(?:edi[cç][aã]o|edition)\b.{0,100})$/iu),
    dateTextCandidates: select(/^((?:©|copyright|publicado|published|edi[cç][aã]o|edition).{0,120}\b(?:19|20)\d{2}\b.{0,30})$/iu)
  };
}

/** Extracted bibliography is a proposal. Only edition assertion endpoints can confirm a date. */
export async function collectBibliographyEvidence(client: EvidenceClient, runId: string): Promise<Record<string, unknown>[]> {
  const run = evidenceRow((await client.query("SELECT source_document_id,rockingest_page_adjudications_complete(id) AS ready FROM ingestion_runs WHERE id=$1", [runId])).rows);
  if (!run.ready) throw new EvidenceReviewError(409, "ocr_adjudications_pending", "Bibliography extraction waits for complete source OCR adjudications");
  const prior = (await client.query(`SELECT b.id,b.payload_json AS payload,b.citation_ids AS "citationIds" FROM source_bibliography_observations b
    JOIN extraction_artifacts a ON a.id=b.extraction_artifact_id WHERE a.ingestion_run_id=$1 AND a.artifact_type='source_bibliography_v1' AND a.extractor_version='1'`, [runId])).rows;
  if (prior.length) return prior;
  const pages = (await client.query(`SELECT id,page_number,left(text_content,64000) AS text FROM source_pages WHERE ingestion_run_id=$1
    ORDER BY page_number,id LIMIT 8`, [runId])).rows;
  const results: Record<string, unknown>[] = [];
  for (const page of pages) {
    const payload = bibliographyCandidates(String(page.text ?? ""));
    if (Object.values(payload).every((values) => values.length === 0)) continue;
    const artifact = evidenceRow((await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
      VALUES($1,$2,'source_bibliography_v1','bounded_source_bibliography','1',$3::jsonb) RETURNING id`, [runId, page.id,
      JSON.stringify({ schemaVersion: "source_bibliography_v1", sourceDocumentId: run.source_document_id, sourcePageId: page.id, ...payload })])).rows);
    const citation = await registerEvidenceCitation(client, { sourceDocumentId: String(run.source_document_id), sourcePageId: String(page.id), extractionArtifactId: String(artifact.id),
      citation: { pageNumber: Number(page.page_number), sourceLocator: { kind: "bibliography_labels", extractionVersion: "1" }, sourceText: Object.values(payload).flat().join("\n") } });
    results.push(evidenceRow((await client.query(`INSERT INTO source_bibliography_observations(source_document_id,extraction_artifact_id,payload_json,citation_ids,origin)
      VALUES($1,$2,$3::jsonb,$4,'deterministic') RETURNING id,payload_json AS payload,citation_ids AS "citationIds"`,
    [run.source_document_id, artifact.id, JSON.stringify(payload), [citation]])).rows));
  }
  return results;
}
