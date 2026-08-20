import { readFile } from "node:fs/promises";
import { stdin } from "node:process";
import { applyCodexCandidateDecisionImport } from "./codexCandidateDecisions.js";
import { closeDb, pool } from "./db.js";

async function readStdin(): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of stdin) {
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  }
  return Buffer.concat(chunks).toString("utf-8");
}

function usage(): never {
  throw new Error("Usage: npm --workspace @topomare/rockingest-api run codex:candidates:import -- --file <path|->");
}

function fileArg(argv: string[]): string {
  const index = argv.indexOf("--file");
  if (index === -1) {
    usage();
  }
  const value = argv[index + 1];
  if (!value) {
    usage();
  }
  return value;
}

async function main(): Promise<void> {
  const file = fileArg(process.argv.slice(2));
  const raw = file === "-" ? await readStdin() : await readFile(file, "utf-8");
  const result = await applyCodexCandidateDecisionImport(pool, JSON.parse(raw));
  console.log(JSON.stringify(result, null, 2));
}

main()
  .catch((error) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
