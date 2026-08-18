export type QueryClient = {
  query: (statement: string, values?: unknown[]) => Promise<{ rowCount: number | null; rows: Record<string, unknown>[] }>;
};

function requireRow(rows: Record<string, unknown>[]): Record<string, unknown> {
  const row = rows[0];
  if (!row) {
    throw new Error("Expected database row was not returned.");
  }
  return row;
}

export async function findOrCreateReviewer(
  client: QueryClient,
  input: { reviewerName: string; reviewerEmail?: string; topomareUserId?: string }
): Promise<Record<string, unknown>> {
  if (input.topomareUserId) {
    const reviewer = await client.query(
      `
        INSERT INTO reviewers (id, display_name, email)
        VALUES ($1, $2, $3)
        ON CONFLICT (id) DO UPDATE
        SET display_name = EXCLUDED.display_name
        RETURNING id, display_name AS "displayName", email
      `,
      [input.topomareUserId, input.reviewerName, input.reviewerEmail ?? null]
    );
    return requireRow(reviewer.rows);
  }
  if (input.reviewerEmail) {
    const existing = await client.query(
      `
        SELECT id, display_name AS "displayName", email
        FROM reviewers
        WHERE lower(email) = lower($1)
        ORDER BY created_at ASC
        LIMIT 1
      `,
      [input.reviewerEmail]
    );
    if (existing.rowCount) {
      return requireRow(existing.rows);
    }
  } else {
    const existing = await client.query(
      `
        SELECT id, display_name AS "displayName", email
        FROM reviewers
        WHERE lower(display_name) = lower($1) AND email IS NULL
        ORDER BY created_at ASC
        LIMIT 1
      `,
      [input.reviewerName]
    );
    if (existing.rowCount) {
      return requireRow(existing.rows);
    }
  }

  const reviewer = await client.query(
    `
      INSERT INTO reviewers (display_name, email)
      VALUES ($1, $2)
      RETURNING id, display_name AS "displayName", email
    `,
    [input.reviewerName, input.reviewerEmail ?? null]
  );
  return requireRow(reviewer.rows);
}
