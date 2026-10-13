import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, mkdir, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  applyPendingMigrations,
  assertMigrationSqlSafety,
  buildMigrationManifest,
  canonicalJson,
  findMigrationDirectory,
  isLowercaseSha256,
  loadMigrationFiles,
  migrationAdvisoryLockId,
  selectMigrationFilesThrough,
  validateMigrationLedgerRows,
  withMigrationAdvisoryLock,
  type MigrationFile,
  type MigrationLedgerRow,
  type MigrationQueryable
} from "./migrationLedger.js";

const pinnedMigrationHashes = [
  ["001_initial.sql", "0f8ccfbdfe7a61fd35a5984f082b3ca8eb326bfbf1c2a5d8726ec4595802de12"],
  ["002_runtime_settings.sql", "c431dbdcb4773a8bd4322560ce948c050894bfd6519d9a6c62735b84ea0e01a2"],
  ["003_llm_runtime_reviews.sql", "4602a73e70bc187768a8e5aeb81fbfcf5e6699cffb43a43a64324a07906d4874"],
  ["004_parser_gap_clusters.sql", "6a55d07ffb372fb7629470c71747f226a5485e55e6548212230dd5cac6a148cb"],
  ["005_llm_usage_events.sql", "7682e1de22858c32d6aad0500cdf95bf332d084363e69c0ef3111e8cb5cdd4ae"],
  ["006_auto_patch_run_lifecycle.sql", "e2cf28af0c8a9ea57d0c8f544878a32158feeb9414442d69313289e5e439f1d0"],
  ["007_auto_patch_rollout_controls.sql", "8d7f9b15d538edc1a20c0581933386c3963269910e602fa522baf37ca360ec9d"],
  ["008_auto_patch_deployments.sql", "fbdf44f4813bfc1a77df457d4f73b38aa493a82c7edddb922823f9e0d43bc826"],
  ["009_training_campaigns.sql", "e757799062b912f7ad67a5f4732b649c17f3d4af19fa6266410aeba15dc5fddf"],
  ["010_training_campaign_autonomy.sql", "f781119e7b50955a7aab59d0b44d30eca57c9068a2b04cd899a5f5b5420d615f"],
  ["011_rendered_page_tables.sql", "f6af65a2aeca4dbc114886921aea7f18b43a1440974e6ef36ec1d5fd9b39009f"],
  ["012_codex_acceptance_criteria_proposals.sql", "1a775cfafdcb1f6ce2c99d6698e78150e1e5c2af2e460569d189b3e36904cc87"],
  ["013_codex_candidate_decision_proposals.sql", "c5c8e06d5255de51615c61fd5e5eb2176bb6904c7a1e9ae2c51eb1f7e0a021c0"],
  ["014_training_campaign_awaiting_codex.sql", "54d1aa94870db46913f65f8f28fb11dd062b70be5269bf1db453fad25f3b06aa"],
  ["015_training_campaign_parser_patch_gate.sql", "a2b3b6a7a69eccf3a327e97b6601c8072408b78fb00328794f3ac0b994f15e69"],
  ["016_training_campaign_events.sql", "1ee5ea00b57647dc88a429d6ffe5857349db491660d2fe2644dbab60a86f6475"],
  ["017_immutable_ingestion_pages.sql", "675956fa9af586d8c4ae1d42492d572c95a05ff60a4d7d8dc9dd023377d2c7a3"],
  ["018_monitored_web_sources.sql", "ff3a6875afdf338173cbc53ae3959412273f73e0f4498aec703e3f5bd48f6757"],
  ["019_web_source_citation_provenance.sql", "b1867842661bc29988aa333f0d0fca8d59eaf0c54e1025fce35f906fc4722c0d"],
  ["020_web_capture_observation_leases.sql", "19755ac0d52417c191baa85bcf60684edee98b92961caa53d0c0b677cc57a9db"],
  ["021_logical_source_document_sha_identity.sql", "f3912194a909e1a09dab49e6f4f94297c86bae9e46ad95a54ba840d053d2553d"],
  ["022_catalog_proposal_publications.sql", "37f8016fde05f6abd5003835549342c321bdb2afa5efd2cfb6381c46fe493bf4"],
  ["023_catalog_proposal_source_evidence.sql", "1cb25059cf4e4a93f17bdadd78593da6bbe9130b44f6454fffdf7fe6ac0fa54c"],
  ["024_retire_local_catalog_ownership.sql", "56d1493bf6452a4ec82ac96b87c5bfa710896270331498a850b99dff9c5e82d4"],
  ["025_production_model_control_plane.sql", "b2724469916590f775c680464776f82aca8e8794bf867e0ba4cd4c27ccdc26a2"],
  ["026_machine_model_credential_commissioning.sql", "2f8022c4422fb88fc26f3209d2008d9bd198e64a7f7f5997849a2f6a1f944fbe"],
  ["027_workspace_and_codex_subscription.sql", "2a46fcf1a64ab35d72709d05994a39a479224c87815a9ee3b4255e975ffd4356"],
  ["028_retire_model_api_control.sql", "1419e998355fd425b6cedd7260dedf4cd48522c8afba782c0f98093434f10001"],
  ["029_immutable_source_artifacts.sql", "d504ed96c434bd74f9598d8eed5af80395fa57a145c24ac82b6e4ffc831a2238"],
  ["030_local_parser_releases.sql", "9e8bf551a230c62d0d30d454cca1074d5cdae09aeb353719abf4627103dbcb80"],
  ["031_cross_source_reconciliation.sql", "016dbcf91945e71ad83e46817458691f6949f83922d773044ff710163819cd77"],
  ["032_ocr_topo_evidence.sql", "b61edc40172b70fdd1d80b2a5355169d8ae5edf4187de330077ff7376b80207b"],
  ["033_place_evidence_and_interpretations.sql", "0494b8c35fb418c91e65cf84667bf5144b7a95f6a472a520aad007d8fcb4004d"],
  ["034_resumable_source_uploads.sql", "f823ae26bec5936aec4114653ce07b8cddc62f08d4c5faff5b5c20223a053cb1"],
  ["035_subject_publications.sql", "b1da73ee07932c2c4670b008d81d110ea64f4a9571c6642d095cc408e3090f0a"],
  ["036_reconciliation_coordinator.sql", "9e5b4eb7a791434b63e98196f47330b4a18d9ac53999020f093e561a5ccf7da3"],
  ["037_qr_capture_requests.sql", "2850df165de5155706a918e5aab1b583c323e396851e76342707e27f5cc209ca"],
  ["038_priority_ingestion_checkpoints.sql", "f0d0c217dedb665895d26b631116a92895f96ce975afe57cfefc9bb6b7a80632"],
  ["039_codex_account_login.sql", "88bf0986c89b5447d2c74e16a4d93b58e0777ffe4f839370df3c5cb225f8b5f4"],
  ["040_capture_preparation.sql", "112aee3b382afdc8c6254cfc41e7d400a5f30af8dcb6eb12fe32f132f10b9ec4"],
  ["041_document_review.sql", "5521cabc7a4f6e041f9a9e50ffd52d0a23429d6f2c537df57242acab4276b94d"],
  ["042_review_revision_fences.sql", "8daad915e99ab80b20e2f9b4064dcd8c65bfc7ee9c2f586adf114e5bcfb29773"],
  ["043_required_document_review.sql", "64db36aa6de4df07c066ec30a68cf3d33b2bcb28b53b43d4f5f22b6683f0c99a"],
  ["044_ocr_processing_generations.sql", "4cae2e4fe3b51aee87ff34e751aa90083f10b316fce48b67b9d927b01f2fd6a2"],
  ["045_source_queue_workflow.sql", "aaa80498c180f21b25ab171dd33d14283e46c4756f24cfeaa7288a3c229ec181"],
  ["046_targeted_repair_heavy_attempts.sql", "b28d029704e94e26f5217be77bbbc6f9601507bda35c37e4b8e6570dd1299bcd"],
  ["047_source_record_exports.sql", "772af2977bd0acc52e5aa460cf16938382ed657f8604370e5cf69e4c9e3c6024"],
  ["048_topo_source_jobs.sql", "11011f361fd3f8abd4c97db5ccbf28e61545fd06d267f6b5997f72dd670f7257"],
  ["049_web_page_image_evidence_identity.sql", "780265e30c4ed59f4aa9640f0d4e6d9313ac2cf711de29ac5003c0c72c2236f1"],
  ["050_unlinked_captured_image_labels.sql", "0e4fd2d12125eb9ebe94de8783fc1c29e848ed8237193b4ffe9e0b3da3016693"],
  ["051_monthly_web_capture_default.sql", "3d290fbf39fdd4bd43d60bced2f01b3524e5c918e9eed41b7b1c94ccdb7962c0"],
  ["052_partial_snapshot_maintenance.sql", "c94ca1d162f2b448d7d6a24747780f6311e1c3af2270e748261238efd17e2c3d"],
  ["053_ai_extraction_review_completion.sql", "7fa2af8a04b8cfc76d53e872992430aded7714590b1bb09a7b05664d661461cb"],
  ["054_unattended_agents_and_fact_decisions.sql", "6aee9a1f4d2196433ce616034b148bce55dc9e9dec850df942599cb7e67efdc3"],
  ["055_provider_neutral_topo_model.sql", "a8869691347b8b3831f7ccb959b07f215ab4429fb8bf4aec6f12255059888fb4"],
  ["056_native_parser_release_receipts.sql", "8a7a6531b1a332baf1aa5feb83d89db9663e30d0c4c4d403c681d2f44d585e1f"],
  ["057_source_bound_unlinked_image_labels.sql", "cd7808c4368c3e0df6f34cccb7908804faf4ef2d3740e15eb1ee4c61f4cd36ff"],
  ["058_provider_neutral_review_recovery.sql", "9f8e04c229e74a5de79a17257bb9f3b79b37e4f8f7f053b033912448f5ed1ef2"],
  ["059_provider_accounts_and_optional_routing.sql", "21d0f8f24fe2634b996a651687a2bda437e8c692f94e22cee501bc5f51732504"],
  ["060_explicit_model_account_routing.sql", "12744b4f5e68f83c4b7118ddf2298977b0898c45c490584f9b3cdcca54605431"],
  ["061_account_configuration_checks.sql", "44f46db1dcfae05303d0a9ef39987e51133cee6b9a8eeaab972727cebb260934"],
  ["062_adaptive_task_routing.sql", "bce0f3c8ae6a98d4a8860ceb295efbde1fc14ec1371ff1a479856f61dd38fd6f"],
  ["063_native_task_configurations.sql", "a44e9549ffd43408ff4e7ac97cc8e4175663a8e2a6016af0401f0a5e3d50bda7"],
  ["064_fact_feedback.sql", "674b40e2975a217e97db6d49474c416ad79fa53493e981ac3066b6b5e01e95f9"],
  ["065_source_page_presentation.sql", "87536e63026aa1d96caec0f7c8bbc2fd93d9a85f1936f2925f106f46b53c10fc"],
  ["066_agent_readiness.sql", "077ebece858a585b8cbe65ac6f55e06d50fd1bb7e7c1f6ec8de0aaca632d5a09"],
  ["067_parser_fixture_readiness.sql", "b7113c9b4db0b8ecba5e0a3e860423696a47159010790b0017f01711861d3c86"],
  ["068_legacy_check_readiness.sql", "9c07b89950ccc7216b2df6d9a03393ce76e0ce07c5689af608138bd6fdbf4189"],
  ["069_review_readiness_indexes.sql", "b37eda72321a930ab2552e42cfbf492959b3842d397e8c3820de67616df432d2"],
  ["070_bounded_review_readiness.sql", "3aa60062266ce33c53632d55d16b671dcfffbfdc4623afed5167a4a6a776466b"],
  ["071_review_receipt_readiness_gate.sql", "07e8f8ef25d14428e2ca0c7e14f96b4d0b2164db9b0bd94e3b091af3b757b9fc"],
  ["072_fair_stage_dispatch.sql", "d9b1bc512469f6180177c55feb96d80084cb37c915ae379088d09febd7ad301c"],
  ["073_processing_stage_receipts.sql", "42564993b223243a26b3d2f5216b2dc0e1b1602122765ba62ada42e66b17c3f9"],
  ["074_runtime_review_units.sql", "2ae9a893ffb854850b5fd0d411fb6d9bb7c2ac3afcf3b147bc808fd5081f3218"],
  ["075_preparation_claim_ownership.sql", "6f9cfbe724f6bc68606069c09c60c7e6adda2e4b4174a9a24b0616c3bf5de82c"],
  ["076_durable_workflows.sql", "d3c63253d975881d7334bbb7b515e64b0f4ac2de4c7754e2db6b22dbe6df75dd"],
  ["077_capture_workflows.sql", "39e74ee01869463013a3dbd7f18d1cd8e486fc7f4e5de866b34031e4117802f9"],
  ["078_page_workflows.sql", "47e78939ed9720c56d2f28199c9c35c28e364318a9db7fda95ed5a966780aa9e"],
  ["079_web_workflows.sql", "50d61858c044490f2007dc5b2af34f70501ef65de073f9c056ea3dda1397a1ef"],
  ["080_review_workflows.sql", "d78fb67d01ed0dd00291e0253fa053c5bdcc81cd9e6c8512c60d6419fbf59bdf"],
  ["081_evidence_workflows.sql", "0d838d4c6bbc365bfc971922ac6ebd28f2fdab7c09423361cde452a24d8e3ba8"],
  ["082_workflow_completion.sql", "dee5d319a7f14a7fcbc16af7818562328458df1fd6c1ab8000e85afcc62bc1cb"],
  ["083_topo_workflows.sql", "fd965fe8516b4efd2126267613e484774acd088d33a30d8efb6ebe00805f590e"],
  ["084_auxiliary_workflows.sql", "a368648b32174f1fb4719a4871ccc156082ecc7fea793ffe7e3521f61f4a0f6e"],
  ["085_workflow_registry.sql", "5755f092767f61c9019a7e26531f050cf63c2e61d32f07f2bb68b64e41b9ef03"],
  ["086_workflow_dispatch.sql", "fc3bb127bbf0de341b990a77c89b5be4dfe983717f37ac43e5905dcc7844757a"],
  ["087_workflow_stage_fairness.sql", "1ec340347a94f5ce499dcef5ba6de6a46e87fa035006c6ae7721ca367c1ff235"],
  ["088_workflow_empty_allocation_turns.sql", "f7793de4563da48e1b82137e705e6c052191a3af1cb87654326b595cabb2f516"],
  ["089_workflow_replacements.sql", "9f17ee84c1816a1aca1fcddb2180e5d4ace323247c34b7036320a5d0682bab6c"],
  ["090_native_job_registration.sql", "3ced7c5b7c87473558c2625877eef6d74fcda3f5bd3f3011a2a305e9e0a81616"],
  ["091_workflow_runtime_accounting.sql", "2ed617d9a1ca4f3512dd2e6001344b0a72686ba1d436c5ce3b5e17ea2231fc47"]
] as const;

