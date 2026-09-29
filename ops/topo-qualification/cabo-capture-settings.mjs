import assert from 'node:assert/strict';

export const SOURCE_ID = 'dc6996da-9767-4c42-a62e-4ff7fb78e6e3';
export const SNAPSHOT_ID = '0587ff71-3153-45eb-b1f2-ca70e419a07e';
export const DOCUMENT_ID = '862f3dfa-b0c0-4d60-9716-3f63a608f3ad';
export const MANIFEST_SHA = '3e2e143669545fdb7ca42dd538f03a9415dd1764812ac4fae4d3704771f4fe8d';
export const ARCHIVE_SHA = 'c6bfbf52a390c77c7a02fa37b37d62421e5eef33041d920e72c043afad1f53c3';

export function successfulCaptureSettings(manifest, current) {
  assert.equal(manifest.schemaVersion, 'web-capture-v1');
  assert.equal(manifest.sourceUrl, 'https://cabodaroca.pt/');
  assert.equal(manifest.status, 'completed');
  assert.deepEqual(manifest.warnings, []);
  assert.equal(manifest.pages.length, 121);
  assert.equal(current.id, SOURCE_ID);
  assert.equal(current.normalizedUrl, manifest.sourceUrl);
  assert.equal(current.monitoringStatus, 'active', 'do not reactivate an operator-paused source');
  const capture = manifest.capture;
  assert.equal(capture.maxPages, 500);
  assert.equal(capture.maxResponseBytes, 134217728);
  assert.equal(capture.maxTotalBytes, 2147483648);
  assert.equal(capture.maxTotalAssetBytes, 2130706432);
  assert.equal(capture.allowUnavailableAssetRobots, true);
  assert.equal(capture.wixOriginalFallback, true);
  const hosts = new Set();
  for (const page of manifest.pages) {
    assert.ok(page.links.assets.length <= 200);
    for (const asset of page.relevantAssets) for (const value of [asset.url, asset.finalUrl]) {
      const url = new URL(value);
      assert.equal(url.protocol, 'https:');
      assert.equal(url.username, ''); assert.equal(url.password, '');
      assert.equal(url.port, '');
      hosts.add(url.hostname);
    }
  }
  const allowedAssetHosts = [...hosts].filter(host => !['cabodaroca.pt','www.cabodaroca.pt'].includes(host)).sort();
  assert.deepEqual(allowedAssetHosts, [
    '6f37544d-9d1d-42ec-80d7-21cf269c41a2.filesusr.com',
    'd3d2052d-474d-4ec5-8029-0fad6323396d.usrfiles.com',
    'spbotanica.pt','static.wixstatic.com','theuiaa.org'
  ]);
  return {checkIntervalMinutes:43200,crawlConfig:{...current.crawlConfig,
    discoveryMode:capture.discoveryMode,followNext:capture.followNext,captureAssets:capture.captureAssets,
    allowUnavailableAssetRobots:capture.allowUnavailableAssetRobots,wixOriginalFallback:capture.wixOriginalFallback,
    maxPages:capture.maxPages,maxResponseBytes:capture.maxResponseBytes,maxAssetBytes:capture.maxResponseBytes,
    maxTotalBytes:capture.maxTotalBytes,maxTotalAssetBytes:capture.maxTotalAssetBytes,
    // The older manifest omitted this setting. Use the existing worker ceiling
    // rather than claim the missing original value was recorded.
    maxAssetsPerPage:200,allowedAssetHosts}};
}

export const RESCHEDULE_SQL = `UPDATE web_sources SET next_check_at=GREATEST(now(),
  COALESCE(last_checked_at,now())+make_interval(mins=>check_interval_minutes)),updated_at=now()
  WHERE id=$1 AND monitoring_status='active' AND check_interval_minutes=43200
    AND crawl_config_json=$2::jsonb AND updated_at=$3::timestamptz
  RETURNING id::text,check_interval_minutes AS "checkIntervalMinutes",next_check_at AS "nextCheckAt"`;
