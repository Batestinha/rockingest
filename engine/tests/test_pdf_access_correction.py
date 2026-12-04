from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from rockingest_engine import climb_assembly, pdf_access_correction as correction, source_imports
from rockingest_engine.fact_revisions import wire_digest
from test_pdf_source_coverage import CLIMB, HEAD, VERSION, delivery


def owned_branch():
    base=delivery()
    old,states,boundaries=[],[],[]
    ancestry=[(CLIMB,'PROBLEM','rock'),('sector','SECTOR','area'),('area','AREA','region'),
              ('rock','BOULDER','sector'),('region','REGION',None)]
    for identifier,kind,parent in ancestry:
        fields={'kind':kind,'parentId':parent,'name':identifier,'visibility':'PUBLIC','stage':'DEVELOPMENT_ADVANCED','media':[],
                'sources':[{'sourceId':'source','subjectId':identifier+'-subject'}]}
        if kind=='PROBLEM':
            fields['climb']={'sectorId':'sector','omissions':[{'assessmentId':'location'}]}
            fields['grade']={'system':'Font','value':'6C'}
        elif kind=='SECTOR':
            fields['container']={'guideMaps':{'status':'ABSENT','assessment':{'assessmentId':'guide-map'}},
                'access':{'complete':False,'parkingIds':[],'approachIds':[],
                          'missing':['parking','approach','parking_connection'],
                          'sourceOmission':{'assessment':{'assessmentId':'wrong-absence'}}}}
        record={'id':identifier,'revision':1,'fields':fields,'evidenceIds':['fact'],'aliases':[],'replaces':[]}
        live={**deepcopy(fields),'id':identifier,'revision':7 if kind=='REGION' else 1}
        claim={'key':f'rocksuite:source:{identifier}','fields':deepcopy(fields),'revision':1,'claimIds':['fact'],'withdrawn':False}
        old.append(record)
        states.append({'record':live,'contributions':[claim]})
        if kind in ('AREA','REGION','SECTOR'):
            boundaries.append(deepcopy(live))
    payload=base['payload']
    payload.update(records=old, approvals=[{'kind':'SYSTEM'}], releaseContextIds=[],retireLegacyContext=[])
    payload['assembly']={'assessmentIds':['guide-map','location','wrong-absence']}
    base['receipt']['payloadSha256']=base['payload_sha256']=wire_digest(payload)
    owner={'sourceId':'source','records':states,'heads':[HEAD],'boundaryRecords':boundaries}
    return base,owner


class PriorAccessCorrectionTests(unittest.TestCase):
    def test_one_sector_change_retains_climb_support_prior_assessments_and_other_claims(self):
        base,owner=owned_branch()
        retained=deepcopy([base,owner])
        sector=next(r for r in base['payload']['records'] if r['id']=='sector')
        row={'revision':1,'accepted_revision':1,'content_sha256':wire_digest(correction.climb_pdf_resume.record_content(sector))}
        db=SimpleNamespace(execute=lambda *args:SimpleNamespace(fetchone=lambda:row))
        proof={'previousAssessmentId':'wrong-absence','sectorId':'sector'}
        with patch.object(climb_assembly,'delivery_key',side_effect=lambda _,key:key):
            payload,planned_sha=correction.plan(db,VERSION,base,HEAD,owner,'sector',proof,now='fixed-time')
            self.assertEqual(payload['revision'],2)
            self.assertEqual(payload['previousRevisionId'],HEAD['revision_id'])
            self.assertEqual(payload['assembly']['assessmentIds'],['guide-map','location'])
            self.assertEqual(payload['approvals'],base['payload']['approvals'])
            self.assertEqual(payload['sources'],base['payload']['sources'])
            self.assertEqual(payload['releaseContextIds'],[])
            live={r['id']:r for r in payload['records']}
            self.assertEqual(live[CLIMB],base['payload']['records'][0])
            self.assertEqual(live['rock'],next(r for r in base['payload']['records'] if r['id']=='rock'))
            self.assertEqual(live['region']['referenceRevision'],7)
            self.assertNotIn('sourceOmission',correction.access(live['sector']['fields']))
            self.assertEqual(correction.access(live['sector']['fields'])['missing'],correction.access(sector['fields'])['missing'])
            self.assertEqual(live['sector']['revision'],2)
            self.assertEqual([base,owner],retained)
            row.update(revision=2,content_sha256=planned_sha)
            self.assertEqual(correction.plan(db,VERSION,base,HEAD,owner,'sector',proof,now='fixed-time')[0],payload)
            self.assertIsNone(correction.plan(db,VERSION,base,{**HEAD,'revision_id':'newer'},owner,'sector',proof))
            state=next(s for s in owner['records'] if s['record']['id']=='sector')
            # A different public source claim or an already corrected claim cannot be removed by this patch.
            state['record']['container']['access']['sourceOmission']={'authoredElsewhere':True}
            self.assertIsNone(correction.plan(db,VERSION,base,HEAD,owner,'sector',proof))
            del state['record']['container']['access']['sourceOmission']
            self.assertIsNone(correction.plan(db,VERSION,base,HEAD,owner,'sector',proof))

    def test_grade_projection_changes_only_pdf_fingerprint(self):
        with TemporaryDirectory() as directory:
            assembler=Path(directory)/'assembler.mjs'
            projection=assembler.with_name('pdf-grade-projection.mjs')
            assembler.write_bytes(b'common assembler')
            projection.write_bytes(b'installed projection')
            self.addCleanup(source_imports.reader_revision.cache_clear)
            with patch.object(climb_assembly,'BUNDLE',assembler),patch.object(source_imports,'module_revision',return_value='same modules'):
                source_imports.reader_revision.cache_clear()
                old={kind:source_imports.reader_revision(kind) for kind in ('application/pdf','application/zip')}
                projection.write_bytes(b'revised projection')
                source_imports.reader_revision.cache_clear()
                self.assertEqual(source_imports.reader_revision('application/zip'),old['application/zip'])
                self.assertNotEqual(source_imports.reader_revision('application/pdf'),old['application/pdf'])


if __name__=='__main__':
    unittest.main()