async function withTemporaryDirectory(operation: (directory: string) => Promise<void>): Promise<void> {
  const directory = await mkdtemp(path.join(tmpdir(), "climbing-migration-ledger-test-"));
  try {
    await operation(directory);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

function migrationFile(filename: string, contents: string): MigrationFile {
  const bytes = Buffer.from(contents);
  const match = /^(\d{3})_/.exec(filename);
  return {
    bytes,
    filename,
    sha256: createHash("sha256").update(bytes).digest("hex"),
    size: bytes.length,
    sql: contents,
    version: Number.parseInt(match![1]!, 10)
  };
}

function ledgerRow(file: MigrationFile, overrides: Partial<MigrationLedgerRow> = {}): MigrationLedgerRow {
  return {
    appliedAt: "2026-08-18T12:00:00.000000Z",
    filename: file.filename,
    sha256: file.sha256,
    ...overrides
  };
}

test("pins the exact raw bytes of every numbered migration and keeps ledger DDL outside them", async () => {
  const directory = await findMigrationDirectory();
  const files = await loadMigrationFiles(directory);
  assert.deepEqual(
    files.map((file) => [file.filename, file.sha256]),
    pinnedMigrationHashes
  );
  for (const file of files) {
    assert.doesNotMatch(file.sql, /schema_migrations/i, file.filename);
  }
  assert.deepEqual(
    buildMigrationManifest(files).files.map(({ filename, position }) => ({ filename, position })),
    pinnedMigrationHashes.map(([filename], index) => ({ filename, position: index + 1 }))
  );
});

test("hashes raw bytes without normalizing line endings, BOMs, or Unicode", async () => {
  const variants = [
    Buffer.from("SELECT 'é';\n", "utf8"),
    Buffer.from("SELECT 'é';\r\n", "utf8"),
    Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), Buffer.from("SELECT 'é';\n", "utf8")]),
    Buffer.from("SELECT 'e\u0301';\n", "utf8")
  ];
  const hashes: string[] = [];
  for (const bytes of variants) {
    await withTemporaryDirectory(async (directory) => {
      await writeFile(path.join(directory, "001_raw_bytes.sql"), bytes);
      const [file] = await loadMigrationFiles(directory);
      assert.equal(file!.sha256, createHash("sha256").update(bytes).digest("hex"));
      hashes.push(file!.sha256);
    });
  }
  assert.equal(new Set(hashes).size, variants.length);
});

