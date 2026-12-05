"""Read only actual retained alternative replay (not G1) and exact publisher blobs.

Store only outcomes and immutable diagnostic evidence. No writing an importer DB,
no manufactured facts or owner receipt.
"""
from pathlib import Path
from hashlib import sha256
from zipfile import ZipFile
from unittest.mock import patch
import json,sys
import argparse
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--dossier',type=Path,required=True)
parser.add_argument('--source-proof',type=Path,required=True)
parser.add_argument('--original-pack',type=Path,action='append',required=True)
args=parser.parse_args()
P=args.dossier; W=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(W/'engine'),str(W/'workers/web_capture/src')]
from rockingest_engine import reader_pending_assessments as pending,reader_delivery
from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.db import digest
from rockingest_engine import original_signals,climb_assessment
def read(n): return json.loads((P/n).read_bytes())
s=read('summary.json'); subject='e39216c5-f0a2-58d9-9ae6-aa9b07bf8051'
v={'id':s['versionId'],'source_id':s['sourceId'],'sha256':s['archiveSha256']}
progress=read('progress.json'); assert progress['versionId']==v['id']
entry,= [r for r in progress['entries'] if r['subjectId']==subject]
assembly,= [r for r in read('assembly-source.json')['assemblies'] if r['subject_id']==subject]
candidate=assembly['candidate']; root=candidate['records'][0]
assert candidate['subjectId']==subject and root['id']==entry['climbId'] and root['fields']['name']==entry['name']
climb=root['fields']['climb']
cliff,=[r for r in candidate['records'][1:] if r['id']==climb['rockId']]
sector,=[r for r in candidate['records'][1:] if r['id']==climb['sectorId']]
scope,=[r['captureScope'] for r in progress['sections'] if r['section']==entry['section']]
assert scope in read('scopes.json')
packs={p.name:p for p in args.original_pack}
originals=json.loads(args.source_proof.read_bytes())
def reopen(source,limit):
    meta=originals['bodies'][source]
    assert meta['bytes']<=limit
    with ZipFile(packs[meta['pack']]) as z:
        member,=[m for m in z.infolist() if m.filename.startswith('sha256/') and m.filename.split('/')[-1]==source]
        assert member.file_size==meta['bytes']
        with z.open(member) as f: out=f.read(member.file_size+1)
    assert len(out)==member.file_size and sha256(out).hexdigest()==source
    return out
class Query:
    def __init__(self,rows): self.rows=rows
    def fetchall(self):return self.rows
    def fetchone(self):return self.rows[0] if self.rows else None
class ActualRetainedReadOnly:
    def __init__(self):self.rows=read('assessment-source.json');self.calls=[]
    def execute(self,sql,args):
        self.calls.append(sql.strip().splitlines()[0])
        assert str(args[0])==v['id']
        if "kind='climb_assess'" in sql:
            _,point,element,scope_hash=args
            return Query([r for r in self.rows if r['kind']=='climb_assess' and r['input']['climb']['id']==point and r['input']['elements']==[element] and r['input']['sectorCapture']['evidenceSha256']==scope_hash])
        assert "kind='climb_verify_absence'" in sql
        return Query([r for r in self.rows if r['kind']=='climb_verify_absence' and r['input']['dependencySha256']==args[1] and (r.get('receipt') or {}).get('absenceVerified') is True or r['kind']=='climb_verify_absence' and r['input']['dependencySha256']==args[1] and any(a.get('status')=='PRESENT' for a in (r.get('receipt') or {}).get('assessments',[]))])
db=ActualRetainedReadOnly()
qrows=db.execute("kind='climb_assess'",(v['id'],root['id'],'location',scope['evidenceSha256'])).rows
inventory_reads=[]
def actual_row(db,version,section,requested):
    assert version==v and section==entry['section'] and requested==subject
    inventory_reads.append(requested)
    return entry
with patch.object(pending,'read_blob',side_effect=reopen),patch.object(reader_delivery,'current_inventory',side_effect=actual_row):
    roster=pending.roster(scope,reopen=True)
    locations=pending.scope_locations(scope,root,cliff,sector,reopen=True)
    question=pending.pending_question(db,v,root['id'],scope,'location')
    result=pending.binding(db,v,candidate,[],'location',scope=scope,reopen=True)
association=entry['websiteCliffAssociation']
assert pending.unknown_position(root['fields']) and pending.unknown_position(cliff['fields'])
assert association['cliffSourceSubjectId']==pending.same_source(cliff,v) and root['fields']['parentId']==cliff['id']
assert result is None and not entry.get('websiteLocationProof') # no elected Raw Fact / authorized mark in retained dossier
result={
 'contract':'rockingest.retained-source-pending-location-gate-study.v1',
 'trialScope':'different private local ordinary replay; not G1; no accepted owner record/proof',
 'dossierInputs':{f:{'bytes':(P/f).stat().st_size,'sha256':sha256((P/f).read_bytes()).hexdigest()} for f in ['summary.json','progress.json','scopes.json','assembly-source.json','assessment-source.json']},
 'sourceId':v['source_id'],'editionId':v['id'],'subjectId':subject,'scopeSha256':scope['evidenceSha256'],
 'sourceOriginalSha256':v['sha256'],'climbId':root['id'],'cliffId':cliff['id'],'cliffSourceSubjectId':association['cliffSourceSubjectId'],'cliffName':cliff['fields']['name'],
 'cliffAndClimbPositionUnknownWithoutPoint':True,'rootParentAndRockExactlyMatch':True,
 'currentSourcePanelAndBilingualRowsAgree': len(association['publisherRows'])==2 and association['original']['heading']==cliff['fields']['name'],
 'photoOriginalSha256':association['original']['originalSha256'],'printedRowBox':association['original']['routeRowBox'],'photoPrintedRow':association['original']['printedRow'],
 'photoAndPublishedGradeConflict': next((h for h in entry['sourceHolds'] if h['code']=='printed_panel_grade_discrepancy'),None),
 'candidateGrade':root['fields'].get('grade'),'candidateErrors':candidate['errors'],'candidateMissing':candidate['missing'],
 'candidateReceipt':None,'exactRosterReopened':bool(roster),'originalRosterCount':len(roster or []),'originalsSha256':wire_digest(roster) if roster else None,
 'sourceSpatialScopeVerified':locations,'actualCurrentQuestion':question,'actualCurrentQuestionUnits':[{'id':r['id'],'evidenceCount': len(r['input']['evidence']),'questionKey':r['input']['dependencySha256'],'receiptPresent':bool(r['receipt']),'sourceRefused':original_signals.refused('location',r['input']['evidence'],climb_assessment.signals_identity(r['input']['climb']))} for r in qrows],
 'currentInventoryQueried':bool(inventory_reads),'currentInventoryLocationProofPresent':bool(entry.get('websiteLocationProof')),
 'normalProducerPendingLocationBinding':result,'independentOwnerSealAttempted':False}
print(json.dumps(result,sort_keys=True,indent=2,ensure_ascii=False))
