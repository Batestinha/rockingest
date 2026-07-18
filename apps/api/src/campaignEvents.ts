import type pg from "pg";

export type CampaignEventClient = Pick<pg.Pool | pg.PoolClient, "query">;

export interface CampaignEventInput {
  campaignId: string;
  iterationId?: string | null;
  sourceDocumentId?: string | null;
  ingestionRunId?: string | null;
  sourcePageId?: string | null;
  eventType: string;
  phase: string;
  status: string;
  message: string;
  payload?: Record<string, unknown>;
}

export async function recordCampaignEvent(
  client: CampaignEventClient,
  input: CampaignEventInput
): Promise<void> {
  await client.query(
    `
      INSERT INTO training_campaign_events (
        campaign_id,
        iteration_id,
        source_document_id,
        ingestion_run_id,
        source_page_id,
        event_type,
        phase,
        status,
        message,
        payload_json
      )
      VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb)
    `,
    [
      input.campaignId,
      input.iterationId ?? null,
      input.sourceDocumentId ?? null,
      input.ingestionRunId ?? null,
      input.sourcePageId ?? null,
      input.eventType,
      input.phase,
      input.status,
      input.message,
      JSON.stringify(input.payload ?? {})
    ]
  );
}
