import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw
from climbing_ingest_worker.ocr_regions import (
    admit_region, apply_action, classify_regions, extract_region_set,
    parser_gap_for_action, validate_action, native_aligned_text_rows, run_recipe,
)


class OcrRegionsTest(unittest.TestCase):
    def test_table_rule_removal_requires_both_axes_and_preserves_source_bytes(self):
        from climbing_ingest_worker.ocr_regions import _prepare_image, RECIPES
        image=Image.new("L",(400,300),"white")
        draw=ImageDraw.Draw(image)
        draw.line((20,50,380,50),fill=0,width=2)
        draw.line((20,250,380,250),fill=0,width=2)
        before=image.tobytes()
        prepared,_=_prepare_image(image,{**RECIPES["table_rules_gray_psm6"],"maxScale":1})
        self.assertEqual(prepared.tobytes(),before)
        draw.line((20,50,20,250),fill=0,width=2)
        draw.line((380,50,380,250),fill=0,width=2)
        draw.rectangle((100,100,112,114),fill=0)
        original=image.tobytes()
        prepared,_=_prepare_image(image,{**RECIPES["table_rules_gray_psm6"],"maxScale":1})
        self.assertEqual(prepared.getpixel((200,50)),255)
        self.assertEqual(prepared.getpixel((105,105)),0)
        self.assertEqual(image.tobytes(),original)

    def test_timed_out_recipe_retains_rejected_attempt_without_hiding_engine_failure(self):
        image=Image.new("RGB",(40,40),"white")
        with patch("pytesseract.image_to_data",side_effect=RuntimeError("Tesseract process timeout")):
            result=run_recipe(image,"contrast_psm6")
        self.assertEqual(result["rejectionReason"],"ocr_timeout")
        self.assertEqual(result["words"],[])
        self.assertEqual(result["text"],"")
        self.assertIsNone(result["confidence"])
        self.assertTrue(result["hypothesisId"])
        with patch("pytesseract.image_to_data",side_effect=RuntimeError("missing trained data")), self.assertRaisesRegex(RuntimeError,"missing trained data"):
            run_recipe(image,"contrast_psm6")

    def test_native_aligned_columns_propose_rows_but_never_admit_uncorroborated_text(self):
        blocks=[]
        for index,name in enumerate(("Pedra Bonita","Via da Rocha","Outra Via")):
            for x,width,text in ((.05,.04,f"{index+1}."),(.13,.2,name),(.4,.04,"6a")):
                blocks.append({"text":text,"boundingBox":{"x":x,"y":.1+index*.05,"width":width,"height":.025},"origin":"source_native"})
        rows=native_aligned_text_rows(blocks,[{"role":"picture","boundingBox":{"x":0,"y":0,"width":1,"height":1}}])
        self.assertEqual(len(rows),3)
        self.assertTrue(all(row["layoutRoleConflict"] for row in rows))
        self.assertEqual(rows[0]["nativeRowText"],"1. Pedra Bonita 6a")
        self.assertEqual(native_aligned_text_rows(blocks[:6],[]),[])
        def empty(image,recipe):
            return {"recipe":recipe,"text":"","confidence":None,"words":[],"rejectionReason":"empty_ocr"}
        extracted=extract_region_set(Image.new("RGB",(600,500),"white"),{"regions":rows},manifest={},native_blocks=blocks,recipe_runner=empty)
        self.assertTrue(all(not row["ordinaryProse"] for row in extracted["regions"]))

    def test_native_chart_grade_counts_do_not_become_route_rows(self):
        blocks=[]
        for index,grade in enumerate(("6a","6b","6c")):
            for x,width,text in ((.05,.04,str(index+1)),(.4,.04,grade)):
                blocks.append({"text":text,"boundingBox":{"x":x,"y":.1+index*.05,"width":width,"height":.025}})
        self.assertEqual(native_aligned_text_rows(blocks,[]),[])

    def region(self, role="text", texts=("Mecósdino V7", "Mecósdino V7")):
        return {"regionId": "region:one", "cropSha256": "a" * 64, "role": role,
                "boundingBox": {"x": .1, "y": .1, "width": .8, "height": .3},
                "hypotheses": [{"hypothesisId": f"ocr:{i}", "recipe": recipe, "text": text, "confidence": 78, "rejectionReason": None}
                               for i, (recipe, text) in enumerate(zip(("deskew_gray_psm6", "contrast_psm6"), texts))]}

    def action(self, action, **kwargs):
        return {"action": action, "regionId": "region:one", "cropSha256": "a" * 64, "reason": "Viewed exact source crop", **kwargs}

    def test_variant_agreement_preserves_diacritics_and_real_confidence(self):
        result = admit_region(self.region())
        self.assertEqual(result["admittedText"], "Mecósdino V7")
        self.assertEqual(result["admissionBasis"], "ocr_variant_agreement")
        self.assertEqual(result["hypotheses"][0]["confidence"], 78)

    def test_disagreement_or_repeat_same_recipe_does_not_admit(self):
        region = self.region(texts=("Mecósdino V7", "Mecosdino V8"))
        self.assertFalse(admit_region(region)["ordinaryProse"])

    def test_native_text_requires_independent_agreement(self):
        region = self.region(texts=("Different", "Disagree"))
        region["nativeText"] = "Mecósdino V7"
        self.assertFalse(admit_region(region)["ordinaryProse"])
        region["hypotheses"][0]["text"] = "Mecósdino V7"
        self.assertEqual(admit_region(region)["admissionBasis"], "native_text_agreement")
        region = self.region()
        region["hypotheses"][1]["recipe"] = region["hypotheses"][0]["recipe"]
        self.assertFalse(admit_region(region)["ordinaryProse"])

    def test_negative_photo_crack_contour_logo_border_noise_roles_never_prose(self):
        for role in ("picture", "unknown", "qr_code", "pictogram"):
            for text in ("rock 6a", "1 Crack V7", "CONTOUR 6b", "Logo V8", "IIII 7a", "m0re 6a"):
                with self.subTest(role=role, text=text):
                    result = admit_region(self.region(role, (text, text)))
                    self.assertEqual(result["admittedText"], "")
                    self.assertFalse(result["ordinaryProse"])

    def test_typed_map_and_legend_text_is_not_ordinary_prose(self):
        for role in ("topo_label", "map_label", "coordinate_text", "legend", "chart"):
            result = admit_region(self.region(role))
            self.assertTrue(result["admittedText"])
            self.assertFalse(result["ordinaryProse"])

    def test_two_retries_and_closed_recipe(self):
        region = self.region()
        action = self.action("retry_with_recipe", recipe="rotate90_psm6")
        self.assertEqual(apply_action(region, action, runtime_review_id="review", previous_retry_count=1)["retryCount"], 2)
        with self.assertRaisesRegex(ValueError, "two-attempt"):
            apply_action(region, action, runtime_review_id="review", previous_retry_count=2)
        with self.assertRaisesRegex(ValueError, "allowlisted"):
            validate_action(self.action("retry_with_recipe", recipe="shell -c arbitrary"))

    def test_visual_transcription_provenance_and_gap(self):
        region = self.region("picture", ("???", "???"))
        result = apply_action(region, self.action("ai_transcription", text="Bruce Lee", role="text", boundingBox=region["boundingBox"]), runtime_review_id="review-id")
        self.assertEqual(result["textProvenance"], {"origin": "codex_visual_transcription", "cropSha256": "a" * 64, "boundingBox": region["boundingBox"], "runtimeReviewId": "review-id", "observedInOcr": False})
        self.assertEqual(parser_gap_for_action(region, result)["findingType"], "ocr_missed_text")

    def test_suppressed_dirty_text_creates_negative_gap(self):
        region = self.region()
        result = apply_action(region, self.action("suppress"), runtime_review_id="review-id")
        self.assertEqual(result["admittedText"], "")
        self.assertEqual(parser_gap_for_action(region, result)["findingType"], "ocr_image_gibberish")

    def test_stale_crop_and_outside_transcription_rejected(self):
        region = self.region()
        with self.assertRaisesRegex(ValueError, "different immutable"):
            apply_action(region, {**self.action("retain"), "cropSha256": "b" * 64}, runtime_review_id="review")
        with self.assertRaisesRegex(ValueError, "outside"):
            apply_action(region, self.action("ai_transcription", text="new text", role="text", boundingBox={"x": 0, "y": 0, "width": 1, "height": 1}), runtime_review_id="review")

    def test_picture_only_page_never_invokes_text_ocr(self):
        image = Image.new("RGB", (200, 300), "gray")
        def fail(*args):
            self.fail("Unclassified picture pixels reached ordinary OCR")
        result = extract_region_set(image, {"imageRegions": [{"boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}]}, manifest={"test": "synthetic"}, recipe_runner=fail)
        self.assertEqual(result["regions"][0]["hypotheses"], [])

    def test_region_overflow_and_invalid_bounds_fail(self):
        with self.assertRaisesRegex(ValueError, "256"):
            classify_regions({"regions": [{"role": "text", "boundingBox": {"x": 0, "y": 0, "width": 1, "height": 1}}] * 257})
        with self.assertRaises(ValueError):
            classify_regions({"regions": [{"role": "text", "boundingBox": {"x": .9, "y": 0, "width": .5, "height": 1}}]})


if __name__ == "__main__":
    unittest.main()
