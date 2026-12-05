"""Source-attributed historical photograph without a verified route stroke.

A local printed key number is a photo occurrence, not a catalogue-number
override. Neither a key, a native marker nor a crop certifies a full line or
a new physical parent. Whole-frame registration remains independent.
"""
from hashlib import sha256
from io import BytesIO
import math
import re

from PIL import Image
from . import blobs
from .db import digest
from .web_sector_reading import normalized

HEX=re.compile(r'[a-f0-9]{64}\Z')
MAX_ORIGINAL=32*1024**2
MAX_CROP=1024**2
MAX_PIXELS=80_000_000
RECIPE='source-embedded-key-visible-photograph-v1'


def sha(value):
    return isinstance(value,str) and HEX.fullmatch(value) is not None


def box(value):
    return (isinstance(value,list) and len(value)==4 and
            all(type(v) in (int,float) and math.isfinite(v) for v in value) and
            0<=value[0]<value[2]<=1 and 0<=value[1]<value[3]<=1)


def occurrence(row,view):
    """Only the reader's exact, visible, incomplete embedded-key occurrence."""
    key=view.get('embeddedKey') or {};source=view.get('source') or {}
    if not isinstance(key,dict) or not isinstance(source,dict):return None
    original=view.get('originalSha256');number=view.get('number')
    if not (view.get('visibility')=='visible' and view.get('trace')=='blocked' and view.get('traceRequirementId')
            and not any(view.get(k) for k in ('panel','overlaidKey','sideLegend','crossViewWall','unregisteredPanorama'))
            and sha(original) and isinstance(number,str) and number.isdecimal() and row.get('name')
            and isinstance(key.get('name'),str) and normalized(key['name'])==normalized(row['name'])
            and key.get('label')==number and key.get('sourceOriginalSha256')==original
            and source.get('printedNumber')==number and source.get('sourceOriginalSha256')==original
            and sha(source.get('sourceSha256')) and source.get('sourceUrl') and source.get('domPath')
            and box(key.get('box')) and source.get('legendBox')==key['box']
            and isinstance(key.get('transcriptions'),list) and view.get('quote') in key['transcriptions']
            and type(view.get('slot')) is int and view['slot']>0):
        return None
    measured=[i for i in view.get('issues',()) if isinstance(i,dict) and i.get('label')==number and i.get('originalSha256')==original
              and i.get('legendBox')==key['box'] and i.get('numberedAnchors') and i.get('sourceCrops')]
    if len(measured)!=1:return None
    issue,=measured;anchors=issue['numberedAnchors']
    if (not isinstance(anchors,list) or not 1<=len(anchors)<=12 or any(not isinstance(p,list) or len(p)!=2 or
            not all(type(v) in (int,float) and math.isfinite(v) and 0<v<1 for v in p) for p in anchors)
            or len(set(map(tuple,anchors)))!=len(anchors)):
        return None
    crops=issue['sourceCrops']
    if not isinstance(crops,list) or len(crops)>16 or any(not isinstance(c,dict) for c in crops):return None
    needed=[c for c in crops if c.get('kind') in ('printed_key','numbered_stroke')]
    if (sum(c.get('kind')=='printed_key' for c in needed)!=1 or
            not any(c.get('kind')=='numbered_stroke' for c in needed) or
            len({c.get('sha256') for c in needed})!=len(needed) or any(
                not sha(c.get('sha256')) or c.get('sourceOriginalSha256')!=original or
                not isinstance(c.get('sourcePixelBox'),list) or len(c['sourcePixelBox'])!=4 or
                not all(type(n) is int for n in c['sourcePixelBox']) for c in needed)):
        return None
    return {'recipe':RECIPE,'catalogueNumber':row['number'],'printedNumber':number,
            'originalSha256':original,'slot':view['slot'],'embeddedPhotoKey':key,
            'sourceBlock':source,'numberedAnchors':anchors,'sourceCrops':needed}


def reopen(proof):
    """Check exact native key/number crop bytes against the real source RGB."""
    try:
        original=proof['originalSha256']
        with blobs.path(original).open('rb') as reader:raw=reader.read(MAX_ORIGINAL+1)
        if not 0<len(raw)<=MAX_ORIGINAL or sha256(raw).hexdigest()!=original:return False
        with Image.open(BytesIO(raw)) as image:
            w,h=image.size
            if not 0<w*h<=MAX_PIXELS:return False
            image=image.convert('RGB')
        key_box=proof['embeddedPhotoKey']['box']
        expected=[math.floor(key_box[0]*w),math.floor(key_box[1]*h),math.ceil(key_box[2]*w),math.ceil(key_box[3]*h)]
        covered=set()
        for crop in proof['sourceCrops']:
            l,t,r,b=crop['sourcePixelBox']
            if not (0<=l<r<=w and 0<=t<b<=h and (r-l)*(b-t)<=250_000):return False
            if crop['kind']=='printed_key':
                if crop['sourcePixelBox']!=expected:return False
            elif crop['kind']=='numbered_stroke':
                matches={i for i,(x,y) in enumerate(proof['numberedAnchors']) if l<=x*w<r and t<=y*h<b}
                if not matches:return False
                covered.update(matches)
            else:return False
            with blobs.path(crop['sha256']).open('rb') as reader:body=reader.read(MAX_CROP+1)
            if not 0<len(body)<=MAX_CROP or sha256(body).hexdigest()!=crop['sha256']:return False
            with Image.open(BytesIO(body)) as tile:
                if tile.format!='PNG' or tile.size!=(r-l,b-t) or tile.convert('RGB').tobytes()!=image.crop((l,t,r,b)).tobytes():return False
        return covered==set(range(len(proof['numberedAnchors'])))
    except (OSError,ValueError,KeyError,TypeError,Image.DecompressionBombError):
        return False


