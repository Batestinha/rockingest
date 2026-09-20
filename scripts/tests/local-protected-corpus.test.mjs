import test from "node:test";
import assert from "node:assert/strict";
import { copyFile, mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { protectedCorpus } from "../../ops/local-release/authority.mjs";

test("protected PDF page checks retain their helper from the baseline", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "rockingest-protected-pdf-"));
  try {
    const baseline = path.join(root, "baseline");
    const tests = path.join(baseline, "workers/ingestion/tests");
    const corpus = path.join(root, "protected");
    await mkdir(tests, { recursive: true });
    await copyFile(new URL("../../workers/ingestion/tests/test_pdf_page_input.py", import.meta.url),
      path.join(tests, "test_pdf_page_input.py"));
    const helper = `${await readFile(new URL("../../workers/ingestion/tests/test_large_pdf.py", import.meta.url), "utf8")}\n# retained baseline fixture\n`;
    await writeFile(path.join(tests, "test_large_pdf.py"), helper);
    await protectedCorpus(baseline, corpus);
    assert.match(await readFile(path.join(corpus, "tests/test_pdf_page_input.py"), "utf8"),
      /from test_large_pdf import sparse_two_page_pdf/u);
    assert.equal(await readFile(path.join(corpus, "tests/test_large_pdf.py"), "utf8"), helper);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
