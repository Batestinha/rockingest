"""Tell RockDB what each source is called, so places can credit their guide or website."""
import hashlib
import json
import os

import httpx

from .db import connect

_sent = None


def labels(db):
    rows = db.execute("""SELECT s.id,s.display_name,s.kind,coalesce(s.url,s.origin_url) AS url,s.edition,g.name AS guide
        FROM sources s LEFT JOIN source_guide_parts p ON p.source_id=s.id LEFT JOIN source_guides g ON g.id=p.guide_id
        WHERE s.retired_at IS NULL ORDER BY s.id""").fetchall()
    return [{'sourceId': str(row['id']), 'title': row['display_name'][:500], 'kind': row['kind'], 'url': (row['url'] or '')[:2000] or None,
             'edition': (row['edition'] or '')[:200] or None, 'guide': row['guide']} for row in rows]


def send_labels(send=None):
    """Only when something changed. Refused or unreachable, it simply tries again next pass."""
    global _sent
    origin, token_file = os.environ.get('ROCKDB_APPROVED_DELIVERY_ORIGIN'), os.environ.get('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')
    if send is None and not (origin and token_file):
        return False
    with connect() as db:
        sources = labels(db)
    digest = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
    if digest == _sent:
        return False
    body = {'schemaVersion': 1, 'contract': 'rockingest.source-labels.v1', 'sources': sources}
    if send:
        send(body)
    else:
        with open(token_file) as handle:
            token = handle.read().strip()
        httpx.put(origin + '/v2/catalog/source-labels', headers={'authorization': 'Bearer ' + token}, json=body,
                  timeout=30, follow_redirects=False).raise_for_status()
    _sent = digest
    return True
