"""Original images actually supplied for directly cited source records."""
import json
from functools import lru_cache

from . import blobs


def attached(packet):
    selected=set(packet.get('identityImageAttachments',[]))|set(packet['targets'])
    return [a for a in packet['anchors'] if a['kind']=='image'
        and ('identityImageAttachments' not in packet or a['id'] in selected)]


def original(anchor):
    return anchor.get('originalImageSha256',anchor.get('imageSha256'))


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


def unseen(graph,packet,checks):
    needed=required(graph,packet)
    return {c['target'] for c in checks if c['status']=='accepted'
        and not needed.get(c['target'],set())<=delivered(c.get('work_evidence_blob'))}


def statuses(graph,packet,checks):
    missing=unseen(graph,packet,checks)
    return {c['target']:('pending' if c['target'] in missing else c['status']) for c in checks}
