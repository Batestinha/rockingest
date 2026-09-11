import test from 'node:test';
import assert from 'node:assert/strict';
import { releaseTargets, validateInventoryShape, validateRetainedImageReceipt, validateLocalApiImageReceipt } from '../release-build-contract.mjs';
import { spawnSync } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const source = { commit: '1'.repeat(40), tree: '2'.repeat(40) };
const inventory = { schemaVersion: 'rockingest.oci-release-inventory.v3', createdAt: '2026-09-10T19:00:00.000Z', source,
  composeSha256: '3'.repeat(64), codexCliVersion: '0.153.4', cutoverPhase: 'api_control_retirement', migrationCeiling: '029_immutable_source_artifacts.sql',
  providerContracts: { browserBoundaryVersion: 3, catalogProposalVersion: 1, platformCommit: '4'.repeat(40), rockdbCommit: '5'.repeat(40) },
  artifacts: releaseTargets.map(t => ({ role: t.role, runtimeKey: t.runtimeKey, reference: `${t.repository}@sha256:${'6'.repeat(64)}`, digest: `sha256:${'6'.repeat(64)}` })) };
test('retained-local inventory is explicit and preserves source/repository/digest constraints', () => {
  assert.equal(validateInventoryShape(inventory, { retainedLocal: true }), inventory);
  assert.throws(() => validateInventoryShape(inventory));
  for (const mutate of [v => v.artifacts[0].reference = v.artifacts[0].reference.replace('batestinha', 'foreign'), v => v.artifacts[0].digest = `sha256:${'7'.repeat(64)}`, v => v.source.commit = 'bad', v => v.migrationCeiling = '027_workspace_and_codex_subscription.sql']) {
    const changed = structuredClone(inventory); mutate(changed);
    assert.throws(() => validateInventoryShape(changed, { retainedLocal: true }));
  }
});
test('retained receipt binds original image verification without invented build attestations', () => {
  const target = releaseTargets[0], artifact = inventory.artifacts[0];
  const receipt = { schemaVersion: 'rockingest.retained-image-acceptance.v1', verifiedAt: inventory.createdAt, source, role: target.role,
    immutableReference: artifact.reference, digest: artifact.digest, imageId: `sha256:${'8'.repeat(64)}`, sourceDeploymentCommit: '9'.repeat(40),
    originalImageSignatureVerified: true, certificateIdentity: 'https://github.com/Batestinha/rockingest/.github/workflows/release-deploy.yml@refs/heads/main',
    certificateIssuer: 'https://token.actions.githubusercontent.com', nativeVerificationSha256: 'a'.repeat(64) };
  assert.equal(validateRetainedImageReceipt(receipt, target, artifact, source), receipt);
  for (const mutate of [v => v.originalImageSignatureVerified = false, v => v.certificateIdentity = 'untrusted', v => v.nativeVerificationSha256 = '', v => v.source.tree = 'b'.repeat(40), v => v.attestationsVerified = true]) {
    const changed = structuredClone(receipt); mutate(changed);
    assert.throws(() => validateRetainedImageReceipt(changed, target, artifact, source));
  }
});

test('local API probe image binds the real build and existing local signer, never fabricated keyless metadata', async () => {
  const target = releaseTargets[1], artifact = inventory.artifacts[1], principal = 'diogo-local-migration';
  const receipt = { schemaVersion: 'rockingest.local-api-probe-image.v1', verifiedAt: inventory.createdAt,
    source, role: 'api', immutableReference: artifact.reference, digest: artifact.digest,
    imageId: `sha256:${'8'.repeat(64)}`, baseImageId: `sha256:${'9'.repeat(64)}`,
    baseReference: `${target.repository}@sha256:${'a'.repeat(64)}`,
    probeSha256: 'b'.repeat(64), buildReceiptSha256: 'c'.repeat(64), signerPrincipal: principal };
  assert.equal(validateLocalApiImageReceipt(receipt, target, artifact, source, principal), receipt);
  assert.throws(() => validateRetainedImageReceipt(receipt, target, artifact, source));
  const invalid = [
    { ...receipt, signerPrincipal: 'untrusted' }, { ...receipt, role: 'automation' },
    { ...receipt, source: { ...source, tree: 'd'.repeat(40) } },
    { ...receipt, digest: `sha256:${'e'.repeat(64)}` },
    { ...receipt, immutableReference: receipt.immutableReference.replace('rockingest-api', 'rockingest-web') },
    { ...receipt, baseReference: receipt.baseReference.replace('batestinha', 'foreign') },
    { ...receipt, buildReceiptSha256: '' }, { ...receipt, originalImageSignatureVerified: true },
  ];
  for (const value of invalid) assert.throws(() => validateLocalApiImageReceipt(value, target, artifact, source, principal));
  if (process.platform !== 'linux') return;
  const temporary = await mkdtemp(path.join(os.tmpdir(), 'rockingest-local-api-receipt-'));
  try {
    const inventoryPath = path.join(temporary, 'inventory.json'), receiptPath = path.join(temporary, 'api.json');
    await writeFile(inventoryPath, JSON.stringify(inventory), { mode: 0o600 });
    const helper = fileURLToPath(new URL('../../ops/production/local-release-signature.sh', import.meta.url));
    for (const [index, value] of [receipt, ...invalid].entries()) {
      await writeFile(receiptPath, JSON.stringify(value), { mode: 0o600 });
      const result = spawnSync('bash', ['-c', 'source "$1"; verify_local_api_image_receipt "$2" "$3" api "$4"',
        'verify', helper, receiptPath, inventoryPath, principal], { encoding: 'utf8' });
      assert.equal(result.status === 0, index === 0, result.stderr);
    }
  } finally { await rm(temporary, { recursive: true, force: true }); }
  const launcher = await readFile(new URL('../../ops/production/restricted-deploy-launcher', import.meta.url), 'utf8');
  assert.ok(launcher.indexOf('verify_local_release_blob "$release_dir/inventory.json"')
    < launcher.indexOf('verify_local_api_image_receipt "$receipt"'));
});
