import { readFile, writeFile } from "node:fs/promises";

const args = process.argv.slice(2);
const output = args[args.indexOf("--output-last-message") + 1];
if (!output) throw new Error("Missing bounded model handoff path");
let prompt = "";
for await (const chunk of process.stdin) prompt += chunk;
const context = JSON.parse(prompt.split("\nContext JSON:\n")[1]);
const candidates = context.candidates ?? [];
const decisions = [];
for (const candidate of candidates) {
  const name = candidate.displayName;
  if (!["Moonlit Arete", "Sunlit Slab"].includes(name)) {
    throw new Error(`Unexpected E2E candidate: ${name}`);
  }
  const citation = candidate.sourceCitations?.find(item => item.sourceText?.includes(name));
  const source = candidate.sourcePage?.textContent ?? "";
  if (!citation || !source.includes(name)) throw new Error("Fixture candidate lacks source citation");
  if (candidate.sourcePage?.codexImagePath) {
    await readFile(candidate.sourcePage.codexImagePath);
  }
  decisions.push({ candidateId: candidate.id, decision: "approved",
    rationale: `The synthetic source text and citation both name ${name}.`,
    checkedCitations: true, riskClass: "medium", requiresHuman: true, confidence: 1 });
}
if (!decisions.length) throw new Error("No candidates in E2E model request");
await writeFile(output, JSON.stringify({ schemaVersion: "codex-candidate-decisions-v1", decisions }));
