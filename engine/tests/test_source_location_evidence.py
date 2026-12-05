from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4
from rockingest_engine import source_location_evidence as evidence


class LocationEvidenceTests(TestCase):
    def test_excludes_nonlocation_and_retains_owner_reference_scope(self):
        location,grade,owner_only=(str(uuid4()) for _ in range(3))
        payload={'records':[{'evidenceIds':[location,grade],
                             'fields':{'climb':{'locationHint':{'evidenceIds':[location]}}}},
                            {'referenceRevision':7,'fields':{'rock':{'locationHint':{'evidenceIds':[owner_only]}}}}]}
        db=Mock()
        db.execute.return_value.fetchall.return_value=[{'id':location,'field':'location_description','operation':'upsert'}]
        row={'payload':payload,'version_id':uuid4()}
        self.assertTrue(evidence.check(db,row))
        payload['records'][0]['fields']['climb']['locationHint']['evidenceIds'].append(grade)
        db.execute.return_value.fetchall.return_value.append({'id':grade,'field':'grade_system','operation':'upsert'})
        self.assertFalse(evidence.check(db,row))
        db.execute.return_value.fetchall.return_value[-1]['field']='record_information'
        self.assertFalse(evidence.check(db,row))
        payload['records'][0]['fields']['climb']['locationHint']['evidenceIds'].append(owner_only)
        with self.assertRaisesRegex(ValueError,'location_hint_evidence_binding'):
            evidence.check(db,row)

class SharedApproachEvidenceTests(TestCase):
    def test_only_exact_same_source_current_gap_claim_reuses_revision(self):
        from copy import deepcopy
        from rockingest_engine.climb_approach_routing import active_gap_context
        from rockingest_engine.climb_assembly import retained_path_revision
        from rockingest_engine.reader_delivery import assembly_fields
        source,record_id=(str(uuid4()) for _ in range(2))
        key='rocksuite:'+source+':'+record_id
        alias='source_access:one'
        record={'id':record_id,'fields':{'kind':'PATH_SEGMENT','traceComparisons':[{'mode':'TRACE','gaps':[]}]},
                'evidenceIds':[str(uuid4())],'publicationDate':None,'replaces':[],'aliases':[alias]}
        claim={'key':key,'withdrawn':False,'fields':deepcopy(record['fields']),
               'claimIds':record['evidenceIds'],'publicationDate':None,'revision':2}
        state={'record':{'kind':'PATH_SEGMENT','stage':'PUBLISHED','id':record_id},'contributions':[claim]}
        owner={'records':[state],'aliases':[(alias,record_id)]}
        prior={'revision':3,'accepted_revision':2}
        self.assertTrue(active_gap_context({'records':[record]},owner,source))
        self.assertEqual(assembly_fields({'currentApproachBasis':'proof'})['rulesVersion'],7)
        self.assertEqual(retained_path_revision(prior,state,key,record,owner['aliases']),2)
        from rockingest_engine.fact_revisions import wire_digest
        accepted={'revision':4,'accepted_revision':4,'content_sha256':wire_digest(record)}
        self.assertEqual(retained_path_revision(accepted,state,key,record,owner['aliases']),4)
        self.assertIsNone(retained_path_revision({**accepted,'content_sha256':'wrong'},state,key,record,owner['aliases']))
        self.assertIsNone(retained_path_revision({**accepted,'revision':5},state,key,record,owner['aliases']))
        self.assertIsNone(retained_path_revision({'revision':3,'accepted_revision':1},state,key,record,owner['aliases']))
        self.assertIsNone(retained_path_revision(prior,state,key,record,[(alias,'foreign')]))
        wrong=deepcopy(record);wrong['fields']['traceComparisons'][0]['gaps'].append('different')
        self.assertIsNone(retained_path_revision(prior,state,key,wrong,owner['aliases']))
        old=deepcopy(state);del old['contributions'][0]['fields']['traceComparisons'][0]['gaps']
        self.assertFalse(active_gap_context({'records':[record]},{'records':[old]},source))
        self.assertFalse(active_gap_context({'records':[record]},owner,'foreign'))
        old=deepcopy(state);old['contributions'][0]['withdrawn']=True
        self.assertFalse(active_gap_context({'records':[record]},{'records':[old]},source))
