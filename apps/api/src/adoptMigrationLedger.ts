import { writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import pg from "pg";
import {
  applyMigrationAdoption,
  createMigrationAdoptionPlanArtifact,
  parseMigrationAdoptionApproval,
  parseMigrationAdoptionPlan,
  readStrictArtifact
} from "./migrationAdoption.js";
import { findMigrationDirectory } from "./migrationLedger.js";

const { Pool } = pg;

interface ParsedArguments {
  command: "apply" | "plan";
  options: Map<string, string>;
}

function usage(): string {
  return [
    "Usage:",
    "  npm run db:migration-ledger:adopt -- plan --output <plan.json>",
    "  npm run db:migration-ledger:adopt -- apply --plan <plan.json> --approval <approval.json> --approval-sha256 <digest>",
    "",
    "CLIMBING_INGEST_MIGRATION_DATABASE_URL is required. DATABASE_URL is never used."
  ].join("\n");
}

function parseArguments(argumentsList: string[]): ParsedArguments {
  const command = argumentsList[0];
  if (command !== "plan" && command !== "apply") {
    throw new Error(usage());
  }
  const options = new Map<string, string>();
  for (let index = 1; index < argumentsList.length; index += 2) {
    const name = argumentsList[index];
    const value = argumentsList[index + 1];
    if (!name?.startsWith("--") || !value || value.startsWith("--")) {
      throw new Error(usage());
    }
    if (options.has(name)) {
      throw new Error(`Duplicate option ${name}`);
    }
    options.set(name, value);
  }
  const allowed =
    command === "plan"
      ? new Set(["--output"])
      : new Set(["--approval", "--approval-sha256", "--plan"]);
  for (const name of options.keys()) {
    if (!allowed.has(name)) {
      throw new Error(`Unknown option ${name}\n${usage()}`);
    }
  }
  for (const required of allowed) {
    if (!options.has(required)) {
      throw new Error(`Missing required option ${required}\n${usage()}`);
    }
  }
  return { command, options };
}

function requiredDatabaseUrl(): string {
  const value = process.env.CLIMBING_INGEST_MIGRATION_DATABASE_URL;
  if (!value || value.trim().length === 0) {
    throw new Error(
      "CLIMBING_INGEST_MIGRATION_DATABASE_URL is required; DATABASE_URL fallback is intentionally disabled"
    );
  }
  return value;
}

async function main(): Promise<void> {
  const arguments_ = parseArguments(process.argv.slice(2));
  const migrationsDirectory = await findMigrationDirectory();
  const applyArtifacts =
    arguments_.command === "apply"
      ? {
          plan: parseMigrationAdoptionPlan(
            await readStrictArtifact(arguments_.options.get("--plan")!, "Migration adoption plan")
          ),
          approvalBytes: await readStrictArtifact(
            arguments_.options.get("--approval")!,
            "Migration adoption approval artifact"
          )
        }
      : null;
  const approval = applyArtifacts
    ? parseMigrationAdoptionApproval(
        applyArtifacts.approvalBytes,
        arguments_.options.get("--approval-sha256")!
      )
    : null;
  const pool = new Pool({ connectionString: requiredDatabaseUrl(), max: 1 });
  const client = await pool.connect();
  try {
    if (arguments_.command === "plan") {
      const artifact = await createMigrationAdoptionPlanArtifact(client, migrationsDirectory);
      const output = arguments_.options.get("--output")!;
      await writeFile(output, artifact.bytes, { flag: "wx", mode: 0o600 });
      console.log(
        JSON.stringify({
          action: "migration-ledger-adoption-plan-created",
          manifestSha256: artifact.value.manifestSha256,
          output,
          planSha256: artifact.sha256,
          receiptCount: artifact.value.ledger.receipts.length
        })
      );
      return;
    }

    const result = await applyMigrationAdoption(
      client,
      migrationsDirectory,
      applyArtifacts!.plan,
      approval!
    );
    console.log(
      JSON.stringify({
        action: result.alreadyAdopted
          ? "migration-ledger-adoption-already-complete"
          : "migration-ledger-adoption-complete",
        planSha256: result.planSha256,
        receiptCount: result.receiptCount
      })
    );
  } finally {
    client.release();
    await pool.end();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    const message = error instanceof Error ? error.message : "Unknown migration adoption failure";
    console.error(message);
    process.exitCode = 1;
  });
}

export const adoptionCliInternals = {
  parseArguments,
  requiredDatabaseUrl
};
