from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock

from rockingest_engine import mito_archived_context as evidence


class MitoArchivedContext(TestCase):
    def test_only_the_exact_historical_owner_head_can_recover_the_archived_chain(self):
        climb, keys = next(iter(evidence.ENVELOPES.items()))
        sector, subject, previous, revision = 'sector', 'source-climb', 'prior-id', 'withdraw-id'
        version = dict(id=evidence.EDITION, source_id=evidence.SOURCE, sha256=evidence.SOURCE_HASH)
        owner = dict(sourceId=evidence.SOURCE, aliases=[(f'{evidence.SOURCE}:{subject}', climb)],
                     heads=[dict(climb_id=climb, revision=2, revision_id=revision,
                                 operation='WITHDRAW', context_ids=[])],
                     records=[dict(record=dict(id=climb, stage='ARCHIVED')),
                              dict(record=dict(id=sector, kind='SECTOR', parentId='area'))])
        rows = []
        for n, idx, operation in ((1, previous, 'UPSERT'), (2, revision, 'WITHDRAW')):
            payload = dict(operation=operation, revisionId=idx, sourceSha256=evidence.SOURCE_HASH,
                           records=[dict(id=sector, fields=dict(kind='SECTOR', parentId='area'))])
            if n == 2:
                payload.update(previousRevisionId=previous, withdrawal=dict(kind='PENDING_COMPLETION'))
            rows.append(dict(id=keys[n-1], revision=n, payload=payload, payload_sha256=str(n),
                             receipt=dict(operation=operation, revisionId=idx, payloadSha256=str(n),
                                          idempotencyKey=keys[n-1], climbId=climb)))
        db = Mock()
        db.execute.return_value.fetchall.return_value = rows
        read = lambda: evidence.archived_context(db, version, subject, owner)
        self.assertEqual(read(), dict(climbId=climb, withdrawRevisionId=revision, contextIds=[sector]))
        self.assertEqual(db.execute.call_args.args[1][0], list(keys))

        for container, key, changed in (
            (version, 'id', 'another-edition'), (version, 'sha256', 'changed-hash'),
            (owner['heads'][0], 'revision_id', 'another-head'),
            (owner['records'][1]['record'], 'parentId', 'another-parent'),
            (rows[0]['receipt'], 'payloadSha256', 'changed-hash'),
            (rows[1]['payload'], 'withdrawal', dict(kind='CLIMB_RETRACTED')),
            (rows[1]['payload'], 'records', []),
        ):
            with self.subTest(key=key, changed=changed):
                old = deepcopy(container[key])
                container[key] = changed
                self.assertIsNone(read())
                container[key] = old
