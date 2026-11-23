"""Reviewed Mito Alentejano edition-specific historical identity recovery.

Each immutable pair was reconciled against the owner ledger. Read them by
primary key only. Remove this exceptional recovery after the pinned heads
have advanced; a new edition or a different head cannot reuse it.
"""

SOURCE = '1019b23b-8379-440e-b9a1-fca4078e1bc5'
EDITION = 'c95eed59-612b-4243-a295-0c150f66ddd9'
SOURCE_HASH = '97a1f62d110a252ff083d2655f3002d2b2929f3256b50a5cead1d37aa251018e'
# Archived owner climb ID -> prior UPSERT and current PENDING_COMPLETION idempotency keys.
ENVELOPES = {
    '014df8de-7a9e-5338-a48b-9d4f7af29d21': ('1f4bca61-006c-52e5-9559-5d3195d33486', '631a56d6-7201-52cf-af41-f6f6277ed59d'),
    '022bcc44-a6ab-5994-a2e2-a6ce7500119b': ('0e69db72-38aa-584c-928b-711249209ad0', 'edcac06f-3f4c-514c-a6b6-972c1bfbf65a'),
    '03ec487a-a8da-5c95-ad0b-144404a69604': ('b14c6287-1334-54a1-841c-cbedeb43b639', '15c21c68-fddf-59c5-aab5-12f05a3483f0'),
    '12e24f17-7621-5bde-a4e6-bdaa5d3bb78a': ('4723bfdf-d543-565d-856d-0e4c099c4780', 'bd83631f-63c1-5b86-958c-e94c4ba4e953'),
    '271d8dc0-00e9-5539-a70b-3b0c28d8530a': ('23c31186-e381-5acb-8ec7-e96721a7cc50', 'b0f22c57-e942-50b2-afe1-5dc265b7fc9a'),
    '27314b9f-1acf-55a6-a764-28220ec4dfbd': ('e18b4176-3a23-570b-9967-2faf6f1edaf6', '682f4174-8572-5417-82d4-ddfe9c4252ed'),
    '33db1fe9-52b4-5279-a637-e5f03dd6d19e': ('43af0db2-abd9-56a6-9e2b-3e20a0d78c1c', 'b86e6442-f765-5ce8-9605-b877caffdf3a'),
    '443f46ce-1f4f-55dd-ace5-6d21ede6757a': ('6e720315-db90-5499-94ef-132b112528e0', '9336b3e4-0c9e-5ad2-bed4-8ae3a882dfe7'),
    '4be3999b-58c3-5bd0-af9a-3aa229980b2a': ('9d1d7c02-5f3d-50e3-a259-a705329b59b4', '3d1d87dd-7cb4-50b1-be17-81676e12ea02'),
    '52146a00-23a7-5c81-a366-36596132ce5c': ('3771b401-365e-5539-8746-64be0f3bd832', '1ed7397a-c25b-5bd0-aa9d-06aab04365a0'),
    '52ab9e3e-277b-55f3-a6f6-ee06607316e8': ('4ec4650f-b44e-5539-a0c0-56fc796ea769', 'a0ecd239-770b-5eb8-bcb4-2411bec04081'),
    '587025e4-6bfa-5936-a9f7-75f9a468e5d2': ('d480f5ce-7b95-5540-a4d9-101f0f0e2051', '6fcb327a-46a0-509a-81f2-209ed7b0983c'),
    '65b7b510-9233-55a4-ab9e-9524857b3d10': ('4087d4b0-88af-59c8-adab-685d9dd8e3e1', '1958d10d-1082-52b8-89c4-ab45524d96e9'),
    '73006acf-7d23-57a2-a5ea-3a28687d87c5': ('bb267dc5-fa1f-5936-87b6-2819e845cd7c', '63674509-a81f-5915-8f54-e7fbdcc77821'),
    '73a60c3b-5d7f-5d3f-a7e2-7c1a4ee9ac48': ('c4636e7f-6120-5a6d-9db1-0e61a219c9b1', '0bac7c52-2d0f-5223-b091-26c020d3e578'),
    '89b07008-7c07-5a8f-af88-b821c8efe528': ('01d2e923-ede8-56d8-b99c-66771862be9f', 'c6642368-cf7d-5b88-bc4a-dda7fab46f13'),
    '96f33a17-de4d-5553-acb6-01cf75b3667c': ('a448f129-d31e-5ebe-a610-72f160d83019', 'feccd96e-66cb-5098-89b0-d24e966f9097'),
    '970d9d41-4a52-5860-a796-1bec3a55410a': ('fd214a5c-232e-5259-a536-3a721462063e', '34e7a1b2-d332-57b0-b9b9-a78617c74b5e'),
    '99b43602-ed9b-5626-a8f7-f1f0c5867054': ('84ffe12f-bed0-517a-9d48-92d714096486', '53621967-21cf-5d99-b646-ad7b69f3e308'),
    '9cda40fb-a586-58cc-a33e-f1bce7b506fa': ('63c689aa-a967-5c4b-8bff-801473187ed7', '7d54b0fa-af96-5ade-8eca-ab5b75f870d7'),
    'cb0e01b8-f852-5927-a9b4-efe011b3cfa3': ('7c10f642-4460-5d64-8de0-194056dcc391', 'cf6597c8-3bd1-5a80-84f8-1ea6f6bb6a64'),
    'd71ccfd8-de6f-5828-a833-9412277a79d4': ('8d42cb4a-8e4f-5369-95f9-a21560727ebd', 'c371863f-1d86-5260-a325-259b1f51ad25'),
    'd7ce516c-783e-5df3-a0e5-b70f95c1735d': ('c26f7181-ea29-5e20-8b19-eefcacaff381', '66b9ca49-072e-53f8-8750-94d828a5123b'),
    'dbc8ff00-67a7-529f-a5f1-392b82c6e5e6': ('5f850db6-f34c-5d83-b40d-5112991680e3', '664428bc-e3c3-5872-9ad3-23d66270915d'),
}


