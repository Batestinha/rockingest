"""Separate pending-only location scope for an independently named local cliff.

One authored sheet can establish physical association, but cannot be counted
twice as independent position evidence. This is never an absence reading.
"""
from .db import digest
from .web_sector_reading import normalized
from .guide_observer_evidence import sha

RECIPE='publisher-described-numbered-cliff-v1'
FACT_RECIPE='website-publisher-row-v1'


def panel_source(scope,row,edition):
    """Validate the existing ordinary physical reading, without a new OCR election."""
    if not scope or not scope.get('complete') or scope.get('holds') or not row or row.get('physicalRockHold'):
        return None
    try:
        rock=row['rock']; cite=rock['citation']; locator=cite['locator']; proof=locator['photographedCliff']
        if (rock['kind']!='cliff' or not rock['sourceSubjectId'] or proof['kind']!='cliff' or proof['recipe']!=RECIPE or
                cite['sourceDocumentId']!=str(edition) or cite['sourceText']!=rock['name'] or
                proof['name']!=rock['name'] or proof['subsection']!=row['place'] or
                normalized(rock['name'])==normalized(row['place']) or
                locator.get('evidenceKind')!='visual' or not locator.get('publishedSectorRecord')):
            return None
        number=row['number']; members=proof['rows']; panel=proof['panel']; member=members[number]
        if (not isinstance(number,str) or not row.get('name') or row['name']!=member['name'] or
                len(members)<2 or set(members)!=set(proof['routes']) or len(members)!=len(proof['routes'])):
            return None
        page_scope={(p['url'],p['sha256'],p['language']) for p in scope['pages']}
        if len(page_scope)!=2 or {p[2] for p in page_scope}!={'pt','en'}:
            return None
        def citations(items):
            return (len(items)==2 and {(p['sourceUrl'],p['sourceSha256'],p['language']) for p in items}==page_scope and
                    all(p.get('domPath') for p in items))
        identity=(panel['originalSha256'],panel['slot'],panel['panelId'],panel['pixels'],panel['pixelBox'],panel['heading'])
        if (panel['panelId']!=digest([panel['originalSha256'],panel['pixelBox']]) or panel['heading']['text']!=rock['name'] or
                not sha(panel['originalSha256']) or locator['sourceSha256']!=panel['originalSha256'] or
                sum((i['url'],i['sha256'])==(locator['sourceUrl'],panel['originalSha256']) and
                    i.get('originalBytesVerified') is True for i in scope['images'])!=1):
            return None
        w,h=panel['pixels']; x,y,X,Y=panel['heading']['box']; left,top,right,bottom=panel['pixelBox']
        if not (0<=left<right<=w and 0<=top<bottom<=h and 0<=x<X<=w and 0<=y<Y<=h and
                locator.get('region')=={'x':x/w,'y':y/h,'width':(X-x)/w,'height':(Y-y)/h}):
            return None
        for ordinal,reading in members.items():
            photo=reading['photo']; key=photo['numberedKey']; glyph=photo['numeral']; stroke=photo['solidStroke']
            name=(key.get('colourKeyName') or {}).get('name') or key.get('name')
            if ((photo['originalSha256'],photo['slot'],photo['panelId'],photo['pixels'],photo['pixelBox'],photo['heading'])!=identity or
                    photo['surfaceBasis']!='local_numbered_panel' or photo['extent']!='photographed_ink_only' or
                    len(photo['rockSamples'])<3 or
                    not reading['name'] or normalized(name)!=normalized(reading['name']) or
                    key['number']!=glyph['number'] or key['number']!=ordinal or
                    (stroke['originalSha256'],stroke['panelId'],stroke['number'],stroke['panelBox'],stroke['numeralBox'],stroke['printedKeyBox'])!=
                    (identity[0],identity[2],ordinal,panel['pixelBox'],glyph['box'],key['box']) or
                    len(stroke['points'])<2 or not all(left<=px<right and top<=py<bottom for px,py in stroke['points']) or
                    not citations(photo['sources']) or not citations(reading['tableCitations']) or
                    not all(sha(c.get('stateSha256')) and type(c.get('stateRow')) is int for c in reading['tableCitations'])):
                return None
        photo=member['photo']; tables=member['tableCitations']
        if not any(g['domPath']==locator['domPath'] for g in photo['sources']):
            return None
        if row.get('source') not in tables:
            return None
        views=[v for v in row['appearances'] if v.get('slot')==panel['slot'] and v.get('number')==number]
        if len(views)!=1:
            return None
        view=views[0]; p=view.get('panel') or {}
        if (view.get('trace')!='verified' or view.get('originalSha256')!=identity[0] or
                not view.get('traceRequirementId') or p.get('panelId')!=identity[2] or
                p.get('solidStroke')!=photo['solidStroke'] or p.get('printedLegendRow')!=photo['numberedKey'] or
                view['source'] not in photo['sources']):
            return None
        return {'cliffSubjectId':rock['sourceSubjectId'],'cliffName':rock['name'],'citation':cite,
                'photo':photo,'view':view,'tableCitations':tables}
    except (KeyError,TypeError,ValueError,IndexError,ZeroDivisionError,AttributeError):
        return None


