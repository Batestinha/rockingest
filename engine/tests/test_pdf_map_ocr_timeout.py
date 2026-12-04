from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from rockingest_engine import climb_assembly, source_pdf_reader
from rockingest_engine.pdf_map_ocr import GuideMapOcrTimeout


def map_fixture():
    image = Image.new("RGB",(720,450),"white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=21)
    for y, text in ((120,'38°34\'17.1"N'),(146,'9°11\'29.2"W')):
        draw.text((170,y),text,fill="black",font=font)
    content = BytesIO()
    image.save(content,format="PNG")
    return np.array(image),content.getvalue()


def controllable_tesseract(directory):
    executable = which("tesseract")
    sleeping = directory/"sleep-before-ocr"
    wrapper = directory/"tesseract"
    wrapper.write_text(f"#!{sys.executable}\n"
                       "import os, sys, time\n"
                       f"if os.path.exists({str(sleeping)!r}): time.sleep(20)\n"
                       f"os.execv({executable!r}, [{executable!r}, *sys.argv[1:]])\n")
    wrapper.chmod(0o700)
    return sleeping


class GuideMapOcrTests(unittest.TestCase):
    def test_map_timeout_must_come_from_the_expected_process(self):
        import numbered_guide_map as map_reader

        rgb,_ = map_fixture()
        box = (164,120,170,25)
        for error in (subprocess.TimeoutExpired(["pdftotext","-layout"],7),FileNotFoundError("tesseract"),
                      subprocess.CalledProcessError(1,["tesseract","stdin","stdout"])):
            with self.subTest(error=type(error).__name__), patch.object(map_reader.subprocess,"run",side_effect=error):
                with self.assertRaises(type(error)) as caught:
                    map_reader.read_row(rgb,box)
                self.assertIs(caught.exception,error)
        with patch.object(map_reader.subprocess,"run") as process:
            with self.assertRaisesRegex(ValueError,"invalid_guide_map_ocr_region"):
                map_reader.read_row(rgb,(999,0,20,20))
            process.assert_not_called()
        with patch.object(map_reader.subprocess,"run",return_value=subprocess.CompletedProcess([],0,b"not a coordinate",b"")):
            self.assertEqual(map_reader.controls(rgb),[])

    def test_typed_map_timeout_outside_context_is_not_retried(self):
        import foreground_boulder_guide as guide

        error = GuideMapOcrTimeout("read_map_coordinate",(164,120,170,25),7,7)
        error.bind_image(2,"a"*64,(720,450))
        with TemporaryDirectory() as work:
            directory = Path(work)
            path = directory/"edition.pdf"
            path.write_bytes(b"fixture for the original-reading phase")
            args = SimpleNamespace(source_id="source",version_id="edition",sha256=sha256(path.read_bytes()).hexdigest())
            with (patch.dict(os.environ,ENGINE_EVIDENCE_DIR=work), redirect_stdout(StringIO()),
                  patch.object(climb_assembly,"snapshot",return_value={"imports":[]}),
                  patch.object(guide,"register",return_value={}),
                  patch.object(guide,"capture_source",return_value={}),
                  patch.object(guide,"read_source",side_effect=error),
                  patch.object(guide,"publication_outcome",side_effect=RuntimeError("test readback unavailable"))):
                status,outcome=source_pdf_reader.read({"id":"edition"},args,path,directory)
        self.assertEqual(status,"blocked")
        self.assertEqual(outcome["retryOn"],"source_reader_or_publication_change")
        self.assertEqual(outcome["errors"]["phase"],"read original")
        self.assertNotIn("optical",outcome["errors"])
