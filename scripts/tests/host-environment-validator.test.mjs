import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const deploy = await readFile(
  new URL("../../ops/production/host-deploy-release.sh", import.meta.url),
  "utf8"
).then((contents) => contents.replaceAll("\r\n", "\n"));
const programMatch = deploy.match(
  /# BEGIN ROCKINGEST_ENVIRONMENT_FILE_VALIDATOR\nif ! awk '\n([\s\S]*?)\n' "\$environment_path"; then\n/u
);
assert.ok(programMatch?.[1], "the exact host environment validator must remain extractable");
const program = programMatch[1];
const valuePatternMatch = deploy.match(
  /mapfile -t matching_lines < <\(grep -E "\^\$\{key\}=([^"\n]+)\$" "\$environment_path"/u
);
assert.ok(valuePatternMatch?.[1], "the host scalar-value pattern must remain extractable");
const valuePattern = valuePatternMatch[1];
const posixTool = (name) => process.platform === "win32"
  ? join(process.env.ProgramFiles ?? "C:\\Program Files", "Git", "usr", "bin", `${name}.exe`)
  : name;

async function validationStatus(contents) {
  const directory = await mkdtemp(join(tmpdir(), "rockingest-environment-validator."));
  const fixture = join(directory, "production.env");
  try {
    await writeFile(fixture, contents, { mode: 0o600 });
    return spawnSync(posixTool("awk"), [program, fixture], { encoding: "utf8" });
  } finally {
    await rm(directory, { force: true, recursive: true });
  }
}

test("host environment validator accepts exact nonempty unique assignments", async () => {
  const result = await validationStatus([
    "# release-bound environment",
    "",
    `ROCKINGEST_API_IMAGE=ghcr.io/batestinha/rockingest-api@sha256:${"a".repeat(64)}`,
    "ROCKINGEST_WEB_CAPTURE_USER_AGENT=Topomare Rockingest/1.0 (+https://topomare.de)",
    "ROCKINGEST_GATEWAY_LOOPBACK_PORT=3350",
    ""
  ].join("\n"));
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stderr, "");
});

test("host environment validator rejects malformed or ambiguous assignments", async () => {
  for (const contents of [
    "ROCKINGEST_API_IMAGE=\n",
    "rockingest_API_IMAGE=value\n",
    "ROCKINGEST_API_IMAGE =value\n",
    "ROCKINGEST_API_IMAGE= leading\n",
    "ROCKINGEST_API_IMAGE=trailing \n",
    "ROCKINGEST_API_IMAGE=value\nROCKINGEST_API_IMAGE=value\n",
    "ROCKINGEST_API_IMAGE\n",
    "=value\n"
  ]) {
    const result = await validationStatus(contents);
    assert.notEqual(result.status, 0, `unexpectedly accepted ${JSON.stringify(contents)}`);
  }
});

test("host scalar reader accepts OCI references and rejects shell syntax", () => {
  const accepted = [
    `ghcr.io/batestinha/rockingest-api@sha256:${"a".repeat(64)}`,
    "topomare-rockingest-automation-git-v1",
    "rockingest-database-network-v1",
    "5843ecd224061e40f25448a310116c3623d52e43"
  ];
  const rejected = [
    "value with spaces",
    "$(id)",
    "`id`",
    "value;command",
    "value#comment",
    "value?query",
    "value%encoded",
    "value=other"
  ];
  for (const value of accepted) {
    const result = spawnSync(posixTool("grep"), ["-E", `^ROCKINGEST_VALUE=${valuePattern}$`], {
      input: `ROCKINGEST_VALUE=${value}\n`,
      encoding: "utf8"
    });
    assert.equal(result.status, 0, `unexpectedly rejected ${value}`);
  }
  for (const value of rejected) {
    const result = spawnSync(posixTool("grep"), ["-E", `^ROCKINGEST_VALUE=${valuePattern}$`], {
      input: `ROCKINGEST_VALUE=${value}\n`,
      encoding: "utf8"
    });
    assert.notEqual(result.status, 0, `unexpectedly accepted ${value}`);
  }
});
