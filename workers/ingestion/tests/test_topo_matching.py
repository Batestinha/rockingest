import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

from climbing_ingest_worker.topo_extraction import match_topo_labels
from climbing_ingest_worker.topo_matching import _page_hierarchy, main, source_identity


class TopoMatchingTest(unittest.TestCase):
    def test_cli_accepts_the_native_candidate_controller_environment(self):
        run_id = '11111111-1111-4111-8111-111111111111'
        output = io.StringIO()
        expected = {'artifactIds': [], 'more': False, 'afterArtifactId': None}
        with patch.dict(os.environ, {'DATABASE_URL': 'postgresql://runtime@db/disposable',
                'TOPOMARE_WORK_JOB': 'rockingest-candidate-review'}, clear=True), \
                patch('sys.argv', ['topo_matching', '--ingestion-run-id', run_id]), \
                patch('climbing_ingest_worker.topo_matching.match_run_topos', return_value=expected) as match, \
                contextlib.redirect_stdout(output):
            main()
        self.assertEqual(match.call_args.args[0].database_url, 'postgresql://runtime@db/disposable')
        self.assertEqual(match.call_args.args[1], run_id)
        self.assertEqual(json.loads(output.getvalue()), expected)

    def candidate(self, identifier, name, index):
        return {"id":identifier,"sourceDocumentId":"document","sourcePageId":"page","entityType":"boulder_problem","name":name,
                "sourceLocalIdentity":{"hierarchy":[{"kind":"crag","name":"Pedra"}],"hierarchyCertain":True,"listPosition":index}}

    def test_fuzzy_matching_requires_two_exact_neighbor_anchors(self):
        candidates = [self.candidate("a","First route",1),self.candidate("b","Mecosdino da Pedra",2),self.candidate("c","Last route",3)]
        features = [{"id":str(i),"displayLabel":name} for i,name in enumerate(["First route","Mecosdina da Pedra","Last route"])]
        hierarchy = candidates[0]["sourceLocalIdentity"]["hierarchy"]
        result = match_topo_labels(features,candidates,source_document_id="document",hierarchy=hierarchy)
        self.assertEqual(result[1]["basis"],"anchored_neighbor_name")
        for change in ("missing_anchor","uncertain_hierarchy","wrong_order"):
            changed = [{**c,"sourceLocalIdentity":dict(c["sourceLocalIdentity"])} for c in candidates]
            if change=="missing_anchor": changed[0]["name"]="Other"
            elif change=="uncertain_hierarchy": changed[1]["sourceLocalIdentity"]["hierarchyCertain"]=False
            else: changed[2]["sourceLocalIdentity"]["listPosition"]=20
            self.assertEqual(match_topo_labels(features,changed,source_document_id="document",hierarchy=hierarchy)[1]["status"],"needs_match_review")

    def test_multi_panel_and_filename_context_never_establish_identity(self):
        candidates = [self.candidate("a","Route",1),self.candidate("b","Other",2)]
        self.assertTrue(_page_hierarchy({},candidates,"page"))
        candidates[1]["sourceLocalIdentity"]["hierarchy"]=[{"kind":"crag","name":"Other crag"}]
        self.assertEqual(_page_hierarchy({"originalFilename":"Pedra.pdf"},candidates,"page"),[])
        self.assertFalse(source_identity({"originalFilename":"Pedra.pdf","grade":"6a"})["hierarchyCertain"])
        self.assertEqual(source_identity({"cragName":{"value":"Pedra"}})["hierarchy"],[{"kind":"crag","name":"Pedra"}])


if __name__=="__main__":
    unittest.main()