test("rejects invalid UTF-8 in filenames and file contents", async () => {
  await withTemporaryDirectory(async (directory) => {
    await writeFile(path.join(directory, "001_invalid.sql"), Buffer.from([0xc3, 0x28]));
    await assert.rejects(loadMigrationFiles(directory), /not valid UTF-8/);
  });
  await withTemporaryDirectory(async (directory) => {
    const invalidPath = Buffer.concat([
      Buffer.from(`${directory}/001_`),
      Buffer.from([0xff]),
      Buffer.from(".sql")
    ]);
    await writeFile(invalidPath, "SELECT 1;");
    await assert.rejects(loadMigrationFiles(directory), /filename.*not valid UTF-8/i);
  });
});

test("rejects symbolic links, non-regular entries, malformed names, duplicates, and gaps", async () => {
  await withTemporaryDirectory(async (directory) => {
    await writeFile(path.join(directory, "target.sql"), "SELECT 1;");
    await symlink("target.sql", path.join(directory, "001_link.sql"));
    await assert.rejects(loadMigrationFiles(directory), /symbolic link/);
  });
  await withTemporaryDirectory(async (directory) => {
    await mkdir(path.join(directory, "001_directory.sql"));
    await assert.rejects(loadMigrationFiles(directory), /non-regular file/);
  });
  for (const filename of ["1_short.sql", "001_UPPER.sql", "001_newline.sql\n", "README.md"]) {
    await withTemporaryDirectory(async (directory) => {
      await writeFile(path.join(directory, filename), "SELECT 1;");
      await assert.rejects(loadMigrationFiles(directory), /Invalid migration filename/);
    });
  }
  await withTemporaryDirectory(async (directory) => {
    await writeFile(path.join(directory, "001_first.sql"), "SELECT 1;");
    await writeFile(path.join(directory, "001_second.sql"), "SELECT 2;");
    await assert.rejects(loadMigrationFiles(directory), /Duplicate migration version/);
  });
  await withTemporaryDirectory(async (directory) => {
    await writeFile(path.join(directory, "001_first.sql"), "SELECT 1;");
    await writeFile(path.join(directory, "003_third.sql"), "SELECT 3;");
    await assert.rejects(loadMigrationFiles(directory), /expected 002 but found 003/);
  });
});