def accepted_payload(db,version,projection):
    """Reopen the exact elected Raw Fact; no unapproved stored sibling may substitute."""
    row=db.execute('''SELECT payload FROM source_fact_revisions
        WHERE id=%s AND payload->>'sourceVersionId'=%s LIMIT 1''',(projection['revision_id'],str(version['id']))).fetchone()
    if not row:
        return None
    p=row['payload']; cite=p.get('citation') or {}
    compact={**p,'citation':{**cite,'sourceText':'','locator':{}}}
    if projection['payload'] not in (p,compact) or p.get('revisionId')!=str(projection['revision_id']):
        return None
    if (p.get('derivation') or {}).get('recipe','').split('/')[0]!=FACT_RECIPE:
        return None
    if cite.get('evidenceSha256')!=digest({k:v for k,v in cite.items() if k!='evidenceSha256'}):
        return None
    return p


def verified_trace(req,view,subject):
    """Retain the verified source path; cleanup is a different question."""
    if not req or req['state']!='verified' or not isinstance(req.get('receipt'),dict):
        return False
    p=view.get('panel') or {}; stored=req['input']; receipt=req['receipt']
    return (stored.get('subjectId')==subject and stored.get('source')==view.get('source') and
            stored.get('slot')==view.get('slot') and stored.get('number')==view.get('number') and
            stored.get('originalSha256')==view.get('originalSha256') and stored.get('issues')==view.get('issues')==[] and
            all(stored.get(k)==p.get(k) and p.get(k) is not None for k in
                ('panelId','solidStroke','printedLegendRow','numeral','heading','panelBox','pixels')) and
            receipt=={'geometrySha256':stored.get('geometrySha256'),'originalSha256':view['originalSha256']} and
            sha(stored.get('geometrySha256')))


def bind(db,version,candidate,raw_rows,scope,row,cliff,accepted,relation):
    from .reader_delivery import canonical_source_fact,source_number_evidence
    from .reader_pending_assessments import same_source
    if not (source:=panel_source(scope,row,version['id'])):
        return False
    root=candidate['records'][0];subject=candidate['subjectId'];parent=same_source(cliff,version)
    if (same_source(root,version)!=subject or row.get('subjectId')!=subject or row.get('climbId') not in (None,root['id']) or
            (source['cliffSubjectId'],source['cliffName'])!=(parent,cliff['fields']['name']) or
            row['name']!=root['fields'].get('name') or not source_number_evidence(root,raw_rows,version,subject,row['number'])):
        return False
    eligible=[r for r in raw_rows if canonical_source_fact(r,version,parent) and r['payload'].get('field')=='name' and
              r['payload'].get('value')==source['cliffName'] and not r['payload'].get('uncertain') and
              str(r['revision_id']) in accepted and (str(r['revision_id']) in cliff['evidenceIds'] or 'referenceRevision' in cliff)]
    if len(eligible)!=1 or not (named:=accepted_payload(db,version,eligible[0])):
        return False
    cite=source['citation']; expected={**cite,'evidenceSha256':digest({k:v for k,v in cite.items() if k!='evidenceSha256'})}
    if named['citation']!=expected:
        return False
    rows=[r for r in raw_rows if str(r['revision_id'])==relation]
    if len(rows)!=1 or not (fact:=accepted_payload(db,version,rows[0])):
        return False
    loc=fact['citation']['locator']; record=loc.get('publisherRecord') or {}
    if (loc.get('sourceBlock') not in source['tableCitations'] or not record.get('sourceRowId') or
            record.get('sourceSectorId')!=cite['locator']['publishedSectorRecord']):
        return False
    req=db.execute('''SELECT input,state,receipt FROM climb_requirements WHERE version_id=%s AND id=%s
         AND kind='source_appearance_trace' ''',(version['id'],source['view']['traceRequirementId'])).fetchone()
    return verified_trace(req,source['view'],subject)

PACKET_STRATEGY='local_numbered_cliff_pending_v1'


def packet_proof(scope,row,edition):
    """Read-only native inspection gets one exact sheet role, not two copies."""
    if not (source:=panel_source(scope,row,edition)) or not scope.get('mapSha256'):
        return None
    photo=source['photo']
    proof={'strategy':PACKET_STRATEGY,'rockName':source['cliffName'],'rockSubjectId':source['cliffSubjectId'],
           'routeName':row['name'],'printedNumber':row['number'],'sheet':photo['originalSha256'],
           'panelId':photo['panelId'],'headingBox':photo['heading']['box'],'routeRowBox':photo['numberedKey']['box'],
           'map':scope['mapSha256'],'scopeSha256':scope['evidenceSha256'],
           **{p['language']:p['sha256'] for p in scope['pages']}}
    return {**proof,'proofSha256':digest(proof)}
