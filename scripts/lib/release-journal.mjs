import { constants } from "node:fs";
import { open, rename, rm } from "node:fs/promises";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { canonicalJson, requireValue } from "./local-release-contract.mjs";

export async function readBoundedJson(filename, maximumBytes = 2 * 1024 * 1024) {
  const handle = await open(filename, constants.O_RDONLY | constants.O_NOFOLLOW);
  try {
    const before = await handle.stat();
    requireValue(before.isFile() && before.nlink === 1 && before.size > 0 && before.size <= maximumBytes,
      "unsafe or oversized release record");
    // A fixed-size read also bounds input from a concurrently growing file.
    const contents = Buffer.alloc(before.size);
    let offset = 0;
    while (offset < contents.length) {
      const result = await handle.read(contents, offset, contents.length - offset, offset);
      requireValue(result.bytesRead > 0, "release record was truncated");
      offset += result.bytesRead;
    }
    const after = await handle.stat();
    requireValue(before.size === after.size && before.mtimeMs === after.mtimeMs, "release record changed during read");
    try { return JSON.parse(contents); }
    catch { throw new Error("release record contains invalid JSON"); }
  } finally { await handle.close(); }
}

export async function atomicJson(filename, value) {
  return atomicBytes(filename, `${canonicalJson(value)}\n`);
}
export async function atomicBytes(filename, contents) {
  const pending = path.join(path.dirname(filename), `.${path.basename(filename)}-${randomUUID()}`);
  const handle = await open(pending, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL, 0o600);
  try {
    await handle.writeFile(contents);
    await handle.sync();
  } finally { await handle.close(); }
  try {
    await rename(pending, filename);
    const directory = await open(path.dirname(filename), constants.O_RDONLY);
    try { await directory.sync(); } finally { await directory.close(); }
  } finally { await rm(pending, { force: true }); }
}

// Side effects are deliberately injected: tests interrupt every durable phase,
// including the gap between Git's CAS and the database receipt.
export async function runPromotion(job, actions) {
  const checkpoint = async (phase, fields = {}) => {
    Object.assign(job, fields, { phase });
    await actions.save(job);
  };
  if (["deployed", "rejected", "rolled_back"].includes(job.phase)) return job;
  try {
    if (job.phase === "queued") {
      await actions.checkBase(job);
      const built = await actions.verify(job);
      await checkpoint("verified", { built });
    }
    if (job.phase === "verified") {
      await actions.checkBase(job);
      await actions.checkCancellation(job);
      await checkpoint("promoting");
    }
    if (job.phase === "promoting") {
      const current = await actions.head();
      if (current === job.request.baseCommit) await actions.merge(job);
      else requireValue(current === job.request.candidateCommit, "stale_parser_base");
      await checkpoint("promoted");
    }
    if (job.phase === "promoted") {
      // The database write is idempotent; a crash before this point leaves an
      // unambiguous canonical Git commit and a verified, retained journal.
      await actions.recordMerged(job);
      await checkpoint("deploying");
    }
    if (job.phase === "deploying") {
      await actions.deploy(job);
      await checkpoint("deployed");
    }
    if (job.phase === "rolling_back") {
      await actions.rollback(job);
      await checkpoint("rolled_back");
    }
    return job;
  } catch (error) {
    if (error.exitCode === 75 || error.simulatedProcessExit) throw error;
    if (job.phase === "rolling_back") throw error;
    const current = await actions.head();
    const didMerge = ["promoted", "deploying", "rolling_back"].includes(job.phase) ||
      (job.phase === "promoting" && current === job.request.candidateCommit);
    if (didMerge) {
      await checkpoint("rolling_back", { error: error.message });
      await actions.rollback(job); // If this fails, leave the journal here and pause.
      await checkpoint("rolled_back");
    } else {
      await actions.reject(job, error);
      await checkpoint("rejected", { error: error.message });
    }
    return job;
  }
}
