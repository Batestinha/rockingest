"""Reopen a retained ordinary qualification dossier and run the new producer gate.

The source bytes, elected approved fact, publisher panel unit, location question
and assembled records are authentic private ordinary trial exports. The source
uses a local qualification authority fixture and no receiver. The read-only
adapter only serves those retained rows; no real owner head or receipt is
asserted, generated or sent. A successful local binding is not publication.
"""
from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
p=ArgumentParser(description=__doc__)
p.add_argument('--dossier',type=Path,required=True)
p.add_argument('--dossier-sha',required=True)
p.add_argument('--source-proof',type=Path,required=True)
p.add_argument('--original-pack',type=Path,action='append',required=True)
a=p.parse_args()
W=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(W/name) for name in ('engine','scripts/qualification','workers/web_capture/src','workers/ingestion/src','workers/guide_observer/src')]
from rockingest_engine import reader_pending_assessments as pending,reader_delivery as reader,guide_legend_cliff
from rockingest_engine.db import digest
from rockingest_engine.fact_revisions import wire_digest
raw=a.dossier.read_bytes(); assert sha256(raw).hexdigest()==a.dossier_sha
data=json.loads(raw); assert data['contract']=='rockingest.local-ordinary-raw-panel-cliff-dossier.v1'
assert data['sourceAssociationCurrent'] is True and data['stockApprovalRecheck']=='accepted'
assert data['ownerOutbox']==[] and not data['receiverOwnerWrites'] and not data['runtimeModelCalls']
v={**data['source'],'media_type':'application/zip'}
candidate=data['candidate']['candidate'];root=candidate['records'][0];subject=candidate['subjectId']
assert subject==data['currentInventoryEntry']['subjectId'] and root['id']==data['productEntry']['climbId']
scope,=json.loads((a.dossier.parent/'scopes.json').read_bytes())
questions=json.loads((a.dossier.parent/'assessment-source.json').read_bytes())
unit=data['ordinaryUnit']; revision=data['parentRevision']; approved,=data['currentElectedParent']
assert revision['id']==approved['revision_id']==data['rawParentFact']['delivery_revision_id']
assert revision['id'] in candidate['evidenceRevisionIds'] and revision['id'] in root['evidenceIds']
assert wire_digest(revision['payload'])==revision['sha256']
named_facts=[{'revision_id':f['delivery_revision_id'],'payload':f['payload']} for f in data['cliffSourceFacts']
             if f['delivery_revision_id'] in candidate['evidenceRevisionIds']]
source_labels=[{'revision_id':f['revision_id'],'payload':f['payload']} for f in data['routeRawFacts']
               if f['field']=='source_label' and f['revision_id'] in root['evidenceIds'] and f['revision_id'] in candidate['evidenceRevisionIds']]
assert len(source_labels)==1
facts=[approved,*named_facts,*source_labels]
named_cliff=next(r for r in candidate['records'] if r['fields']['kind']=='CLIFF')
assert any(f['payload']['field']=='name' and f['revision_id'] in named_cliff['evidenceIds'] for f in named_facts)
entry=data['currentInventoryEntry']
packs={path.name:path for path in a.original_pack}
originals=json.loads(a.source_proof.read_bytes())
opened=[]
def reopen(source,limit):
    meta=originals['bodies'][source];assert meta['bytes']<=limit
    with ZipFile(packs[meta['pack']]) as z:
        member,=[m for m in z.infolist() if m.filename.startswith('sha256/') and m.filename.split('/')[-1]==source]
        assert member.file_size==meta['bytes']
        with z.open(member) as f:out=f.read(member.file_size+1)
    assert len(out)==member.file_size and sha256(out).hexdigest()==source
    opened.append(source)
    return out
class RetainedReadOnly:
    def __init__(self):self.entry=deepcopy(entry);self.unit=deepcopy(unit);self.revision=deepcopy(revision)
    def execute(self,sql,args):
        match=lambda val:SimpleNamespace(fetchone=lambda:val)
        if "FROM versions v" in sql:
            assert args==(scope['section'],v['id'],v['source_id'],v['sha256'])
            return match({'entries':[self.entry]})
        if "FROM source_fact_revisions" in sql:
            assert args==(revision['id'],v['id'])
            return match({'payload':self.revision['payload']})
        if "kind='climb_assess'" in sql:
            assert args==(v['id'],root['id'],'location',scope['evidenceSha256'])
            rows=[row for row in questions if row['kind']=='climb_assess' and row['input']['climb']['id']==root['id'] and
                  row['input']['elements']==['location'] and row['input']['sectorCapture']['evidenceSha256']==scope['evidenceSha256']]
            return SimpleNamespace(fetchall=lambda:rows)
        if "kind='climb_verify_absence'" in sql:
            assert args[0]==v['id']
            rows=[r for r in questions if r['kind']=='climb_verify_absence' and r['input']['dependencySha256']==args[1] and
                ((r.get('receipt') or {}).get('absenceVerified') is True or
                 any(i.get('status')=='PRESENT' for i in (r.get('receipt') or {}).get('assessments',())))]
            return match(rows[0] if rows else None)
        if "FROM units WHERE version_id" in sql:
            return match({'input':self.unit['input']} if args==(v['id'],guide_legend_cliff.UNIT,self.unit['input_key']) else None)
        raise AssertionError(sql)
