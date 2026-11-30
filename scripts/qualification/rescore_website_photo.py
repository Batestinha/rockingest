"""Recheck a saved multipitch route's receiver photos under the two frozen references."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from verify_website_pitches import appearance_passed, clean_check, reference


def rescore(evidence, gold, number):
    references=[reference(gold,revision) for revision in (1,2)]
    with ZipFile(evidence) as archive:
        manifest=json.loads(archive.read("manifest.json"))["files"]
        def saved(path,sha=None):
            raw=archive.read(path)
            actual=hashlib.sha256(raw).hexdigest()
            if manifest[path]["sha256"]!=actual or sha and actual!=sha:
                raise ValueError(f"Retained media or report hash differs for {path}")
            return raw
        old=json.loads(saved("run/receiver-score.json"))
        route,=(r for r in old["multipitchAudit"] if r["number"]==number)
        out={"route":route["name"],"historicalMissingAppearances":route["missingAppearances"],"scores":[]}
        for revision,ref in enumerate(references,1):
            for obs in route["appearances"]:
                slot=obs["slot"]
                plate,=(p for p in ref["plates"] if p["slot"]==slot)
                source,clean=(obs[k] for k in ("originalMediaSha256","cleanedMediaSha256"))
                data=[saved(f"run/numbered-rendered/{role}-{sha}.jpg",sha) for role,sha in (("original",source),("clean",clean))]
                shape=plate["routes"][number]
                check=clean_check(*data,plate,shape)
                passed=appearance_passed({**obs,"cleanup":check},len(shape["belays"])+1,ref["tolerancePixels"])
                if revision==1 and (check!=obs["cleanup"] or passed!=obs["passed"]):
                    raise ValueError("Frozen photo score did not reproduce")
                out["scores"].append({"slot":slot,"reference":revision,"cleanup":check,"appearancePassed":passed,
                                      "originalSha256":source,"cleanedSha256":clean})
    return out


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence",type=Path,required=True)
    parser.add_argument("--gold",type=Path,default=Path(__file__).with_name("gold"))
    parser.add_argument("--number",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.write_text(json.dumps(rescore(args.evidence,args.gold,args.number),indent=2)+"\n")