test("rejects transaction escape and advisory-unlock SQL before database work", () => {
  assert.throws(
    () =>
      assertMigrationSqlSafety(
        "CREATE TABLE escaped (id integer); COMMIT; SELECT 1 / 0;",
        "001_escape.sql"
      ),
    /forbidden top-level transaction or session control COMMIT/
  );
  const ordinaryStringBypass =
    String.raw`CREATE TABLE public.escape_probe(id int); SELECT '\'; COMMIT; SELECT 1/0; --'` + "\n";
  assert.throws(
    () => assertMigrationSqlSafety(ordinaryStringBypass, "001_ordinary_string_escape.sql"),
    /forbidden top-level transaction or session control COMMIT/
  );
  assert.doesNotThrow(() =>
    assertMigrationSqlSafety(
      String.raw`SELECT E'COMMIT; pg_advisory_unlock_all(); \'; still inside';`,
      "001_escape_string.sql"
    )
  );
  assert.throws(
    () => assertMigrationSqlSafety("SELECT pg_advisory_unlock_all();", "001_unlock.sql"),
    /forbidden session escape function PG_ADVISORY_UNLOCK_ALL/
  );
  assert.doesNotThrow(() =>
    assertMigrationSqlSafety(
      `
        CREATE FUNCTION safe_block() RETURNS void LANGUAGE plpgsql AS $body$
        BEGIN
          RAISE NOTICE 'COMMIT and pg_advisory_unlock_all are inert text here';
        END;
        $body$;
      `,
      "001_function.sql"
    )
  );
});

