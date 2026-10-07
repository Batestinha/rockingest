import unittest

from climbing_ingest_worker.visual_observations import bound_visual_readings, validate_visual_reading


class VisualObservationTest(unittest.TestCase):
    def reading(self, kind="rating", **data):
        return {"kind": kind, "regionId": "region", "cropSha256": "a" * 64,
            "boundingBox": {"x": .2, "y": .2, "width": .5, "height": .5},
            "sourceWording": "Equipamento", "data": data or {"criterion": "equipment", "filled": [1, .5, 0], "direction": "higher_is_more", "declaredScale": "3 publisher stars"}}

    def bound(self, reading):
        regions = {"regions": [{"regionId": "region", "cropSha256": "a" * 64, "role": "picture",
            "boundingBox": {"x": .1, "y": .1, "width": .8, "height": .8}}]}
        return bound_visual_readings([reading], regions, source_document_id="document", source_page_id="page", runtime_review_id="review", extraction_version="version")[0]

    def test_partial_rating_is_source_bound_and_missing_subject_remains_missing(self):
        result = self.bound(self.reading())
        self.assertEqual(result["numerator"], 1.5)
        self.assertEqual(result["denominator"], 3)
        self.assertEqual(result["subjectName"], "")
        self.assertEqual(result["disposition"], "unresolved")
        self.assertEqual(result["provenance"]["runtimeReviewId"], "review")
        self.assertEqual(result["provenance"]["origin"], "codex_proposed")

    def test_pictogram_absence_or_inactivity_never_invents_false(self):
        for state in ("absent", "inactive", "active", "unknown"):
            result = self.bound(self.reading("pictogram", criterion="children", observedState=state, shape="child", colours=["grey"]))
            self.assertEqual(result["value"], "unknown")

    def test_legend_stays_unresolved_and_unscoped_until_human_context(self):
        result = self.bound(self.reading("legend", symbols=[{"shape": "star", "colours": ["black"], "label": "Equipamento", "meaning": "publisher equipment assessment", "category": "rating", "state": "active"}]))
        self.assertEqual(result["symbols"][0]["disposition"], "unresolved")
        self.assertNotIn("editionAssertionId", result)
        self.assertNotIn("stampId", result)

    def test_chart_totals_never_emit_routes_and_estimation_needs_uncertainty(self):
        reading = self.reading("chart", title="Grades", scope="edition", horizontalAxis="grade", verticalAxis="count", unit="routes",
            categories=[{"category": "6a", "value": 4, "basis": "estimated", "uncertainty": .5}], statedTotal=40)
        result = self.bound(reading)
        self.assertIn("total conflicts", result["uncertainty"])
        self.assertNotIn("routes", result)
        reading["data"]["categories"][0]["uncertainty"] = 0
        with self.assertRaises(ValueError):
            self.bound(reading)

    def test_forged_authority_unknown_fields_stale_crops_and_outside_labels_fail(self):
        for changed in ({"stampId": "fake"}, {"cropSha256": "b" * 64}, {"boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.bound({**self.reading(), **changed})
        with self.assertRaises(ValueError):
            self.bound(self.reading("topo_labels", labels=[{"text": "1", "boundingBox": {"x": 0, "y": 0, "width": .1, "height": .1}, "alternatives": []}]))


if __name__ == "__main__":
    unittest.main()
