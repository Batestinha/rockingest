"""Recover a failed computational trace from its immutable source geometry.

The retained photograph is not repainted. Its source lines still need a fresh
independent full-photo verdict; this technical recovery cannot accept a topo.
"""
import copy

from .db import add_unit
from .fact_revisions import wire_digest

POLICY = 'reviewed-source-line-registration-v1'


def key(root):
    return wire_digest([root, POLICY])


def eligible(data, verdict):
    from .topo_repair import LINE_TRACING_RECIPE
    return (verdict.get('outcome') == 'UNRESOLVED'
            and verdict.get('rockPhotograph') is True
            and verdict.get('linesRegistered') is False
            and data.get('lineRegistrationPolicy') != POLICY
            and data.get('lines')
            and data['result'].get('lineTracingRecipe') == LINE_TRACING_RECIPE
            and data['result'].get('lines') != data['lines'])


def bound_cleanup(db, unit):
    from .climb_topos import key as root_key
    data = unit['input']
    root = data.get('cleanupRootKey', unit['input_key'])
    cleaned = db.execute("SELECT * FROM units WHERE id=%s AND version_id=%s AND kind='climb_topo_cleanup'",
                         (data['cleanupId'], unit['version_id'])).fetchone()
    if (not cleaned or cleaned['receipt'] != data['result']
            or root != root_key(data['assetId'], data['lines'])
            or any(cleaned['input'].get(field) != data.get(field) for field in
                   ('assetId', 'imageBlob', 'originalSha256', 'lines', 'subjectIds', 'sourcePages',
                    'repairRound', 'repairRegions', 'pdfOriginal'))):
        raise ValueError('topo_source_line_registration_binding')
    return cleaned, root


def input_for(unit, cleaned, root):
    data = {k: copy.deepcopy(v) for k, v in unit['input'].items()
            if k not in ('result', 'cleanupId', 'images', 'topoVerification', 'reusePreparationId')}
    data.update(cleanupRootKey=root, lineRegistrationPolicy=POLICY,
                sourceLineRegistration={
                    'policy': POLICY, 'cleanupId': str(cleaned['id']),
                    'verificationId': str(unit['id']),
                    'cleanupInputSha256': wire_digest(cleaned['input']),
                    'verificationInputSha256': wire_digest(unit['input']),
                    'resultSha256': wire_digest(cleaned['receipt'])})
    return data


def queue(db, unit, verdict):
    """One registration recovery per immutable photo/source-line root."""
    if not eligible(unit['input'], verdict):
        return None
    cleaned, root = bound_cleanup(db, unit)
    add_unit(db, unit['version_id'], 'climb_topo_cleanup', key(root), input_for(unit, cleaned, root))
    return 'queued'


def recover(db, version_id, root):
    from .climb_topo_review import keys
    previous = db.execute("""SELECT * FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s)
        AND (input#>>'{topoVerification,stage}'='review' OR NOT input ? 'topoVerification')
        ORDER BY ordinal DESC LIMIT 1""", (version_id, keys(root))).fetchone()
    return bool(previous and previous['receipt'] and queue(db, previous, previous['receipt']) == 'queued')


def result(db, unit):
    """Retain exact output pixels and exact source lines, with bound provenance."""
    proof = unit['input']['sourceLineRegistration']
    previous = db.execute("SELECT * FROM units WHERE id=%s AND version_id=%s AND kind='climb_topo_verify'",
                          (proof['verificationId'], unit['version_id'])).fetchone()
    if not previous or not previous['receipt'] or not eligible(previous['input'], previous['receipt']):
        raise ValueError('topo_source_line_registration_verdict')
    cleaned, root = bound_cleanup(db, previous)
    if unit['input_key'] != key(root) or unit['input'] != input_for(previous, cleaned, root):
        raise ValueError('topo_source_line_registration_binding')
    return {**copy.deepcopy(cleaned['receipt']), 'lines': copy.deepcopy(previous['input']['lines']),
            'lineTracingRecipe': POLICY, 'sourceLineRegistration': copy.deepcopy(proof)}
