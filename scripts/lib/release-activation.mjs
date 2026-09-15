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

export function assertRollbackHead(head, candidate, revert) {
  requireValue(head === candidate || (Boolean(revert) && head === revert),
    "rollback cannot overwrite a newer canonical commit");
}
