import json
import math
import unittest
from PIL import Image, ImageDraw
from climbing_ingest_worker.topo_extraction import detect_topo, match_topo_labels, simplify_path
from climbing_ingest_worker.evidence import validate_paths


class TopoExtractionTest(unittest.TestCase):
    def image(self, colour):
        image = Image.new("RGB", (400, 400), "white")
        ImageDraw.Draw(image).line([(100, 350), (130, 220), (120, 100), (170, 50)], fill=colour, width=4)
        return image

    def test_color_and_monochrome_strokes_remain_unresolved(self):
        for colour in ("red", "black", "blue"):
            with self.subTest(colour=colour):
                result = detect_topo(self.image(colour), asset_sha256="a" * 64)
                self.assertGreaterEqual(len(result["features"]), 1)
                self.assertTrue(all(f["disposition"] == "unresolved" for f in result["features"]))
                self.assertTrue(all(not f.get("target") for f in result["features"]))

    def test_map_role_and_excluded_table_do_not_become_topo_routes(self):
        self.assertEqual(detect_topo(self.image("black"), asset_sha256="a" * 64, source_role="access_map")["features"], [])
        result = detect_topo(self.image("red"), asset_sha256="a" * 64, excluded_boxes=[{"x": 0, "y": 0, "width": 1, "height": 1}])
        self.assertEqual(result["features"], [])

    def test_geometry_serialization_round_trips_within_two_pixels(self):
        source = [[x, 30 + math.sin(x / 8) * 3] for x in range(10, 200)]
        simplified = simplify_path(source)
        encoded = json.loads(json.dumps([[x / 400, y / 400] for x, y in simplified]))
        restored = [[x * 400, y * 400] for x, y in encoded]
        self.assertLess(max(math.dist(a, b) for a, b in zip(simplified, restored)), 1e-4)
        def distance(point, a, b):
            dx, dy = b[0] - a[0], b[1] - a[1]
            t = max(0, min(1, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy)))
            return math.dist(point, [a[0] + t * dx, a[1] + t * dy])
        self.assertLessEqual(max(min(distance(p, a, b) for a, b in zip(restored, restored[1:])) for p in source), 2)

    def test_geometry_bounds_fail_explicitly(self):
        for paths in ([[[0, 0], [1.1, 0]]], [[ [0, 0], [1, 1] ]] * 9, [[[0, 0]] * 513]):
            with self.assertRaises(ValueError):
                validate_paths(paths)

    def test_label_match_ignores_grade_and_rejects_competitors(self):
        features = [{"id": "f1", "displayLabel": "10"}]
        candidate = {"id": "c1", "sourceDocumentId": "doc", "entityType": "boulder_problem", "name": "New route", "grade": "V7", "sourceLocalIdentity": {"sourceLabel": "10", "hierarchy": ["Urso"], "hierarchyCertain": True}}
        result = match_topo_labels(features, [candidate], source_document_id="doc", hierarchy=["Urso"])
        self.assertEqual(result[0]["sourceCandidateId"], "c1")
        other = {**candidate, "id": "c2", "grade": "V8"}
        result = match_topo_labels(features, [candidate, other], source_document_id="doc", hierarchy=["Urso"])
        self.assertEqual(result[0]["status"], "needs_match_review")
        result = match_topo_labels(features, [candidate], source_document_id="doc", hierarchy=["Other"])
        self.assertEqual(result[0]["candidateIds"], [])

    def test_intersection_never_invents_catalog_target(self):
        image = self.image("red")
        ImageDraw.Draw(image).line([(30, 150), (300, 280)], fill="red", width=4)
        result = detect_topo(image, asset_sha256="a" * 64)
        self.assertTrue(result["features"])
        self.assertTrue(all(f["disposition"] == "unresolved" for f in result["features"]))

    def test_dashed_topo_keeps_one_source_line_without_route_identity(self):
        image=Image.new("RGB",(500,400),"white")
        draw=ImageDraw.Draw(image)
        for y in range(40,340,24):
            draw.line([(200,y),(200,y+12)],fill="red",width=3)
        result=detect_topo(image,asset_sha256="a"*64)
        self.assertEqual(len(result["features"]),1,result)
        feature=result["features"][0]
        self.assertEqual(result["strokeStyles"][feature["id"]]["style"],"dashed")
        self.assertEqual(feature["displayLabel"],"")
        self.assertEqual(feature["disposition"],"unresolved")
        self.assertEqual(len(feature["polylines"]),1)

    def test_photo_texture_does_not_become_dark_topo_paths_and_colour_overlay_survives(self):
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        rng=np.random.default_rng(2906)
        texture=np.clip(rng.normal(135,47,(400,400)),0,255).astype(np.uint8)
        image=Image.fromarray(texture).convert("RGB")
        # Larger dark crack-like marks deliberately tempt connected-component
        # tracing; this synthetic development source contains no route overlay.
        draw=ImageDraw.Draw(image)
        for x in range(30,380,35):
            draw.line([(x,380),(x+10,210),(x-15,25)],fill="#222222",width=3)
        self.assertTrue(photographic_texture(image))
        negative=detect_topo(image,asset_sha256="a"*64)
        self.assertEqual(negative["features"],[])
        self.assertTrue(any(issue["code"]=="monochrome_photo_texture_requires_explicit_trace" for issue in negative["issues"]))
        draw.line([(200,370),(220,250),(180,130),(230,20)],fill="red",width=4)
        positive=detect_topo(image,asset_sha256="b"*64)
        self.assertEqual(len(positive["features"]),1)
        self.assertEqual(positive["features"][0]["disposition"],"unresolved")

    def test_monochrome_overlay_on_smooth_tonal_background_remains_supported(self):
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        background=np.tile(np.linspace(60,210,400,dtype=np.uint8),(400,1))
        image=Image.fromarray(background).convert("RGB")
        ImageDraw.Draw(image).line([(120,360),(180,40)],fill="black",width=4)
        self.assertFalse(photographic_texture(image))
        self.assertTrue(detect_topo(image,asset_sha256="a"*64)["features"])


if __name__ == "__main__":
    unittest.main()
