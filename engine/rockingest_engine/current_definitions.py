"""Separate retained approval history from a reading's current definitions."""
from functools import lru_cache
import json

from . import blobs, knowledge as k


# Live sources hold ~1,500 interpreted graphs (Cabo alone 828, 2026-11-19). At
# 512 entries every scheduler pass evicted and recomputed them: identity
# comparison refresh took 9-33 s inside Cabo's version lock, 2.8 s when warm.
@lru_cache(maxsize=4096)
def _targets(evidence_root, version, identifier, graph_blob, evidence_blob):
    # Cache only the small derived index, keyed by immutable source hashes.
    # Repeated scheduler passes must not reread every unchanged source graph.
    from .interpretation_publish import projected_identities
    graph = json.loads(blobs.read(graph_blob))
    packet = json.loads(blobs.read(evidence_blob))
    projections = projected_identities({'id': identifier, 'version_id': version}, graph, packet)
    dependencies = k.dependencies(graph, packet)
    targets = set(packet['targets'])
    return {'entity:' + item['id']: (projections[item['id']]['key'], dependencies['entity:' + item['id']])
            for item in graph['entities'] if item['id'] in projections
            and set(k.definition_evidence(item, packet)) & targets}


def publications(rows):
    """Keep exact current definitions without changing any fact or decision.

    Approved facts deliberately survive corrections with ready=true. That is
    retention, not evidence that the old key still defines this graph target.
    Compare dependency hashes as well as projected keys; unchanged records
    remain usable across unrelated revisions without demanding another review.
    """
    result = []
    for row in rows:
        targets = _targets(str(blobs.root()), str(row['version_id']), str(row['interpretation_id']),
                           row['graph_blob'], row['evidence_blob'])
        if targets.get(row['target']) == (row['key'], row['dependency_sha256']):
            result.append(row)
    return result
