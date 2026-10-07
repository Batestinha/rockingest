import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import test from "node:test";
const filter = fileURLToPath(new URL("../lib/restore-extensions.awk", import.meta.url));
const current = ["postgis", "pg_trgm", "uuid-ossp", "pgcrypto"];
const legacy = [...current, "postgis_topology", "postgis_tiger_geocoder", "fuzzystrmatch"];
const entries = names => names.flatMap((name, index) => [
  `${index}; 3079 123 EXTENSION - ${name} `,
  `${index + 100}; 0 0 COMMENT - EXTENSION ${name === "uuid-ossp" ? '"uuid-ossp"' : name} `,
]).join("\n") + "\n";
const run = (names, input) => spawnSync("awk", ["-v", `extensions=${names.join(" ")}`, "-f", filter], { input, encoding: "utf8" });
test("restore filtering requires exactly the pinned image's extension pairs", () => {
  for (const names of [current, legacy]) {
    const result = run(names, entries(names) + "200; 1259 123 TABLE public documents owner\n");
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout.split("\n").filter(line => line.startsWith(";")).length, names.length * 2);
    assert.match(result.stdout, /^200;.*TABLE public documents owner$/mu);
  }
  for (const input of [entries(current.slice(1)), entries(legacy), entries(current) + entries(["postgis"]), entries(current).replace(/^100;.*\n/mu, "")]) {
    assert.notEqual(run(current, input).status, 0);
  }
  assert.notEqual(run(legacy, entries(current)).status, 0);
});
