import unittest
from climbing_ingest_worker.guidebook_observations import (
    legend_for_symbol, interpret_pictogram, rating_observation, chart_observation,
    estimate_bar_value, extract_text_attributes, comparable_observations, physical_unit_value,
)


class GuidebookObservationTest(unittest.TestCase):
    def test_missing_symbol_is_unknown_and_inactive_meaning_is_scoped(self):
        definition = {"state": "inactive", "truthValue": "false", "disposition": "accepted"}
        self.assertEqual(interpret_pictogram("absent", definition), "unknown")
        self.assertEqual(interpret_pictogram("active", definition), "unknown")
        self.assertEqual(interpret_pictogram("inactive", definition), "false")

    def test_legend_cannot_cross_editions_and_conflicts_remain_unresolved(self):
        legend = {"sourceWorkId": "work", "editionAssertionId": "edition", "subjectId": "subject", "revision": 1, "stampId": "stamp", "symbols": [{"id": "star", "meaning": "publisher equipment score", "state": "active", "disposition": "accepted"}]}
        args = {"source_work_id": "work", "edition_assertion_id": "edition", "section": None}
        self.assertEqual(legend_for_symbol("star", [legend], **args)["status"], "resolved")
        self.assertEqual(legend_for_symbol("star", [legend, legend], **args)["status"], "unresolved")
        self.assertEqual(legend_for_symbol("star", [legend], **{**args, "edition_assertion_id": "other"})["status"], "unresolved")

    def test_partial_empty_stars_preserve_subjective_scale(self):
        rating = rating_observation(criterion="equipment", filled=[1, .5, 0], direction="higher_is_more", declared_scale="three publisher stars", source_wording="equipment", provenance={"sourceDocumentId": "doc"}, subject_name="crag")
        self.assertEqual(rating["numerator"], 1.5)
        self.assertEqual(rating["denominator"], 3)
        self.assertTrue(rating["subjective"])
        self.assertEqual(rating["disposition"], "unresolved")
        self.assertNotIn("boltCondition", rating)

    def test_chart_explicit_estimated_total_and_no_routes(self):
        args = {"title": "Grades", "scope": "edition inventory", "horizontal_axis": "Font grade", "vertical_axis": "count", "unit": "problems", "provenance": {"sourceDocumentId": "doc"}, "subject_name": "Urso", "source_wording": "grade distribution"}
        value, error = estimate_bar_value(bar_pixels=20, axis_pixels=100, axis_max=30)
        chart = chart_observation(**args, categories=[{"category": "7A", "value": value, "basis": "estimated", "uncertainty": error}], stated_total=100, grade_system="Font")
        self.assertEqual(chart["kind"], "chart")
        self.assertIn("total conflicts", chart["uncertainty"])
        with self.assertRaises(ValueError):
            chart_observation(**args, categories=[{"category": "7A", "value": 2, "basis": "estimated", "uncertainty": 0}])

    def test_duration_retains_wording_units_and_missing_startpoint(self):
        results = extract_text_attributes("Aproximação: 1,5 h\nAltitude: 450 m\nRocha: granito", provenance={"sourceDocumentId": "doc"}, subject_name="crag")
        duration = next(v for v in results if v["attribute"] == "walking_duration")
        self.assertEqual(duration["value"], 1.5)
        self.assertEqual(duration["unit"], "h")
        self.assertIn("Starting point", duration["uncertainty"])
        self.assertEqual(extract_text_attributes("Photo texture says 6A", provenance={"sourceDocumentId": "doc"}, subject_name="crag"), [])

    def test_different_rating_meanings_and_units_not_comparable(self):
        self.assertFalse(comparable_observations({"kind": "rating", "subjectName": "crag", "criterion": "beauty", "denominator": 3}, {"kind": "rating", "subjectName": "crag", "criterion": "equipment", "denominator": 3}))
        self.assertFalse(comparable_observations({"kind": "attribute", "subjectName": "crag", "attribute": "elevation", "unit": "ft"}, {"kind": "attribute", "subjectName": "crag", "attribute": "elevation", "unit": "m"}))

    def test_unit_conversion_is_derived_and_duration_still_needs_the_same_start(self):
        left={"kind":"attribute","subjectName":"crag","attribute":"walking_duration","value":1.5,"unit":"h","startingPoint":"North parking"}
        right={**left,"value":90,"unit":"min"}
        original=dict(left)
        self.assertEqual(physical_unit_value(left)["value"],90.)
        self.assertEqual(physical_unit_value(left)["unit"],"min")
        self.assertEqual(left,original)
        self.assertTrue(comparable_observations(left,right))
        self.assertFalse(comparable_observations(left,{**right,"startingPoint":"South parking"}))
        self.assertFalse(comparable_observations({**left,"startingPoint":None},{**right,"startingPoint":None}))
        feet={"kind":"attribute","subjectName":"crag","attribute":"elevation","value":1000,"unit":"ft"}
        self.assertAlmostEqual(physical_unit_value(feet)["value"],304.8)
        self.assertTrue(comparable_observations(feet,{**feet,"value":304.8,"unit":"m"}))
        for unit,value in (("unknown",2),("ft",float("nan")),("ft",True),("ft",-1)):
            self.assertIsNone(physical_unit_value({**feet,"unit":unit,"value":value}))


if __name__ == "__main__":
    unittest.main()
