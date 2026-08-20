import { writeFile } from "node:fs/promises";
import { exportCodexAcceptanceCriteriaContexts } from "./codexAcceptanceCriteria.js";
import { closeDb, pool } from "./db.js";

interface CliOptions {
  output?: string;
  campaignId?: string;
  limit?: number;
}

function usage(): never {
  throw new Error(
    [
      "Usage: npm --workspace @topomare/rockingest-api run codex:criteria:export -- [options]",
      "Options:",
      "  --output <path>        Write JSON to a file instead of stdout",
      "  --campaign-id <uuid>   Limit to one training campaign",
      "  --limit <number>       Maximum campaigns, default 25"
    ].join("\n")
  );
}

function parseArgs(argv: string[]): CliOptions {
  const options: CliOptions = {};
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    const value = argv[index + 1];
    switch (arg) {
      case "--output":
        if (!value) usage();
        options.output = value;
        index += 1;
        break;
      case "--campaign-id":
        if (!value) usage();
        options.campaignId = value;
        index += 1;
        break;
      case "--limit":
        if (!value) usage();
        options.limit = Number(value);
        index += 1;
        break;
      case "--help":
      case "-h":
        usage();
        break;
      default:
        throw new Error(`Unknown argument: ${arg}`);
    }
  }
  return options;
}

async function main(): Promise<void> {
  const options = parseArgs(process.argv.slice(2));
  const result = await exportCodexAcceptanceCriteriaContexts(pool, {
    ...(options.campaignId ? { campaignId: options.campaignId } : {}),
    ...(options.limit !== undefined ? { limit: options.limit } : {})
  });
  const encoded = `${JSON.stringify(result, null, 2)}\n`;
  if (options.output) {
    await writeFile(options.output, encoded, "utf-8");
  } else {
    process.stdout.write(encoded);
  }
}

main()
  .catch((error) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await closeDb();
  });