test("validates only an exact hashed manifest prefix", () => {
  const first = migrationFile("001_first.sql", "SELECT 1;");
  const second = migrationFile("002_second.sql", "SELECT 2;");
  const files = [first, second];
  assert.deepEqual(validateMigrationLedgerRows(files, [ledgerRow(first)]), [first.filename]);

  for (const sha256 of [
    first.sha256.toUpperCase(),
    first.sha256.slice(0, -1),
    `${first.sha256}\n`,
    `${"g"}${first.sha256.slice(1)}`
  ]) {
    assert.throws(
      () => validateMigrationLedgerRows(files, [ledgerRow(first, { sha256 })]),
      /exact lowercase SHA-256/
    );
  }
  assert.throws(
    () => validateMigrationLedgerRows(files, [ledgerRow(first, { sha256: second.sha256 })]),
    /does not match/
  );
  assert.throws(
    () => validateMigrationLedgerRows(files, [ledgerRow(second)]),
    /missing receipt/
  );
  assert.throws(
    () => validateMigrationLedgerRows(files, [ledgerRow(first, { filename: "999_unknown.sql" })]),
    /unknown receipt/
  );
  assert.throws(
    () => validateMigrationLedgerRows([first], [ledgerRow(first), ledgerRow(second)]),
    /more receipts|only 1 migration/i
  );
  assert.equal(isLowercaseSha256(`${first.sha256}\n`), false);
});

