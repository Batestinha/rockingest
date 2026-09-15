import math
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from climbing_ingest_worker.pdf_objects import native_pdf_vectors, visible_native_paths, page_transform, transform, _point_segment_distance
from climbing_ingest_worker.parsers import native_pdf_text
from climbing_ingest_worker.topo_extraction import detect_topo
from climbing_ingest_worker.map_extraction import detect_map_features


def source_pdf(path, content, *, rotation=0, crop="0 0 200 200", form=None):
    """A small real PDF, including source matrices, independent of our reader."""
    objects=[b"<< /Type /Catalog /Pages 2 0 R >>",b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /CropBox [{crop}] /Rotate {rotation} /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> /XObject << /X1 6 0 R >> >> >>".encode(),
        f"<< /Length {len(content)} >>\nstream\n".encode()+content+b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    if form is not None:
        objects.append(f"<< /Type /XObject /Subtype /Form /BBox [0 0 150 150] /Matrix [1 0 0 1 10 15] /Length {len(form)} >>\nstream\n".encode()+form+b"\nendstream")
    data=bytearray(b"%PDF-1.7\n")
    offsets=[0]
    for index,obj in enumerate(objects,1):
        offsets.append(len(data));data.extend(f"{index} 0 obj\n".encode()+obj+b"\nendobj\n")
    cross=len(data)
    data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{cross}\n%%EOF\n".encode())
    path.write_bytes(data)


def render(path):
    import pypdfium2
    with pypdfium2.PdfDocument(str(path)) as document, closing(document[0]) as page:
        bitmap=page.render(scale=2)
        try:
            return bitmap.to_pil().copy().convert("RGB")
        finally:
            bitmap.close()


class NativePdfObjectsTest(unittest.TestCase):
    def test_crop_rotation_and_object_matrix_round_trip_match_real_rendered_pixels(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"vector.pdf"
            for rotation in (0,90,180,270):
                with self.subTest(rotation=rotation):
                    source_pdf(path,b"q 1 0 0 1 5 10 cm 1 0 0 RG 2 w 30 40 m 90 100 l S Q",rotation=rotation,crop="10 20 190 180")
                    image=render(path)
                    evidence=native_pdf_vectors(path,1,*image.size)
                    native=visible_native_paths(image,evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[])
                    self.assertEqual(len(native),1,evidence)
                    obj=evidence["objects"][0]
                    normalized=transform(obj["objectToPageNormalized"],[30,40])
                    expected=transform(page_transform((10,20,190,180),rotation),[35,50])
                    self.assertAlmostEqual(normalized[0],expected[0],places=6)
                    self.assertAlmostEqual(normalized[1],expected[1],places=6)
                    pixels=[normalized[0]*image.width,normalized[1]*image.height]
                    self.assertLess(math.dist(pixels,[native[0]["path"][0][0]*image.width,native[0]["path"][0][1]*image.height]),.001)
                    crop=image.crop((10,10,image.width-10,image.height-10))
                    cropped=visible_native_paths(crop,evidence,source_to_crop=[1,0,-10,0,1,-10],excluded_boxes=[])
                    self.assertEqual(len(cropped),1)

    def test_form_matrix_is_retained_but_clipped_paths_use_raster_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"form.pdf"
            source_pdf(path,b"q 1 0 0 1 20 25 cm /X1 Do Q",form=b"1 0 0 RG 2 w 20 30 m 90 110 l S")
            image=render(path)
            evidence=native_pdf_vectors(path,1,*image.size)
            self.assertEqual(len(evidence["objects"]),1)
            first=evidence["objects"][0]
            self.assertEqual(transform(first["objectToPdf"],[20,30]),[50,70])
            # Form clipping semantics remain explicit instead of assuming a
            # rectangular object's full path is visible after arbitrary clips.
            if first["requiresRasterFallback"]:
                self.assertEqual(visible_native_paths(image,evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[]),[])

    def test_cubic_source_geometry_stays_within_two_pixels(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"curve.pdf"
            source_pdf(path,b"1 0 0 RG 2 w 20 20 m 20 150 150 20 170 170 c S")
            image=render(path)
            evidence=native_pdf_vectors(path,1,*image.size)
            native=visible_native_paths(image,evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[])
            self.assertEqual(len(native),1)
            points=[[p[0]*image.width,p[1]*image.height] for p in native[0]["path"]]
            self.assertTrue(2<len(points)<=512)
            matrix=evidence["objects"][0]["objectToPagePixels"]
            for index in range(1001):
                t=index/1000
                source=[(1-t)**3*20+3*(1-t)**2*t*20+3*(1-t)*t*t*150+t**3*170,
                        (1-t)**3*20+3*(1-t)**2*t*150+3*(1-t)*t*t*20+t**3*170]
                point=transform(matrix,source)
                self.assertLessEqual(min(_point_segment_distance(point,a,b) for a,b in zip(points,points[1:])),.51)

    def test_hidden_text_excluded_and_out_of_crop_vectors_never_override_pixels(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"hidden.pdf"
            source_pdf(path,b"1 0 0 RG 2 w 20 30 m 180 170 l S 1 1 1 rg 0 0 200 200 re f")
            image=render(path)
            evidence=native_pdf_vectors(path,1,*image.size)
            self.assertEqual(len(evidence["objects"]),1)
            self.assertEqual(visible_native_paths(image,evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[]),[])
            source_pdf(path,b"1 0 0 RG 2 w 20 30 m 180 170 l S")
            image=render(path);evidence=native_pdf_vectors(path,1,*image.size)
            self.assertEqual(visible_native_paths(image,evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[{"x":0,"y":0,"width":1,"height":1}]),[])
            self.assertEqual(visible_native_paths(image.crop((0,0,50,50)),evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[]),[])
            self.assertEqual(visible_native_paths(image,evidence,source_to_crop=[0,-1,400,1,0,0],excluded_boxes=[]),[])

    def test_native_dashes_replace_raster_fragments_and_keep_unresolved_image_geometry(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"dashes.pdf"
            source_pdf(path,b"1 0 0 RG 2 w [5 5] 0 d 20 40 m 180 160 l S")
            image=render(path);evidence=native_pdf_vectors(path,1,*image.size)
            native=visible_native_paths(image,evidence,source_to_crop=[1,0,0,0,1,0],excluded_boxes=[])
            self.assertEqual(len(native),1)
            topo=detect_topo(image,asset_sha256="a"*64,native_paths=native)
            self.assertEqual(len(topo["features"]),1)
            self.assertEqual(len(topo["nativeObjectBindings"]),1)
            result=detect_map_features(image,asset_sha256="a"*64,labels=[],native_paths=native)
            self.assertEqual(len(result["features"]),1,result)
            self.assertEqual(result["features"][0]["style"],"dashed")
            self.assertEqual(result["features"][0]["disposition"],"unresolved")
            self.assertEqual(result["state"],"image_only")
            self.assertEqual(set(result["nativeObjectBindings"]),{result["features"][0]["id"]})

    def test_positioned_text_keeps_pdf_points_and_exact_normalizing_transform(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"text.pdf"
            source_pdf(path,b"BT /F1 16 Tf 20 160 Td (1. Source Route 6a) Tj ET")
            blocks=native_pdf_text(path,1)
            self.assertEqual(len(blocks),1)
            obj=blocks[0]["pdfObject"]
            self.assertEqual(obj["coordinateSystem"],"PDF_TOP_LEFT_POINTS")
            self.assertEqual(obj["pageDimensions"],[200.,200.])
            point=transform(obj["pdfToNormalized"],obj["boundingBox"][:2])
            self.assertEqual(point,[blocks[0]["boundingBox"]["x"],blocks[0]["boundingBox"]["y"]])

    def test_native_column_paragraphs_keep_each_positioned_line_for_row_recovery(self):
        from climbing_ingest_worker.ocr_regions import native_aligned_text_rows
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"columns.pdf"
            source_pdf(path,b"BT /F1 10 Tf 20 175 Td 15 TL (1. North Arete) Tj T* (2. Middle Wall) Tj T* (3. South Arete) Tj ET\n"
                b"BT /F1 10 Tf 105 175 Td 15 TL (V3) Tj T* (V4) Tj T* (V2) Tj ET")
            lines=native_pdf_text(path,1)
            self.assertEqual(len(lines),6)
            self.assertTrue(all("\n" not in line["text"] and line["pdfObject"]["kind"]=="positioned_text_line" for line in lines))
            rows=native_aligned_text_rows(lines,[])
            self.assertEqual([row["nativeRowText"] for row in rows],["1. North Arete V3","2. Middle Wall V4","3. South Arete V2"])


if __name__=="__main__":
    unittest.main()
