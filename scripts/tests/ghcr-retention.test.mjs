import assert from "node:assert/strict";
import test from "node:test";
import { parseProtectedDigests, selectDeletableVersions } from "../ghcr-retention.mjs";

function version(id, digestCharacter, daysOld, tags = [`rockingest-${String(id).padStart(40, "0")}`]) {
  return {
    id,
    name: `sha256:${digestCharacter.repeat(64)}`,
    created_at: new Date(Date.parse("2026-09-03T00:00:00Z") - daysOld * 86_400_000).toISOString(),
    metadata: { container: { tags } }
  };
}

test("GHCR retention keeps 30 days, the newest two, protected digests, and untagged graph children", () => {
  const versions = [
    version(1, "1", 1),
    version(2, "2", 2),
    version(3, "3", 31),
    version(4, "4", 40),
    version(5, "5", 60, []),
    version(6, "6", 60, ["unrelated-tag"])
  ];
  const protectedDigests = parseProtectedDigests(JSON.stringify([`sha256:${"4".repeat(64)}`]));
  assert.deepEqual(
    selectDeletableVersions(versions, protectedDigests, new Date("2026-09-03T00:00:00Z"))
      .map((item) => item.id),
    [3]
  );
});

test("GHCR retention refuses malformed protection state", () => {
  assert.throws(() => parseProtectedDigests("not-json"), /not JSON/u);
  assert.throws(() => parseProtectedDigests('["latest"]'), /exact sha256/u);
});