test("selects an exact signed migration ceiling without hiding later immutable bytes", () => {
  const files = [
    migrationFile("001_first.sql", "SELECT 1;"),
    migrationFile("002_second.sql", "SELECT 2;"),
    migrationFile("003_third.sql", "SELECT 3;")
  ];
  assert.deepEqual(
    selectMigrationFilesThrough(files, "002_second.sql").map((file) => file.filename),
    ["001_first.sql", "002_second.sql"]
  );
  assert.equal(selectMigrationFilesThrough(files, undefined), files);
  assert.throws(
    () => selectMigrationFilesThrough(files, "002_SECOND.sql"),
    /not an exact migration filename/u
  );
});

test("canonical JSON is deterministic and rejects unsupported values", () => {
  assert.equal(canonicalJson({ z: 1, a: { y: 2, x: 3 } }), canonicalJson({ a: { x: 3, y: 2 }, z: 1 }));
  assert.throws(() => canonicalJson({ value: undefined }), /undefined/);
  assert.throws(() => canonicalJson({ value: Number.NaN }), /non-finite/);
});

test("holds and releases the fixed session advisory lock around the operation", async () => {
  const calls: Array<{ parameters?: unknown[]; sql: string }> = [];
  const client = {
    query: async (sql: string, parameters?: unknown[]) => {
      calls.push(parameters === undefined ? { sql } : { parameters, sql });
      return { rows: [], rowCount: 0 };
    }
  } as unknown as MigrationQueryable;
  await assert.rejects(
    withMigrationAdvisoryLock(client, async () => {
      calls.push({ sql: "operation" });
      throw new Error("inspection failed");
    }),
    /inspection failed/
  );
  assert.deepEqual(
    calls.map((call) => call.sql),
    ["SELECT pg_advisory_lock($1::bigint)", "operation", "SELECT pg_advisory_unlock($1::bigint)"]
  );
  assert.deepEqual(calls[0]!.parameters, [migrationAdvisoryLockId]);
  assert.deepEqual(calls[2]!.parameters, [migrationAdvisoryLockId]);
});

