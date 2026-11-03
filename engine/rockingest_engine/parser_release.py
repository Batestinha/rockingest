"""Make a direct engine release the baseline for parser improvement.

Parser improvements are built from one exact engine and can land only on it.
Without this, the first direct release leaves every later improvement stale.
Kept out of parser_identity's file list: registering must not itself change the
parser's identity.
"""
import json
import re
import sys

from . import blobs
from .db import audit, canonical, connect, stable_id
from .parser_candidates import parser_identity


def register(db, commit, image):
    if not re.fullmatch(r'[0-9a-f]{40}', commit) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise ValueError('parser_release_identity_invalid')
    db.execute("SELECT pg_advisory_xact_lock(hashtext('engine-parser-controller'))")
    current = db.execute('SELECT * FROM parser_releases WHERE retired_at IS NULL').fetchone()
    parser = parser_identity()
    if current and (current['commit_sha'], current['image_id'], current['code_sha256']) == (commit, image, parser['codeSha256']):
        return {'registered': False, 'commit': commit}
    receipt = {'contract': 'engine-parser-release.v1', 'kind': 'direct_release', 'commit': commit, 'imageId': image,
               'parser': parser, 'priorRelease': str(current['id']) if current else None}
    db.execute('UPDATE parser_releases SET retired_at=now() WHERE retired_at IS NULL')
    # A rollback returns to an identity that was registered before.
    db.execute('''INSERT INTO parser_releases(id,parser_version,code_sha256,commit_sha,image_id,receipt_blob)
        VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET retired_at=NULL,activated_at=now(),receipt_blob=excluded.receipt_blob''',
        (stable_id('parser-release', commit, image), parser['version'], parser['codeSha256'], commit, image,
         blobs.put(canonical(receipt))))
    # The parser itself is unchanged, so waiting jobs have nothing to redo. Jobs
    # already holding a patch rebuild it: their candidate is based on old code.
    moved = 0
    if current and current['code_sha256'] == parser['codeSha256']:
        moved = db.execute("UPDATE parser_improvement_jobs SET base_commit=%s WHERE state='waiting_evidence'", (commit,)).rowcount
    audit(db, None, 'parser.direct_release', None, {**receipt, 'waitingJobsKept': moved})
    return {'registered': True, 'commit': commit, 'image': image, 'waitingJobsKept': moved}


if __name__ == '__main__':
    with connect() as database:
        print(json.dumps(register(database, sys.argv[1], sys.argv[2])))