def evidence_ids(db,raw_rows,version,row,view,root,frame):
    """Current approved catalogue identity plus independent local photo/listing."""
    from .reader_delivery import canonical_source_fact
    proof=occurrence(row,view)
    if not proof:return []
    fields=root['fields']
    original=root.get('evidenceIds',())
    facts=[]
    x,y,X,Y=proof['embeddedPhotoKey']['box']
    expected_locator={'sourceSha256':proof['originalSha256'],'sourceUrl':frame['sourceUrl'],'evidenceKind':'visual',
                      'imageSha256':view['galleryFrame']['stagedFrameSha256'],
                      'region':{'x':x,'y':y,'width':X-x,'height':Y-y}}
    expected_cite={'sourceDocumentId':str(version['id']),'pageId':frame['pageId'],'pageNumber':frame['page'],
                   'sourceText':view['quote'].strip(),'imageUrl':f"/api/workspace/v1/pages/{frame['pageId']}/image",
                   'locator':expected_locator}
    # Assembly intentionally redacts citation locators/text. Reopen ONLY the
    # current approved revision IDs selected by its existing authority; the
    # immutable full citation must agree with the redacted row.
    approved={str(r['revision_id']):r for r in raw_rows if canonical_source_fact(r,version,row['subjectId']) and
              r['payload'].get('field') in ('source_listing','rock_photo')}
    if not approved or len(approved)>160:return []
    for exact in db.execute("""SELECT r.id::text AS revision_id,r.payload
        FROM source_fact_revisions r JOIN facts f ON f.id=r.fact_id
        WHERE f.version_id=%s AND NOT f.superseded AND NOT f.removed AND
              r.id=ANY(%s::uuid[])""",(version['id'],sorted(approved))).fetchall():
        r=approved.get(exact['revision_id'])
        if not r:return []
        p=exact['payload']
        public=r['payload']
        redacted={**p,'citation':{**p['citation'],'sourceText':'','locator':{}}}
        if public!=p and public!=redacted:continue
        if r.get('evidence_sha256')!=p['citation']['evidenceSha256']:continue
        cite=p['citation'];loc=cite.get('locator') or {};val=p.get('value')
        if (p.get('uncertain') or not isinstance(val,dict) or cite['evidenceSha256']!=digest({k:v for k,v in cite.items() if k!='evidenceSha256'})
                or any(cite.get(k)!=v for k,v in expected_cite.items() if k!='locator')
                or any(loc.get(k)!=v for k,v in expected_locator.items()) or loc.get('gallerySlot')!=view['slot'] or
                loc.get('embeddedPhotoKey')!=proof['embeddedPhotoKey'] or loc.get('sourceBlock')!=proof['sourceBlock']):
            continue
        if p['field']=='source_listing' and val=={'#':proof['printedNumber'],'Sub Sector':row['place'],
                 'Route Name':proof['embeddedPhotoKey']['name'],'Grade':proof['embeddedPhotoKey'].get('grade') or ''}:
            facts.append(('listing',str(r['revision_id'])))
        elif (p['field']=='rock_photo' and val.get('label')==proof['printedNumber'] and
              val.get('imageSha256')==view['galleryFrame']['stagedFrameSha256'] and
              val.get('geometry')=={'type':'box','points':[{'x':0,'y':0},{'x':1,'y':1}]} and
              loc.get('historicalPhotoPresence')==proof and str(r['revision_id']) in original):
            facts.append(('photograph',str(r['revision_id'])))
    if {k for k,_ in facts}!={'listing','photograph'} or len(facts)!=2 or any(i not in original for _,i in facts):return []
    # A registered asset alone is not the source's delivered photo. The
    # normal assembled original must actually belong to this same root.
    media=[m for m in fields.get('media',()) if m.get('kind')=='PHOTO' and (m.get('assetId'),m.get('sha256'))==
           (frame['catalogAssetId'],frame['projectedPhotoSha256']) and (m.get('imageView') or {}).get('role')=='ORIGINAL']
    if len(media)!=1:return []
    return sorted(i for _,i in facts if i in original)
