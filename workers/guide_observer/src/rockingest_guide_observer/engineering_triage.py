"""Classify the producer's hold kinds against the gate's existing reader formats."""
from hashlib import sha256
from .__main__ import SHA, packed

MEDIA_FORMAT = {'application/pdf':'numbered_pdf','application/zip':'website','text/html':'website',
                'application/xhtml+xml':'website'}
FORMAT_EVIDENCE = {'numbered_pdf':frozenset(('page-text','page-image')),'website':frozenset(('captured-dom',))}
ASSEMBLY_CONTEXT = frozenset(('physical_rock_unresolved','climb_location_not_established'))
LINE = frozenset(('ambiguous_junction','disconnected_numbered_markers','composite_panel_trace_unverified',
                  'numbered_panel_trace_unverified','appearance_trace_blocked','appearance_trace_awaiting_reader',
                  'numbered_trace_unbound'))
ATTACHMENT = frozenset(('ambiguous_numbered_marker','number_or_station_contacts_ambiguous','unverified_number'))
GRADE = frozenset(('graded_join_printed_grade_unverified','no_unique_route_grade_on_stroke'))
LEGEND = frozenset(('composite_legend_number_unlocated','composite_numeral_capacity','composite_numeral_context_unverified',
                    'composite_panel_number_inventory_incomplete','composite_shared_legend_transcription_incomplete'))
DOWNSTREAM_KINDS = frozenset(('pendingWork','publication','documentaryPhoto','reviewHolds','ownerDelivery'))
DOWNSTREAM_ASSEMBLY = frozenset(('approach_routing_pending','container_map_assessment_pending'))
VISUAL_EVIDENCE = frozenset(('source-image','source-preview','source-crop','page-image'))


def reader_capability(kind, code):
    if kind=='readerJob':
        return 'source_layout'
    if kind=='assembly' and code in ASSEMBLY_CONTEXT:
        return 'physical_context'
    if kind=='appearance':
        if code in LINE:
            return 'route_line'
        if code in ATTACHMENT:
            return 'printed_route_attachment'
        if code in GRADE:
            return 'printed_grade'
    if kind in ('appearanceHolds','unresolved','sourceHolds') and code in LEGEND:
        return 'printed_legend'
    return None


def group_anchor(seen, capability):
    image_sha = (seen['appearance'] or {}).get('originalSha256')
    if capability!='physical_context' and image_sha and SHA.fullmatch(image_sha):
        return ['image', image_sha]
    photos = {ref['originalSha256'] for ref in seen['evidence'] if ref['kind'] in VISUAL_EVIDENCE and
              isinstance(ref.get('originalSha256'),str) and SHA.fullmatch(ref['originalSha256'])}
    if capability!='physical_context' and len(photos)==1:
        return ['image', photos.pop()]
    documents = {ref['sourceSha256'] for ref in seen['evidence'] if ref['kind']=='captured-dom' and
                 isinstance(ref.get('sourceSha256'),str) and SHA.fullmatch(ref['sourceSha256'])}
    if len(documents)==1:
        return ['capture', documents.pop()]
    pages = {ref['page'] for ref in seen['evidence'] if ref['kind'] in FORMAT_EVIDENCE['numbered_pdf'] and
             type(ref.get('page')) is int and ref['page']>0}
    if len(pages)==1:
        return ['page', pages.pop()]
    return ['item', seen['itemKey']]


def classify(seen, media_type, original):
    evidence = {ref['kind'] for ref in seen['evidence']}
    from_evidence = {name for name,kinds in FORMAT_EVIDENCE.items() if kinds & evidence}
    from_media = MEDIA_FORMAT.get(media_type)
    code, kind = (seen['issue'][key] for key in ('code','kind'))
    capability = reader_capability(kind,code)
    format_name = from_media or (next(iter(from_evidence)) if len(from_evidence)==1 else None)
    if kind in DOWNSTREAM_KINDS or kind=='assembly' and code.split(':',1)[0] in DOWNSTREAM_ASSEMBLY:
        status = 'owner_or_review_prerequisite'
    elif media_type is not None and from_media is None:
        status = 'format_outside_reader_gate'
    elif len(from_evidence)>1 or from_media and from_evidence and from_media not in from_evidence or (
            original is not None and original!=seen['originalSha256']):
        status = 'source_format_conflicting'
    elif capability is None:
        status = 'independent_triage_required'
    elif format_name is None:
        status = 'source_format_unestablished'
    elif not from_evidence or capability in ('route_line','printed_route_attachment','printed_grade','printed_legend') and (
            not evidence & VISUAL_EVIDENCE):
        status = 'source_evidence_required'
    elif kind=='readerJob':
        # Scoped engineering intake can record the edition, but the current
        # independent checker can only exercise an actual section selector.
        status = 'independent_edition_selector_required'
    else:
        status = 'reader_ready'
    anchor = (['edition',original] if capability=='source_layout' else group_anchor(seen,capability)) if capability and format_name else None
    group_id = None
    if anchor:
        key = ['rockingest.reader-engineering-group.v1',seen['sourceId'],seen['editionId'],seen['originalSha256'],
               seen['section'],format_name,capability,anchor]
        group_id = sha256(packed(key).encode()).hexdigest()
    return {'status':status,'format':format_name,'mediaType':media_type,'capability':capability,
            'groupId':group_id,'groupEvidence':anchor}