test("rolls back migration SQL and its receipt atomically", async () => {
  const file = migrationFile("001_failure.sql", "BROKEN SQL");
  const calls: string[] = [];
  const client = {
    query: async (sql: string) => {
      calls.push(sql);
      if (sql === file.sql) {
        throw new Error("numbered migration failed");
      }
      return { rows: [], rowCount: 0 };
    }
  } as unknown as MigrationQueryable;
  await assert.rejects(applyPendingMigrations(client, [file], []), /numbered migration failed/);
  assert.deepEqual(calls, [
    "BEGIN",
    "SET LOCAL standard_conforming_strings = on",
    file.sql,
    "ROLLBACK"
  ]);
});

test("rolls back migration SQL when an INSERT rule or trigger suppresses its receipt", async () => {
  const file = migrationFile("001_suppressed.sql", "CREATE TABLE suppressed (id integer);");
  const calls: string[] = [];
  const client = {
    query: async (sql: string) => {
      calls.push(sql);
      return { rows: [], rowCount: 0 };
    }
  } as unknown as MigrationQueryable;
  await assert.rejects(
    applyPendingMigrations(client, [file], []),
    /did not persist one exact receipt/
  );
  assert.deepEqual(calls, [
    "BEGIN",
    "SET LOCAL standard_conforming_strings = on",
    file.sql,
    "INSERT INTO public.schema_migrations (filename, sha256) VALUES ($1, $2) RETURNING filename, sha256",
    "ROLLBACK"
  ]);
});

test("commits before invoking the informational applied callback", async () => {
  const file = migrationFile("001_success.sql", "SELECT 1;");
  const calls: string[] = [];
  const client = {
    query: async (sql: string) => {
      calls.push(sql);
      return sql.startsWith("INSERT")
        ? { rows: [{ filename: file.filename, sha256: file.sha256 }], rowCount: 1 }
        : { rows: [], rowCount: 0 };
    }
  } as unknown as MigrationQueryable;
  await assert.rejects(
    applyPendingMigrations(client, [file], [], () => {
      calls.push("callback");
      throw new Error("callback failed");
    }),
    /callback failed/
  );
  assert.deepEqual(calls, [
    "BEGIN",
    "SET LOCAL standard_conforming_strings = on",
    file.sql,
    "INSERT INTO public.schema_migrations (filename, sha256) VALUES ($1, $2) RETURNING filename, sha256",
    "COMMIT",
    "callback"
  ]);
});

test("the pinned migration bytes match direct filesystem reads", async () => {
  const directory = await findMigrationDirectory();
  for (const [filename, expected] of pinnedMigrationHashes) {
    const bytes = await readFile(path.join(directory, filename));
    assert.equal(createHash("sha256").update(bytes).digest("hex"), expected);
  }
});
