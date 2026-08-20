import { writeFile } from "node:fs/promises";
import { closeDb, pool } from "./db.js";
import { exportCodexCandidateReviewContexts } from "./codexCandidateDecisions.js";

interface CliOptions {
  output?: string;
  state?: string;
  type?: string;
  documentId?: string;
  limit?: number;
}

function usage(): never {
  throw new Error(
    [
      "Usage: npm --workspace @topomare/rockingest-api run codex:candidates:export -- [options]",
      "Options:",
      "  --output <path>       Write JSON to a file instead of stdout",
      "  --state <state>       pending, needs_more_context, or all",
      "  --type <entityType>   Limit to one candidate entity type",
      "  --document-id <uuid>  Limit to one source document",
      "  --limit <number>      Maximum candidates, default 50"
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
      case "--state":
        if (!value) usage();
        options.state = value;
        index += 1;
        break;
      case "--type":
        if (!value) usage();
        options.type = value;
        index += 1;
        break;
      case "--document-id":
        if (!value) usage();
        options.documentId = value;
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
  const result = await exportCodexCandidateReviewContexts(pool, {
    ...(options.state ? { state: options.state } : {}),
    ...(options.type ? { type: options.type } : {}),
    ...(options.documentId ? { documentId: options.documentId } : {}),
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
