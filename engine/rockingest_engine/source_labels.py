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
    raise RuntimeError("raw_fact_delivery_retired")
