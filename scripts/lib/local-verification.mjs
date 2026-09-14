import { COMMIT, HASH, requireValue, validSource } from "./local-release-contract.mjs";

export const RELEASE_CHECKS = Object.freeze([
  "typecheck", "lint", "build", "js-tests", "worker-tests", "capture-tests",
  "provider-contracts", "protected-tests", "database-roles", "database-secrets", "backup-restore",
  "browser-runtime", "codex-runtime-boundary", "upload-memory",
  ...["database", "api", "web", "gateway", "ingestion", "web-capture", "automation"].map(role => `image-scan-${role}`),
]);

export function validateVerification(report, source, { parser = false } = {}) {
  requireValue(report?.schemaVersion === "rockingest.local-verification.v1" && report.ok === true &&
    validSource(report.source) && report.source.commit === source.commit && report.source.tree === source.tree &&
    COMMIT.test(report.baseCommit) && report.protectedBaseline === true && report.triggerFixed === true &&
    Array.isArray(report.checks), "candidate has no successful independent verification");
  const names = new Set();
  for (const check of report.checks) {
    requireValue(check?.ok === true && typeof check.name === "string" && !names.has(check.name) &&
      check.exitCode === 0 && HASH.test(check.logSha256), "invalid or duplicate release check evidence");
    names.add(check.name);
  }
  for (const name of [...RELEASE_CHECKS, ...(parser ? ["trigger-baseline", "trigger-eval"] : [])]) {
    requireValue(names.has(name), `missing required release check: ${name}`);
  }
  return report;
}