def archived_context(db, version, subject_id, owner):
    if (str(version['source_id']), str(version['id']), version.get('sha256')) != (SOURCE, EDITION, SOURCE_HASH):
        return None
    if owner.get('sourceId') != SOURCE:
        return None
    aliases = dict(owner['aliases'])
    climb_id = aliases.get(f'climbing_ingest:{SOURCE}:{subject_id}') or aliases.get(f'{SOURCE}:{subject_id}')
    if climb_id not in ENVELOPES:
        return None
    head = next((item for item in owner['heads'] if item['climb_id'] == climb_id), None)
    if not head or head['operation'] != 'WITHDRAW' or head['context_ids']:
        return None
    rows = db.execute("""SELECT id,revision,payload,payload_sha256,receipt FROM climb_outbox
        WHERE id=ANY(%s::uuid[]) AND source_id=%s AND version_id=%s AND climb_id=%s AND state='delivered'
        ORDER BY revision""", (list(ENVELOPES[climb_id]), SOURCE, EDITION, climb_id)).fetchall()
    if len(rows) != 2:
        return None
    prior, current = rows
    before, after = prior['payload'], current['payload']
    if (str(prior['id']), str(current['id'])) != ENVELOPES[climb_id] or \
            current['revision'] != prior['revision'] + 1 or current['revision'] != int(head['revision']) or \
            after.get('revisionId') != head['revision_id'] or after.get('previousRevisionId') != before.get('revisionId') or \
            (after.get('withdrawal') or {}).get('kind') != 'PENDING_COMPLETION':
        return None
    for row, operation in zip(rows, ('UPSERT', 'WITHDRAW'), strict=True):
        payload, receipt = row['payload'], row['receipt'] or {}
        if payload.get('operation') != operation or payload.get('sourceSha256') != SOURCE_HASH or \
                any(receipt.get(key) != expected for key, expected in {
                    'operation': operation, 'climbId': climb_id, 'revisionId': payload.get('revisionId'),
                    'idempotencyKey': str(row['id']), 'payloadSha256': row['payload_sha256'],
                }.items()):
            return None

    def context(payload):
        return sorted((r['id'], r['fields']['kind'], r['fields'].get('parentId'))
                      for r in payload['records'] if r['fields']['kind'] in ('REGION', 'AREA', 'SECTOR'))

    retained = context(before)
    if not retained or retained != context(after):
        return None
    records = {s['record']['id']: s['record'] for s in owner['records']}
    if records.get(climb_id, {}).get('stage') != 'ARCHIVED' or any(
        (records.get(record_id, {}).get('kind'), records.get(record_id, {}).get('parentId')) != (kind, parent)
        for record_id, kind, parent in retained
    ):
        return None
    return {'climbId': climb_id, 'withdrawRevisionId': head['revision_id'], 'contextIds': [r[0] for r in retained]}
