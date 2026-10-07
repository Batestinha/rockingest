/**
 * Historical rows may carry this marker from releases that allowed original
 * deletion. New releases expose no deletion operation, but must continue to
 * fail closed when such a row is encountered.
 */
export function documentOriginalAvailable(metadata: unknown): boolean {
  return !(
    metadata
    && typeof metadata === "object"
    && !Array.isArray(metadata)
    && Object.prototype.hasOwnProperty.call(metadata, "originalDeletedAt")
  );
}
