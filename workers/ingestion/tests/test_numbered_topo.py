import unittest

from PIL import Image, ImageDraw

from climbing_ingest_worker.topo_extraction import detect_topo, match_topo_labels


class NumberedTopoTests(unittest.TestCase):
    def plate(self, strokes, marks, *, paint_marks=True):
        im = Image.new("RGB",(320,240),"#988574")
        draw = ImageDraw.Draw(im)
        colour = (27,43,209)
        for stroke in strokes:
            draw.line(stroke,fill=colour,width=4)
        labels = []
        for text,x,y in marks:
            if paint_marks:
                draw.ellipse((x-8,y-8,x+8,y+8),fill=colour)
                draw.point((x,y),fill="white")
            labels.append({"text":text,"colour":"blue","verified":True,
                           "boundingBox":{"x":(x-8)/320,"y":(y-8)/240,"width":16/320,"height":16/240}})
        return detect_topo(im,asset_sha256="a"*64,source_role="numbered_photo",labels=labels)

    def test_two_discs_qualify_one_line_and_the_plain_tip(self):
        result = self.plate([[(85,200),(85,30)]],[("2",85,200),("2",85,85)])
        line, = result["features"]
        self.assertEqual(line["displayLabel"],"2")
        self.assertEqual(len(line["sourceAnchors"]),2)
        points, = line["polylines"]
        self.assertAlmostEqual(points[0][1]*240,200,delta=3)
        self.assertAlmostEqual(points[-1][1]*240,30,delta=3)

    def test_plain_fork_is_located_and_never_assigned_by_proximity(self):
        result = self.plate([[(85,210),(85,110),(46,47)],[(85,110),(125,42)]],[("4.1",85,204)])
        self.assertFalse(result["features"])
        issue, = result["issues"]
        self.assertEqual(issue["code"],"ambiguous_junction")
        self.assertAlmostEqual(issue["point"][1]*240,110,delta=6)

    def test_label_rectangle_alone_cannot_create_a_stroke(self):
        self.assertFalse(self.plate([], [("1",100,70)], paint_marks=False)["features"])

    def test_numbered_limbs_may_share_the_only_upper_tip(self):
        strokes = [[(74,204),(95,155),(140,96),(150,39)],
                   [(221,214),(191,158),(140,96)]]
        labels = [("4",95,155),("5",191,158)]
        result = self.plate(strokes,labels)
        self.assertEqual({f["displayLabel"] for f in result["features"]},{"4","5"})
        for feature in result["features"]:
            points, = feature["polylines"]
            self.assertAlmostEqual(points[-1][1]*240,39,delta=4)
        extra = self.plate([*strokes,[(145,68),(183,56)]],labels)
        self.assertFalse(extra["features"])
        self.assertFalse(self.plate(strokes,labels[:1])["features"])

    def test_source_scope_and_decimal_identity(self):
        scope = ["one face"]
        rows = [{"id":label,"sourceDocumentId":"photo","entityType":"numbered_climb",
                 "sourceLocalIdentity":{"sourceLabel":label,"hierarchy":scope,"hierarchyCertain":True}}
                for label in ("41","4.1")]
        f = [{"id":"ink","displayLabel":"4.1"}]
        self.assertEqual(match_topo_labels(f,rows,source_document_id="photo",hierarchy=scope)[0]["sourceCandidateId"],"4.1")
        self.assertEqual(match_topo_labels(f,rows,source_document_id="photo",hierarchy=["another face"])[0]["status"],"needs_match_review")
