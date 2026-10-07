// Capture history is retained after maintenance cleanup. It must not supply an
// available snapshot or a current document.
export function availableWebSnapshotSql(alias: string): string {
  if (!/^[a-z][a-z0-9_]*$/u.test(alias)) throw new Error('Invalid internal snapshot alias');
  return `NOT EXISTS(SELECT 1 FROM source_snapshot_maintenance_discards discarded
    WHERE discarded.snapshot_id=${alias}.id)`;
}
