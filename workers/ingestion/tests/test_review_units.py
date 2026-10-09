import copy
import unittest

from climbing_ingest_worker.review_units import aggregate, partition, manifest_digest
from climbing_ingest_worker.review_response import ReviewResponseError
from climbing_ingest_worker.llm import compact_runtime_review_artifact
from test_review_response import response


class ReviewUnitsTest(unittest.TestCase):
    def context(self):
        return {'sourcePageId':'page','sourceDocumentId':'document','ingestionRunId':'run',
            'text':'Original page overview and headings','imageStoragePath':'/evidence/page.png',
            'deterministicCandidateCount':40,
            'deterministicCandidates':[{'id':str(i)} for i in range(40)],
            'pageArtifact':{'ocrRegionSet':{'regions':[{'regionId':str(i)} for i in range(19)]},
                'tables':[{'tableKey':'table','headers':['Route','Grade'],
                    'rows':[{'rowIndex':i,'text':f'route {i}'} for i in range(18)]}]}}

    def test_every_region_row_and_candidate_has_exactly_one_unit_owner(self):
        context=self.context()
        units=partition(context)
        self.assertEqual(len(units),5)
        self.assertEqual([x for unit in units for x in unit['reviewUnit']['candidateIds']],
                         [str(i) for i in range(40)])
        self.assertEqual(sum(len(unit['reviewUnit']['evidence']) for unit in units),37)
        self.assertTrue(all(len(unit['reviewUnit']['evidence'])<=8 for unit in units))
        self.assertTrue(all(unit['text']==context['text'] and unit['imageStoragePath']==context['imageStoragePath'] for unit in units))
        self.assertTrue(all(table['headers']==['Route','Grade'] for unit in units for table in unit['pageArtifact']['tables']))
        self.assertEqual(partition(context),units)
        self.assertNotEqual(manifest_digest(units,'a'*64),manifest_digest(units,'b'*64))
        self.assertNotEqual(partition(context,post_adjudication=True),units)

    def test_all_tables_and_rows_reach_partitioning_without_legacy_truncation(self):
        artifact={'tables':[{'rows':[{'text':'source row','cells':[]} for _ in range(90)]} for _ in range(5)]}
        full=compact_runtime_review_artifact(artifact,full_coverage=True)
        self.assertEqual(len(full['tables']),5)
        self.assertTrue(all(len(table['rows'])==90 for table in full['tables']))

    def test_incomplete_or_foreign_units_cannot_complete_a_page(self):
        context=self.context()
        units=partition(context)
        receipts={}
        for unit in units:
            result=response()
            count=unit['deterministicCandidateCount']
            result['candidateAudit'].update(reviewedCandidateCount=count,acceptedCandidateCount=count,
                suspectCandidateCount=0,rejectedCandidateCount=0)
            result['mustReviewCandidateIds']=[]
            receipts[unit['reviewUnit']['id']]={'context_sha256':'a'*64,'result_json':{
                'sourcePageId':'page','deterministicCandidateCount':count,'result':result}}
        records, digest=aggregate(units,receipts,context)
        self.assertEqual(records[0]['result']['candidateAudit']['reviewedCandidateCount'],40)
        self.assertEqual(len(digest),64)
        with self.assertRaisesRegex(ReviewResponseError,'incomplete'):
            aggregate(units,dict(list(receipts.items())[:-1]),context)
        corrupt=copy.deepcopy(receipts)
        next(iter(corrupt.values()))['result_json']['sourcePageId']='another-page'
        with self.assertRaisesRegex(ReviewResponseError,'another source'):
            aggregate(units,corrupt,context)
