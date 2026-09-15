"""Original-PDF qualification; private source bytes never enter the repository."""
import hashlib
import json
import os
import resource
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

from climbing_ingest_worker.candidates import extract_candidates
from climbing_ingest_worker.db import IngestionJob
from climbing_ingest_worker.evidence import file_sha256
from climbing_ingest_worker.parsers import DoclingParser
from climbing_ingest_worker.ocr_regions import apply_action
from climbing_ingest_worker.ocr_adjudication import page_after_adjudication


@unittest.skipUnless(os.environ.get("ROCKINGEST_DEVELOPMENT_CORPUS") == "1", "explicit private development corpus qualification")
class DevelopmentCorpusTest(unittest.TestCase):
    def test_original_malveira_introduction_and_route_table(self):
        source=Path("/corpus/malveira-portugal.pdf")
        digest="df4aa805d29b25ca2112073fcbf18e7ac271a8c850b66086e8c26caea7b991dc"
        self.assertEqual(file_sha256(source),digest)
        report=[]
        with tempfile.TemporaryDirectory() as directory:
            parser=DoclingParser()
            # Reuse the exact native model while retaining one source page at a
            # time. These page selections are development evidence only.
            converter=parser._converter()
            parser._converter=lambda:converter
            for number in (1,5):
                start=time.monotonic()
                job=IngestionJob(str(uuid4()),str(uuid4()),str(source),"application/pdf","private.pdf",digest)
                pages=list(parser.iter_parse(job.media_type,source,Path(directory),job.source_document_id,job.run_id,page_range=(number,number)))
                self.assertEqual(len(pages),1)
                page=pages[0]
                self.assertEqual(page.page_number,number)
                regions=page.artifact["ocrRegionSet"]["regions"]
                candidates=extract_candidates(job,page)
                report.append({"sourceSha256":digest,"page":number,"imageSha256":file_sha256(Path(page.image_storage_path)),
                    "regions":len(regions),"admittedTextRegions":sum(bool(r["ordinaryProse"]) for r in regions),
                    "tables":len(page.artifact["tables"]),"candidateNames":[c["display_name"] for c in candidates],
                    "cropDigests":[r["cropSha256"] for r in regions],"modelManifestSha256":page.artifact["engineManifest"]["doclingModels"]["manifestSha256"],
                    "seconds":round(time.monotonic()-start,3),"maxRssKiB":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss})
                if number==1:
                    self.assertIn("MALVEIRA",page.text_content or "",json.dumps(report[-1]))
                else:
                    self.assertTrue(any("TOUROS DE MORTE" in c["display_name"].upper() for c in candidates),json.dumps(report[-1]))
                    target=next(r for r in regions if "SALSA LATINA" in r.get("nativeRowText",""))
                    # This development transcription is read from the original
                    # source image. It exercises the typed visual fallback;
                    # it is neither a production review nor a human stamp.
                    transcribed=apply_action(target,{"action":"ai_transcription","regionId":target["regionId"],
                        "cropSha256":target["cropSha256"],"boundingBox":target["boundingBox"],"role":"text",
                        "reason":"Development original-PDF visual annotation","text":"2. SALSA LATINA 6a"},runtime_review_id="development-fixture")
                    final=page_after_adjudication(page,[transcribed if r["regionId"]==target["regionId"] else r for r in regions])
                    self.assertTrue(any(c["display_name"].upper()=="SALSA LATINA" for c in extract_candidates(job,final)))
                    self.assertEqual(transcribed["textProvenance"]["origin"],"codex_visual_transcription")
                    report[-1]["visualFallback"]={"text":"2. SALSA LATINA 6a","cropSha256":target["cropSha256"],
                        "boundingBox":target["boundingBox"],"observedInOcr":transcribed["textProvenance"]["observedInOcr"]}
                self.assertTrue(all(r.get("admissionBasis") != "unqualified_confidence_only" for r in regions))
                self.assertTrue(all(not r["ordinaryProse"] for r in regions if r["role"] in {"picture","unknown"}))
        print(json.dumps({"schemaVersion":"rockingest-development-qualification.v1","editionConfirmed":False,"pages":report},ensure_ascii=False),flush=True)


if __name__ == "__main__":
    unittest.main()
