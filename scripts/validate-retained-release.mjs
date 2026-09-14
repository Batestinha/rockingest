#!/usr/bin/env node
import { readFile } from "node:fs/promises";
import { releaseTargets, validateInventoryShape, validateRetainedImageReceipt } from "./release-build-contract.mjs";
const [inventoryFile, receiptFile, role, ...extra] = process.argv.slice(2);
try {
  if (extra.length || !inventoryFile || !receiptFile || !role) throw new Error("exact retained inventory, receipt and role required");
  const inventory = validateInventoryShape(JSON.parse(await readFile(inventoryFile, "utf8")), { retainedLocal: true });
  if (inventory.schemaVersion !== "rockingest.oci-release-inventory.v3") throw new Error("only historical V3 may use retained legacy receipts");
  const target = releaseTargets.find(item => item.role === role);
  if (!target) throw new Error("unknown retained image role");
  validateRetainedImageReceipt(JSON.parse(await readFile(receiptFile, "utf8")), target,
    inventory.artifacts.find(item => item.role === role), inventory.source);
} catch (error) { process.stderr.write(`${error.message}\n`); process.exitCode = 1; }
