import { canonicalJson, requireValue, validateLocalInventory } from "./local-release-contract.mjs";

export function applicationRuntimeForInventory(inventory) {
  validateLocalInventory(inventory);
  return { cutoverPhase: inventory.cutoverPhase, migrationCeiling: inventory.migrationCeiling };
}

// A release authority may resume its own transition. It may never reactivate
// an old coordinated set over work another release manager has since enabled.
export function assertActivationOwner(current, previous, target) {
  const same = expected => current.releaseSetId === expected.releaseSetId &&
    canonicalJson(current.services) === canonicalJson(expected.services);
  requireValue(same(previous) || same(target), "active coordinated release changed during local delivery");
  return same(target) ? "target" : "previous";
}

export function assertPreparedActivationRebase(current, previous, target, candidateCommit) {
  const service = (release, name) => {
    const matches = release.services.filter(item => item.name === name);
    requireValue(matches.length === 1, `coordinated release must contain one ${name} service`);
    return matches[0];
  };
  const withoutRockingest = release => release.services.filter(item => item.name !== "rockingest");
  requireValue(canonicalJson(service(current, "rockingest")) ===
    canonicalJson(service(previous, "rockingest")),
  "Rockingest changed during prepared activation rebase");
  requireValue(canonicalJson(withoutRockingest(target)) === canonicalJson(withoutRockingest(previous)),
    "prepared Rockingest target does not preserve its original coordinated base");
  requireValue(service(target, "rockingest").source?.commit === candidateCommit,
    "prepared Rockingest target does not select the verified candidate");
  return true;
}

export function assertRollbackHead(head, candidate, revert) {
  requireValue(head === candidate || (Boolean(revert) && head === revert),
    "rollback cannot overwrite a newer canonical commit");
}
