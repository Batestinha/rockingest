"""Explicit post-freeze qualification; held-out metadata stays outside Git.

The controller supplies original source hashes, independently selected pages,
and source-image annotations. This test never selects or edits an expectation.
"""
import json
import os
import resource
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

from climbing_ingest_worker.candidates import extract_candidates
from climbing_ingest_worker.component_evaluation import evaluate_component, stage_fixture_crops, require_held_out_polarities
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.evidence import file_sha256
from climbing_ingest_worker.parsers import DoclingParser
from climbing_ingest_worker.parser_version import DETERMINISTIC_PARSER_VERSION


@unittest.skipUnless(os.environ.get("ROCKINGEST_INDEPENDENT_CORPUS")=="1","explicit private independent corpus qualification")
class IndependentCorpusTest(unittest.TestCase):
    def test_frozen_original_pages_and_independent_positive_negative_crops(self):
        corpus=Path("/corpus")
        manifest_name=os.environ.get("ROCKINGEST_INDEPENDENT_MANIFEST","independent-qualification.json")
        self.assertEqual(Path(manifest_name).name,manifest_name)
        self.assertTrue(manifest_name.endswith(".json"))
        manifest_path=corpus/manifest_name
        self.assertLess(manifest_path.stat().st_size,256*1024)
        manifest=json.loads(manifest_path.read_text())
        self.assertEqual(manifest["schemaVersion"],"rockingest-independent-qualification.v1")
        self.assertEqual(manifest["parserVersion"],DETERMINISTIC_PARSER_VERSION)
        self.assertEqual(len(manifest["implementationCommit"]),40)
        self.assertTrue(manifest["independence"]["selectionFrozenBeforeEvaluation"])
        self.assertTrue(manifest["independence"]["differentSourceWork"])
        self.assertFalse(manifest["humanFactApproval"])
        source=(corpus/manifest["source"]["alias"]).resolve()
        self.assertTrue(source.is_relative_to(corpus))
        self.assertEqual(file_sha256(source),manifest["source"]["sha256"])
        self.assertLessEqual(len(manifest["pages"]),16)
        report={"schemaVersion":"rockingest-independent-qualification-result.v1",
            "manifestSha256":file_sha256(manifest_path),"implementationCommit":manifest["implementationCommit"],
            "parserVersion":DETERMINISTIC_PARSER_VERSION,"sourceSha256":manifest["source"]["sha256"],
            "humanFactApproval":False,"pages":[],"components":[]}
        failures=[]
        with tempfile.TemporaryDirectory(prefix="independent-evidence-",dir="/qualification") as directory:
            root=Path(directory)
            parser=DoclingParser()
            converter=parser._converter()
            parser._converter=lambda:converter
            for expectation in manifest["pages"]:
                number=expectation["pageNumber"]
                job=IngestionJob(str(uuid4()),str(uuid4()),str(source),"application/pdf",source.name,manifest["source"]["sha256"])
                start=time.monotonic()
                page=next(parser.iter_parse(job.media_type,source,root,job.source_document_id,job.run_id,page_range=(number,number)))
                regions=page.artifact["ocrRegionSet"]["regions"]
                candidates=extract_candidates(job,page)
                initial_names=[candidate["display_name"] for candidate in candidates]
                visual_actions=[]
                for annotation in expectation.get("visualAdjudications",[]):
                    from climbing_ingest_worker.ocr_regions import apply_action
                    from climbing_ingest_worker.ocr_adjudication import page_after_adjudication
                    from climbing_ingest_worker.evidence import validate_bbox
                    box=validate_bbox(annotation["boundingBox"])
                    containing=[region for region in regions if region["boundingBox"]["x"]<=box["x"]
                        and region["boundingBox"]["y"]<=box["y"]
                        and region["boundingBox"]["x"]+region["boundingBox"]["width"]>=box["x"]+box["width"]
                        and region["boundingBox"]["y"]+region["boundingBox"]["height"]>=box["y"]+box["height"]]
                    if not containing:
                        failures.append({"pageNumber":number,"visualAnnotationOutsideRegion":box})
                        continue
                    target=min(containing,key=lambda region:region["boundingBox"]["width"]*region["boundingBox"]["height"])
                    action={"action":"ai_transcription","regionId":target["regionId"],"cropSha256":target["cropSha256"],
                        "boundingBox":box,"role":annotation["role"],"text":annotation["text"],
                        "reason":"Agent visually transcribed this exact original-source box after implementation freeze"}
                    transcribed=apply_action(target,action,runtime_review_id="independent-source-visual-adjudication")
                    regions=[transcribed if region["regionId"]==target["regionId"] else region for region in regions]
                    visual_actions.append({"action":action,"textProvenance":transcribed["textProvenance"]})
                    page=page_after_adjudication(page,regions)
                if visual_actions:
                    candidates=extract_candidates(job,page)
                names=[candidate["display_name"] for candidate in candidates]
                missing=[name for name in expectation["expectedCandidateNames"] if name not in names]
                report["pages"].append({"pageNumber":number,"imageSha256":file_sha256(Path(page.image_storage_path)),
                    "dimensions":[page.width,page.height],"regions":[{"role":region["role"],"boundingBox":region["boundingBox"],
                        "cropSha256":region["cropSha256"],"admittedText":region["admittedText"],"admissionBasis":region["admissionBasis"],
                        "ordinaryProse":region["ordinaryProse"],"tableCoverageIssues":region.get("tableCoverageIssues",[]),
                        "adjudicationAction":region.get("adjudication",{}).get("action")} for region in regions],
                    "nativeVectorObjectCount":len(page.artifact.get("nativePdfObjects",{}).get("objects",[])),
                    "initialCandidateNames":initial_names,"initialCandidateStatus":"pre_adjudication_preview",
                    "candidateNames":names,"candidateTypes":[candidate["entity_type"] for candidate in candidates],
                    "workerAdjudicationComplete":all(region.get("adjudication",{}).get("action") in {"retain","select_hypothesis","ai_transcription","suppress","uncertain"} for region in regions),
                    "visualAdjudications":visual_actions,"missingExpectedNames":missing,"engineManifest":page.artifact["engineManifest"],
                    "seconds":round(time.monotonic()-start,3),"maxRssKiB":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss})
                if missing:
                    failures.append({"pageNumber":number,"missingExpectedNames":missing})
                if any(region["ordinaryProse"] for region in regions if region["role"] in {"picture","unknown"}):
                    failures.append({"pageNumber":number,"nonTextProseLeakage":True})
            fixtures=manifest["fixtures"]
            require_held_out_polarities(fixtures)
            paths=[]
            for index,fixture in enumerate(fixtures):
                self.assertEqual(fixture["partition"],"held_out")
                self.assertEqual(fixture["sourceWorkId"],manifest["source"]["workIdentity"])
                path=root/f"fixture-{index}.json"
                path.write_text(json.dumps(fixture))
                paths.append(path)
            workspace=root/"evaluation"
            workspace.mkdir()
            stage_fixture_crops(paths,workspace,storage_root=corpus)
            for fixture in fixtures:
                result=evaluate_component(fixture,workspace=workspace)
                report["components"].append(result)
                if not result["ok"]:
                    failures.append(result)
                if fixture.get("imageOnlyNegative"):
                    from climbing_ingest_worker.component_evaluation import staged_crop_path
                    crop=staged_crop_path(workspace,fixture["sourceCrop"]["sha256"])
                    page=next(parser.iter_parse("image/png",crop,root,str(uuid4()),str(uuid4())))
                    job=IngestionJob(str(uuid4()),str(uuid4()),str(crop),"image/png",crop.name,fixture["sourceCrop"]["sha256"])
                    leaked=bool(page.text_content or extract_candidates(job,page))
                    report["components"].append({"id":fixture["id"],"imageOnlyNegative":True,"ok":not leaked,
                        "ordinaryText":page.text_content or "","candidateCount":len(extract_candidates(job,page))})
                    if leaked:
                        failures.append(report["components"][-1])
        report["failures"]=failures
        output=Path("/qualification")/f"independent-result-{manifest['implementationCommit']}.json"
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
        print(json.dumps({"report":str(output),"pages":len(report["pages"]),"components":len(report["components"]),"failures":failures},ensure_ascii=False),flush=True)
        self.assertEqual(failures,[])


if __name__=="__main__":
    unittest.main()
