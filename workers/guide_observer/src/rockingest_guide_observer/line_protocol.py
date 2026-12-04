"""Private proposal geometry. These records never authorize a source trace."""
from math import hypot

FIELD = 'routeLine'
CONTRACT = 'rockingest.guide-line-proposal.v1'
MAX_POINTS = 64
EXTENTS = ('full','visible_partial','no_defensible_line')
SCHEMA = {'type':'object','additionalProperties':False,
          'required':['extent','points','frameEvidenceId','numberEvidenceId','number','reason'],
          'properties':{'extent':{'type':'string','enum':list(EXTENTS)},
                        'points':{'type':'array','items':{'type':'array','items':{'type':'number'}}},
                        'frameEvidenceId':{'type':'string'},'numberEvidenceId':{'type':'string'},
                        'number':{'type':'string'},'reason':{'type':'string'}}}
PROMPT = ('Trace only the painted line belonging to the selected printed number. Use the exact attached whole image. '
          'Enter ordered [x,y] pairs in normalized image coordinates: top-left [0,0], bottom-right [1,1]. '
          'Keep bends in order from the attributable start toward the finish. Never join across an uncertain junction '
          'or extrapolate hidden ink. Set visible_partial for one attributable contiguous visible part, full only if '
          'you can distinguish both ends and the intervening path. Set no_defensible_line with no points when the '
          'number, ink, direction or path cannot be identified. A caption listing alone is not ink. Return only the '
          'requested JSON, using the supplied frameEvidenceId, numberEvidenceId, and printed number.')


def parse(value):
    from .proposal_protocol import checksum, sanitized, text

    if not isinstance(value,dict) or set(value)!=set(SCHEMA['required']) or value['extent'] not in EXTENTS:
        raise ValueError('proposal_line_response_invalid')
    if not checksum(value['frameEvidenceId']) or not checksum(value['numberEvidenceId']):
        raise ValueError('proposal_line_evidence_identity_invalid')
    if not text(value['number'],24).strip():
        raise ValueError('proposal_line_number_invalid')
    reason=sanitized(text(value['reason'],1200))
    points=value['points']
    if not isinstance(points,list) or len(points)>MAX_POINTS or any(
            not isinstance(p,list) or len(p)!=2 or any(type(c) not in (int,float) or not 0<=c<=1 for c in p)
            for p in points):
        raise ValueError('proposal_line_points_invalid')
    if value['extent']=='no_defensible_line':
        if points:
            raise ValueError('proposal_line_abstention_has_points')
    elif (len(points)<2 or any(a==b for a,b in zip(points,points[1:])) or
            sum(hypot(a[0]-b[0],a[1]-b[1]) for a,b in zip(points,points[1:]))<.001):
        raise ValueError('proposal_line_polyline_degenerate')
    return {**value,'reason':reason}


def bind(case,records):
    """Use one signed whole frame and one exact caption row of that same item."""
    location=case['sourceLocation']
    item=location['captureItemKey']
    frames=[r for r in records if r['itemKey']==item and r['kind']=='image' and r['representation']=='source-preview'
            and r['sourceSha256']==location['originalSha256'] and r.get('readFrame')]
    captions=[r for r in records if r['itemKey']==item and r['kind']=='gallery' and r['representation']=='capture-block'
              and (r['attributes'].get('selectedSemantic') or {}).get('printedNumber')==case['number']
              and (r['attributes'].get('selectedSemantic') or {}).get('line')==location['line']
              and r['attributes'].get('slot')==case['slot'] and r.get('parts')]
    if len(frames)!=1 or len(captions)!=1:
        return None
    frame,caption=frames[0],captions[0]
    part=caption['parts'][0]
    offset=part.get('pageByteOffset',0)
    return {
        'contract':CONTRACT,'itemKey':item,'slot':case['slot'],'number':case['number'],
        'frame':{'evidenceId':frame['evidenceId'],'originalSha256':frame['sourceSha256'],
                 'readSha256':frame['readSha256'],**frame['readFrame'],'coordinates':'normalized-top-left'},
        'numberEvidence':{'evidenceId':caption['evidenceId'],'readSha256':caption['readSha256'],
                          'sourceSha256':caption['sourceSha256'],'part':part['key'],
                          'byteSpan':[offset,offset+len(part['text'].encode())]},
    }


def check(output,binding):
    state={'linePending':True,'lineEvidence':binding,
           'requiredIndependentChecks':['original_number_localization','source_ink_and_ordered_geometry']}
    if (output['frameEvidenceId'],output['numberEvidenceId'],output['number'])!=(
            binding['frame']['evidenceId'],binding['numberEvidence']['evidenceId'],binding['number']):
        return {**state,'status':'line_evidence_identity_mismatch','coordinateBinding':'rejected'}
    status={'full':'full_line_proposed_pending_verification',
            'visible_partial':'partial_line_proposed_pending_verification',
            'no_defensible_line':'no_defensible_line_proposed'}[output['extent']]
    return {**state,'status':status,'coordinateBinding':'exact_read_frame'}
