"""Re-run the native ink-registration step on one reading in its original photograph."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium

from rockingest_engine.source_topos import _image_bytes
from rockingest_engine import topo_repair


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("pdf", "reading", "output"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--page", type=int, required=True)
    parser.add_argument("--panel", type=int, required=True)
    parser.add_argument("--number", required=True)
    args = parser.parse_args()
    panels = json.loads(args.reading.read_bytes())["photos"]
    panel, = (p for p in panels if (p["page"], p["panel"]) == (args.page, args.panel))
    line, = (line for line in panel["lines"] if line["number"] == args.number)
    with pdfium.PdfDocument(str(args.pdf)) as pdf, closing(pdf[args.page-1]) as page:
        obj, = (o for o in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                if sha256(_image_bytes(o)).hexdigest() == panel["originalPhotoSha256"])
        with closing(obj.get_bitmap()) as bitmap:
            rgb = np.asarray(bitmap.to_pil().convert("RGB"))
        left, top, right, bottom = panel["frame"]
        points = [{"x":(x-left)/(right-left), "y":(y-top)/(bottom-top)} for x,y in line["points"]]
        reach = max(topo_repair.CORRIDOR_SMALLEST, round(max(rgb.shape[:2]) * topo_repair.CORRIDOR_SHARE))
        repaired = topo_repair.follow_ink(rgb, {"points":points}, reach)
    result = {"page":args.page, "panel":args.panel, "rock":panel["rock"], "number":args.number,
              "originalPhotoSha256":panel["originalPhotoSha256"], "recipe":topo_repair.LINE_TRACING_RECIPE,
              "points":[[left+pt["x"]*(right-left), top+pt["y"]*(bottom-top)] for pt in repaired]}
    with args.output.open("x") as stream:
        json.dump(result,stream)


if __name__ == "__main__":
    main()
