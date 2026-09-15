"""Explicit native qualification, executed only in the isolated engine lane."""
import os
import unittest
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from climbing_ingest_worker.georeference import fit_affine, gdal_manifest, gdal_project, geographic_geometry
from climbing_ingest_worker.ocr_regions import admit_region, run_recipe


@unittest.skipUnless(os.environ.get("ROCKINGEST_NATIVE_TESTS") == "1", "explicit native extraction qualification")
class NativeExtractionTest(unittest.TestCase):
    def text_image(self, text, *, foreground="black"):
        image = Image.new("RGB", (1050, 180), "white")
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 44)
        ImageDraw.Draw(image).text((35, 45), text, font=font, fill=foreground)
        return image

    def test_native_tesseract_diacritics_low_contrast_and_rotation(self):
        for image, recipe in [
            (self.text_image("Mecósdino 6a+"), "contrast_psm6"),
            (self.text_image("Aproximação 20 minutos", foreground="#999999"), "adaptive_psm6"),
            (self.text_image("Pedra do Urso").rotate(-90, expand=True), "rotate90_psm6"),
        ]:
            with self.subTest(recipe=recipe):
                result = run_recipe(image, recipe)
                self.assertIsNone(result["rejectionReason"])
                self.assertTrue(result["words"])
                self.assertTrue(all(0 <= word["confidence"] <= 100 for word in result["words"]))
                expected = {"contrast_psm6": "Mecósdino", "adaptive_psm6": "Aproximação", "rotate90_psm6": "Pedra do Urso"}[recipe]
                self.assertIn(expected, result["text"])

    def test_native_negative_texture_kept_out_of_prose(self):
        image = Image.new("RGB", (400, 300), "white")
        draw = ImageDraw.Draw(image)
        for offset in range(0, 300, 17):
            draw.arc((offset - 150, offset - 100, offset + 230, offset + 200), 5, 340, fill="black", width=2)
        hypotheses = [run_recipe(image, recipe) for recipe in ("contrast_psm6", "adaptive_psm6")]
        result = admit_region({"role": "picture", "hypotheses": hypotheses})
        self.assertFalse(result["ordinaryProse"])
        self.assertEqual(result["admittedText"], "")

    def anchors(self, check_error=0):
        pixels = [[0, 0], [1000, 0], [1000, 1000], [0, 1000], [500, 450]]
        projected = [[485000 + p[0] * .2, 4286000 - p[1] * .2] for p in pixels]
        projected[-1][0] += check_error
        coordinates = gdal_project(projected, "EPSG:32629", "EPSG:4326")
        return [{"id": str(uuid4()), "pixel": pixel, "coordinates": coordinate, "crs": "EPSG:4326",
                 "role": "check" if index == 4 else "fit", "reference": f"Independent survey control {index}",
                 "reviewerUserId": str(uuid4()), "uncertaintyMeters": 1}
                for index, (pixel, coordinate) in enumerate(zip(pixels, coordinates))]

    def test_native_affine_projection_round_trip_and_uncertainty_gate(self):
        manifest = gdal_manifest()
        self.assertIn("3.10.3", manifest["gdalVersion"])
        self.assertEqual(manifest["projVersion"], "9.6.0")
        fitted = fit_affine(self.anchors(), width=1000, height=1000, source_precision_meters=1)
        self.assertEqual(fitted["fitCrs"], "EPSG:32629")
        self.assertEqual(fitted["issues"], [])
        self.assertLess(fitted["independentCheckErrorsMeters"][0]["error"], .001)
        accepted = {**fitted, "state": "georeference_accepted"}
        point = geographic_geometry({"type": "Point", "coordinates": [.5, .45]}, accepted, width=1000, height=1000)
        self.assertEqual(point["type"], "Point")
        self.assertAlmostEqual(point["coordinates"][0], fitted["anchors"][-1]["coordinates"][0], places=7)
        failed = fit_affine(self.anchors(check_error=9), width=1000, height=1000, source_precision_meters=1)
        self.assertGreater(failed["uncertaintyMeters"], 10)
        self.assertTrue(failed["issues"])
        with self.assertRaises(ValueError):
            geographic_geometry({"type": "Point", "coordinates": [.5, .45]}, {**failed, "state": "georeference_accepted"}, width=1000, height=1000)


if __name__ == "__main__":
    unittest.main()
