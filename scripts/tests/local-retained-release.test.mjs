import test from 'node:test';
import assert from 'node:assert/strict';
import { releaseTargets, validateInventoryShape, validateRetainedImageReceipt } from '../release-build-contract.mjs';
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
