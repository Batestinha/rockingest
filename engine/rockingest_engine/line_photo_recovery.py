"""Find the next existing step of the exact photo and line a climb still needs."""
from uuid import UUID

from psycopg.types.json import Jsonb

from . import climb_topo_review, topo_ink_regions


def latest(db, version, root):
    # Select the head before checking eligibility. A completed plan owns the
    # IDs of its parts. A newer cleanup's review supersedes the old plan.
    return db.execute("""SELECT id,input#>>'{topoVerification,stage}' stage,
        receipt->'parts' parts FROM units WHERE version_id=%s AND kind='climb_topo_verify'
        AND input_key=ANY(%s) ORDER BY ordinal DESC LIMIT 1""",
        (version, climb_topo_review.keys(root))).fetchone()


def members(head):
    if not head:
        return []
    if head['stage'] == 'ink_regions' and head['parts'] is not None:
        parts = head['parts']
        if not isinstance(parts, list) or not 0 < len(parts) <= topo_ink_regions.MAX_PARTS:
            return []
        try:
            return [UUID(part) for part in parts]
        except (ValueError, TypeError, AttributeError):
            return []
    return [head['id']]


def verification(db, version, root, asset, lines):
    from .climb_release import NATIVE_DUE_SQL
    from .inference_lanes import DIRECT_FLOOR

    head = latest(db, version, root)
    ids = members(head)
    if not ids:
        return None
    unit = db.execute(f"""SELECT u.*,c.receipt AS cleanup_receipt,a.sha256 AS original_sha
        FROM units u JOIN units c ON c.id=(u.input->>'cleanupId')::uuid AND c.version_id=u.version_id
            AND c.kind='climb_topo_cleanup' AND c.completed_at IS NOT NULL AND c.error_code IS NULL
            AND c.input->>'assetId'=u.input->>'assetId' AND c.input->>'originalSha256'=u.input->>'originalSha256'
        JOIN climb_media_assets a ON a.asset_id=(u.input->>'assetId')::uuid AND a.receipt->>'sha256'=a.sha256
        WHERE u.id=ANY(%s::uuid[]) AND u.version_id=%s AND u.kind='climb_topo_verify' AND u.receipt IS NULL
        AND (u.id=%s OR (u.input#>>'{{topoVerification,stage}}'='ink_region'
            AND u.input#>>'{{topoVerification,planId}}'=%s))
        AND NOT EXISTS (SELECT 1 FROM agent_attempts a WHERE a.unit_id=u.id AND a.state='running')
        AND (({NATIVE_DUE_SQL}) OR (
            u.workflow_id IS NULL AND u.error_code='topo_ink_region_reask'
            AND u.input#>>'{{topoVerification,stage}}'='ink_region'
            AND u.eligible_at<=now() AND (u.retry_at IS NULL OR u.retry_at<=now())
            AND EXISTS (SELECT 1 FROM audit rejected WHERE rejected.resource_id=u.id AND rejected.action=%s
                AND rejected.details->>'attempt'=(u.attempt-1)::text
                AND (rejected.details->>'round')::int BETWEEN 1 AND %s)) OR (
            u.error_code IS NULL AND u.workflow_id='unit:'||u.id::text||':'||u.attempt::text
            AND EXISTS (SELECT 1 FROM dbos.workflow_status q WHERE q.workflow_uuid=u.workflow_id
                AND q.name='unit' AND q.queue_name='inference' AND q.status='ENQUEUED' AND q.priority>=%s)))
        ORDER BY u.ordinal LIMIT 1 FOR UPDATE OF u SKIP LOCKED""",
        (ids, version, head['id'], str(head['id']), topo_ink_regions.REJECTED, topo_ink_regions.FRESH_ASKS,
         DIRECT_FLOOR)).fetchone()
    if not unit:
        return None
    data = unit['input']
    if (not climb_topo_review.active(data) or data.get('cleanupRootKey') != root
            or data.get('assetId') != asset or data.get('lines') != lines
            or data.get('originalSha256') != unit['original_sha']
            or not unit['cleanup_receipt'] or unit['cleanup_receipt'] != data.get('result')):
        return None
    stage = data['topoVerification']['stage']
    if stage == 'review':
        return unit
    if stage != 'ink' and not (topo_ink_regions.active(data) and stage in topo_ink_regions.STAGES):
        return None
    # Use the same immutable parent/cleanup binding the worker will enforce.
    try:
        topo_ink_regions.parent(db, unit)
    except (KeyError, ValueError):
        return None
    return unit


def cleanup(db, version, root, asset, lines):
    from . import topo_cleanup_recovery, topo_line_registration

    head = latest(db, version, root)
    if not head:
        # The planned original can wait behind an older source for days. It
        # starts the ordinary cleanup/review chain and conveys no display proof.
        return db.execute("""SELECT u.* FROM units u JOIN climb_media_assets a
            ON a.asset_id=%s AND a.receipt->>'sha256'=a.sha256
            WHERE u.version_id=%s AND u.kind='climb_topo_cleanup' AND u.input_key=%s
            AND u.receipt IS NULL AND u.workflow_id IS NULL AND u.eligible_at<=now()
            AND (u.retry_at IS NULL OR u.retry_at<=now())
            AND u.input->>'assetId'=%s AND u.input->>'originalSha256'=a.sha256
            AND u.input->>'imageBlob'=a.image_blob AND u.input->'lines'=%s::jsonb
            AND NOT (u.input ? 'previousVerificationId' OR u.input ? 'sourceLineRegistration')
            FOR UPDATE OF u SKIP LOCKED""", (asset, version, root, asset, Jsonb(lines))).fetchone()
    review = db.execute("""SELECT input FROM units WHERE id=%s AND completed_at IS NOT NULL
        AND receipt->>'outcome'='UNRESOLVED' AND receipt->>'repairStatus'='queued'""", (head['id'],)).fetchone()
    if not review:
        return None
    prior = review['input']
    if prior.get('assetId') != asset or prior.get('lines') != lines:
        return None
    keys = [topo_line_registration.key(root), topo_cleanup_recovery.repair_key(root, prior.get('repairRound', 0) + 1)]
    # Registration and repainting use the existing serial, pressure-gated
    # cleanup worker. They never occupy a provider slot or produce display proof.
    return db.execute("""SELECT u.* FROM units u JOIN climb_media_assets a
        ON a.asset_id=%s AND a.receipt->>'sha256'=a.sha256
        WHERE u.version_id=%s AND u.kind='climb_topo_cleanup' AND u.input_key=ANY(%s)
        AND u.receipt IS NULL AND u.workflow_id IS NULL AND u.eligible_at<=now()
        AND (u.retry_at IS NULL OR u.retry_at<=now())
        AND u.input->>'cleanupRootKey'=%s AND u.input->>'assetId'=%s
        AND u.input->>'originalSha256'=a.sha256 AND u.input->>'originalSha256'=%s
        AND (u.input->>'previousVerificationId'=%s OR u.input#>>'{sourceLineRegistration,verificationId}'=%s)
        AND u.input->'lines'=%s::jsonb ORDER BY u.ordinal LIMIT 1 FOR UPDATE OF u SKIP LOCKED""",
        (asset, version, keys, root, asset, prior.get('originalSha256'), str(head['id']), str(head['id']),
         Jsonb(lines))).fetchone()
