"""Original images actually supplied for directly cited source records."""
import json
from io import BytesIO
from functools import lru_cache
from PIL import Image, UnidentifiedImageError

from . import blobs


def attached(packet):
    selected=set(packet.get('identityImageAttachments',[]))|set(packet['targets'])
    return [a for a in packet['anchors'] if a['kind']=='image'
        and ('identityImageAttachments' not in packet or a['id'] in selected)]


def original(anchor):
    return anchor.get('originalImageSha256',anchor.get('imageSha256'))


@lru_cache(maxsize=128)
def original_size(sha):
    try:
        with Image.open(BytesIO(blobs.read(sha))) as image:
            return image.size
    except (FileNotFoundError, UnidentifiedImageError):
        return None


def coordinate_frames(packet):
    """Describe the attached original, never its resized display derivative.

    Preserve anchor IDs and normalized candidate geometry. A new work input
    pins this metadata without changing immutable captures or prior attempts.
    """
    anchors=[]
    for anchor in packet['anchors']:
        if anchor['kind']=='image' and original(anchor)!=anchor.get('imageSha256'):
            size=original_size(original(anchor))
            # Keep the retained display metadata in its established fingerprint.
            # Original dimensions describe delivery/normalization, not new pixels.
            if size:anchor={**anchor,'originalWidth':size[0],'originalHeight':size[1]}
        anchors.append(anchor)
    return {**packet,'anchors':anchors}


def record_references(graph,targets=None):
    selected=None if targets is None else set(targets)
    result={}
    for prefix,collection in [('entity','entities'),('claim','claims'),('feature','features'),('coverage','coverage')]:
        for item in graph.get(collection,[]):
            target=prefix+':'+item.get('id',item.get('anchorId',''))
            if selected is not None and target not in selected:continue
            refs=set(item.get('evidence',[]))|set(item.get('definitionEvidence',[]))
            if item.get('anchorId'):refs.add(item['anchorId'])
            result[target]=refs
    return result


def required(graph,packet,targets=None):
    images={a['id']:original(a) for a in packet['anchors'] if a['kind']=='image'}
    return {target:{images[ref] for ref in refs if ref in images}
            for target,refs in record_references(graph,targets).items()}


@lru_cache(maxsize=128)
def delivered(evidence_blob):
    if not evidence_blob:return frozenset()
    try:packet=json.loads(blobs.read(evidence_blob))
    except (FileNotFoundError,ValueError):return frozenset()
    return frozenset(original(a) for a in attached(packet))


@lru_cache(maxsize=128)
def inspection_history(evidence_blob):
    if not evidence_blob:return {}
    try:packet=json.loads(blobs.read(evidence_blob))
    except (FileNotFoundError,ValueError):return {}
    return {key:packet[key] for key in ('nativeImageInspections','nativeImageInspectionRequirements',
            'imageInspectionStage') if key in packet}


def unseen(graph,packet,checks):
    from .image_inspections import prior_originals
    needed=required(graph,packet)
    result=set()
    for check in checks:
        if check['status']!='accepted':continue
        source=check.get('work_evidence_blob')
        history=inspection_history(source)
        if history.get('imageInspectionStage'):
            result.add(check['target']);continue
        # Inspections themselves never enter interpretation_checks. A final
        # native review can consume their exact dependency-bound observations.
        seen=set(delivered(source))|prior_originals(history,check['target'],check.get('dependency_sha256'))
        expected=set(needed.get(check['target'],set()))
        obligation=history.get('nativeImageInspectionRequirements',{}).get(check['target'],{})
        if obligation.get('dependency')==check.get('dependency_sha256'):
            expected.update(obligation.get('originals',[]))
        if not expected<=seen:result.add(check['target'])
    return result


def statuses(graph,packet,checks):
    missing=unseen(graph,packet,checks)
    return {c['target']:('pending' if c['target'] in missing else c['status']) for c in checks}
