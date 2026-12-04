"""Private question scope for a known number on a photographed historical key."""
import re

FIELDS = frozenset(('legendRowForNumber','panelHeadingForNumber'))
KIND = 'numbered-visual-scope'
MAX_AREAS = 8
LABEL = re.compile(r"[0-9]{1,4}(?:[.’′'][0-9a-z]{0,4})?",re.I)


def number(value):
    return str(value) if type(value) in (str,int) and LABEL.fullmatch(str(value)) else None


def bind(case,records):
    """Match the signed question to its one full original rendition."""
    loc=case['sourceLocation']
    original=loc['originalSha256']
    frames=[r for r in records if r['itemKey']==loc['captureItemKey'] and r['kind']=='image'
            and r['representation']=='source-preview' and r['sourceSha256']==original and r.get('readFrame')]
    scopes=[r for r in records if r['itemKey']==loc['captureItemKey'] and r['kind']==KIND
            and r['representation']==KIND and r['sourceSha256']==original]
    if len(frames)!=1 or len(scopes)!=1:
        return None
    scope=scopes[0]['attributes']['visualScope']
    if (scope.get('field'),scope.get('number'),scope.get('slot'),scope.get('accountingKey'))!=(
            case['field'],case['number'],case['slot'],loc['accountingKey']):
        return None
    if scope.get('originalSha256')!=original:
        return None
    return {'frameEvidenceId':frames[0]['evidenceId'],'questionEvidenceId':scopes[0]['evidenceId'],
            'basis':scope['basis'],'candidateAreas':scope['candidateAreas'],
            'coordinates':'normalized-top-left','number':scope['number'],'slot':scope['slot'],
            'numbering':scope['numbering']}


def overlaps(box,area):
    a,b,c,d=box
    x,y,r,s=area
    overlap=max(0,min(c,r)-max(a,x))*max(0,min(d,s)-max(b,y))
    return overlap>=(c-a)*(d-b)*.5
