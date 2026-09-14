#!/usr/bin/env node
import { readFile } from "node:fs/promises";
import { validateLocalInventory, validateLocalImageReceipt, requireValue, sha256 } from "./lib/local-release-contract.mjs";
import { validateVerification } from "./lib/local-verification.mjs";
const [inventoryFile, evidenceFile, role, principal] = process.argv.slice(2);
try {
  const inventory = validateLocalInventory(JSON.parse(await readFile(inventoryFile, "utf8")));
  const evidence = await readFile(evidenceFile);
  if (role) validateLocalImageReceipt(JSON.parse(evidence), inventory, role, principal);
  else {
    const configuration = JSON.parse(await readFile("/etc/topomare/rockingest/local-release.json", "utf8"));
    requireValue(inventory.registry === configuration.registry, "release registry differs from the installed authority");
    const report = JSON.parse(evidence);
    requireValue(sha256(evidence) === inventory.verificationSha256, "release verification evidence invalid");
    validateVerification(report, inventory.source);
  }
} catch (error) { process.stderr.write(`${error.message}\n`); process.exitCode = 1; }
