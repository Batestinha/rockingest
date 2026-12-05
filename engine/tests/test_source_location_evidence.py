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
