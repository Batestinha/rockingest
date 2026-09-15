import copy
import math
import unittest
from uuid import UUID
from climbing_ingest_worker.georeference import fit_affine, geographic_geometry, utm_crs


def test_projection(points, source, target):
    # Exact affine projection fixture; production tests also exercise GDAL.
    if source == "EPSG:4326":
        return [[500_000 + (p[0] + 9) * 100_000, 4_000_000 + (p[1] - 38) * 100_000] for p in points]
    return [[-9 + (p[0] - 500_000) / 100_000, 38 + (p[1] - 4_000_000) / 100_000] for p in points]


class GeoreferenceTest(unittest.TestCase):
    def anchors(self):
        result = []
        for i, (x, y, role) in enumerate(((0, 0, "fit"), (1000, 0, "fit"), (0, 1000, "fit"), (1000, 1000, "fit"), (300, 400, "check")), 1):
            result.append({"id": str(UUID(int=i)), "pixel": [x, y], "coordinates": [-9 + x / 100_000, 38 + y / 100_000], "crs": "EPSG:4326", "role": role, "reference": "independent surveyed fixture", "reviewerUserId": str(UUID(int=9)), "uncertaintyMeters": 1})
        return result

    def fit(self, anchors=None, precision=1):
        return fit_affine(anchors or self.anchors(), width=1000, height=1000, source_precision_meters=precision, project=test_projection, engine={"gdalVersion": "fixture", "projVersion": "fixture", "manifestSha256": "a" * 64})

    def test_overdetermined_affine_independent_error_and_budget(self):
        result = self.fit()
        self.assertEqual(result["state"], "georeference_proposed")
        self.assertEqual(result["issues"], [])
        self.assertAlmostEqual(result["uncertaintyMeters"], 2, places=6)
        self.assertLess(result["independentCheckErrorsMeters"][0]["error"], 1e-6)

    def test_good_fit_does_not_hide_bad_independent_check(self):
        anchors = self.anchors()
        anchors[-1]["coordinates"][0] += 15 / 100_000
        result = self.fit(anchors)
        self.assertIn("independent_check_exceeds_10m", result["issues"])

    def test_uncertainty_can_fail_despite_good_residuals(self):
        self.assertIn("conservative_uncertainty_exceeds_10m", self.fit(precision=10)["issues"])

    def test_unknown_precision_degenerate_or_duplicate_anchor_fails(self):
        with self.assertRaises(ValueError):
            self.fit(precision=float("nan"))
        anchors = self.anchors()
        anchors[1]["pixel"] = anchors[0]["pixel"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            self.fit(anchors)
        anchors = self.anchors()
        for anchor in anchors:
            anchor["pixel"][1] = 0
        with self.assertRaises(ValueError):
            self.fit(anchors)

    def test_independent_check_must_be_inside_fitting_extent(self):
        anchors = self.anchors()
        anchors[-1]["pixel"] = [1000, 200]
        with self.assertRaisesRegex(ValueError, "outside"):
            self.fit(anchors)

    def test_image_only_and_proposal_cannot_publish_geography(self):
        for alignment in ({"state": "image_only"}, self.fit()):
            with self.assertRaisesRegex(ValueError, "accepted"):
                geographic_geometry({"type": "Point", "coordinates": [.5, .5]}, alignment, width=1000, height=1000, project=test_projection)

    def test_output_lon_lat_and_unsupported_extrapolation(self):
        alignment = {**self.fit(), "state": "georeference_accepted"}
        output = geographic_geometry({"type": "Point", "coordinates": [.3, .4]}, alignment, width=1000, height=1000, project=test_projection)
        self.assertAlmostEqual(output["coordinates"][0], -8.997)
        self.assertAlmostEqual(output["coordinates"][1], 38.004)
        alignment["validityExtent"] = [[0, 0], [500, 0], [500, 500], [0, 500], [0, 0]]
        with self.assertRaisesRegex(ValueError, "extrapolate"):
            geographic_geometry({"type": "Point", "coordinates": [.9, .9]}, alignment, width=1000, height=1000, project=test_projection)

    def test_utm_axis_hemisphere_and_extent(self):
        self.assertEqual(utm_crs([[-9, 38]]), "EPSG:32629")
        self.assertEqual(utm_crs([[18, -34]]), "EPSG:32734")
        with self.assertRaises(ValueError):
            utm_crs([[-9, 90]])


if __name__ == "__main__":
    unittest.main()