owner={'heads':[],'aliases':[],'records':[]} # no receiver in this private replay
db=RetainedReadOnly()
with patch.object(pending,'read_blob',side_effect=reopen),patch('rockingest_engine.operation_modes.approves_doubts',return_value=True):
    # Actual approved rows had locators trimmed; the new code must reopen the
    # elected raw revision and independently reopen nine physical originals.
    mark=reader.marked_cliff(v,candidate,facts,owner)
    assert mark and mark['statement']['evidenceIds']==[revision['id']]
    witness=pending.binding(db,v,candidate,facts,'location',scope=scope,reopen=True,cliff_owner=owner)
    assert witness is not None
    assert witness['markedCliffPlacement']==mark and witness['statement']['sourceAssessment']['evidenceIds']==[revision['id']]
    assert len(witness['originals'])==9
    refused={}
    for name in ['missing_mark','changed_owner_epoch','wrong_panel','wrong_projected_frame','wrong_parent','wrong_edition']:
        peer=RetainedReadOnly();sample=deepcopy(candidate);rows=deepcopy(facts);snapshot=deepcopy(owner)
        if name=='missing_mark': rows=rows[1:]
        if name=='changed_owner_epoch':snapshot['heads']=[{'climb_id':sample['id']}]
        if name=='wrong_panel':peer.entry['websiteCliffAssociation']['original']['panelId']='changed'
        if name=='wrong_projected_frame':
            original=peer.entry['websiteCliffAssociation']['original']
            frame=next(view['galleryFrame'] for view in peer.entry['appearances'] if view['slot']==original['slot'])
            frame['stagedFrameSha256']=original['originalSha256']
        if name=='wrong_parent':sample['records'][0]['fields']['parentId']='different'
        if name=='wrong_edition':peer.entry['websiteCliffAssociation']['editionId']='different'
        refused[name]=pending.binding(peer,v,sample,rows,'location',scope=scope,cliff_owner=snapshot) is None
    assert all(refused.values())
    provisional=deepcopy(candidate);provisional.setdefault('readerDelivery',{}).setdefault('assessments',[]).append(witness)
    reader.keep_marked_location_combination(provisional)
    assert not any(i.get('markedCliffPlacement') for i in provisional.get('readerDelivery',{}).get('assessments',()))
assert root['fields']['grade'] is None and not root['fields']['climb']['drawings']
out={'dossierSha256':a.dossier_sha,'sourceId':v['source_id'],'editionId':v['id'],'sourceSha256':v['sha256'],
 'sourceSubjectId':subject,'rootId':root['id'],'cliffId':named_cliff['id'],'cliffName':named_cliff['fields']['name'],
 'approvedParentRevisionId':revision['id'],'ordinaryUnitId':unit['id'],
 'rawParentFactId':data['rawParentFact']['id'],'stockApprovalRecheck':data['stockApprovalRecheck'],
 'originalPhotoSha256':revision['payload']['citation']['locator']['sourceOriginalSha256'],
 'projectedPhotoSha256':revision['payload']['citation']['locator']['imageSha256'],
 'locationQuestion':witness['statement']['sourceAssessment']['questionKey'],'originalsSha256':witness['statement']['sourceAssessment']['originalsSha256'],
 'originalCount':len(witness['originals']),'reopenedDistinctOriginals':len(set(opened)),
 'newProducerBinding':True,'prospectiveMark':mark['statement'],'allCrossedControlsRefused':refused,
 'sourceGradeConflictRetained':any(h['code']=='printed_panel_grade_discrepancy' for h in data['productEntry']['sourceHolds']),
 'recordGrade':root['fields']['grade'],'drawings':len(root['fields']['climb']['drawings']),
 'actualUnmodifiedCandidateBarriers':candidate['errors'],'actualExistingMark':root.get('unverified'),
 'receiverOwnerWrites':data['receiverOwnerWrites'],'nativeModelCalls':data['runtimeModelCalls'],
 'pendingMarkNotDelivery':True,'ownerState':'empty local fixture, not authoritative G1 snapshot'}
print(json.dumps(out,sort_keys=True,indent=2,ensure_ascii=False))
