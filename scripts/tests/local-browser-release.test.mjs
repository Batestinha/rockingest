import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { releaseTargets, validateLocalBrowserImageReceipt } from '../release-build-contract.mjs';

test('signed local browser builds bind source, normal Dockerfile, image and build evidence', async () => {
  const source = { commit: 'a'.repeat(40), tree: 'b'.repeat(40) }, principal = 'diogo-local-migration';
  const dir = await mkdtemp(path.join(os.tmpdir(), 'rockingest-browser-receipt-'));
  try {
    for (const role of ['api', 'web', 'gateway']) {
      const target = releaseTargets.find(t => t.role === role);
      const artifact = { role, reference: `${target.repository}@sha256:${'c'.repeat(64)}`, digest: `sha256:${'c'.repeat(64)}` };
      const receipt = { schemaVersion: 'rockingest.local-browser-image.v1', verifiedAt: '2026-09-12T20:00:00.000Z', source,
        role, immutableReference: artifact.reference, digest: artifact.digest, imageId: `sha256:${'d'.repeat(64)}`,
        dockerfile: role === 'gateway' ? 'ops/images/Dockerfile.gateway' : `apps/${role}/Dockerfile`, dockerfileSha256: 'e'.repeat(64), buildReceiptSha256: 'f'.repeat(64), signerPrincipal: principal };
      const invalid = [
        { ...receipt, signerPrincipal: 'foreign' }, { ...receipt, role: 'automation' },
        { ...receipt, source: { ...source, tree: '0'.repeat(40) } },
        { ...receipt, digest: `sha256:${'0'.repeat(64)}` }, { ...receipt, imageId: 'latest' },
        { ...receipt, immutableReference: artifact.reference.replace('batestinha', 'foreign') },
        { ...receipt, dockerfile: 'custom/Dockerfile' }, { ...receipt, dockerfileSha256: '' },
        { ...receipt, buildReceiptSha256: '' }, { ...receipt, attestationsVerified: true },
      ];
      await writeFile(path.join(dir, 'inventory.json'), JSON.stringify({ source, artifacts: [artifact] }));
      for (const [index, value] of [receipt, ...invalid].entries()) {
        if (index === 0) assert.equal(validateLocalBrowserImageReceipt(value, target, artifact, source, principal), value);
        else assert.throws(() => validateLocalBrowserImageReceipt(value, target, artifact, source, principal));
        if (process.platform === 'linux') {
          await writeFile(path.join(dir, 'receipt.json'), JSON.stringify(value));
          const helper = fileURLToPath(new URL('../../ops/production/local-release-signature.sh', import.meta.url));
          const result = spawnSync('bash', ['-c', 'source "$1"; verify_local_browser_image_receipt "$2" "$3" "$4" "$5"',
            'verify', helper, path.join(dir, 'receipt.json'), path.join(dir, 'inventory.json'), role, principal]);
          assert.equal(result.status === 0, index === 0, result.stderr.toString());
        }
      }
      assert.throws(() => validateLocalBrowserImageReceipt(receipt, { ...target, role: 'automation' }, artifact, source, principal));
    }
  } finally { await rm(dir, { recursive: true, force: true }); }
});
