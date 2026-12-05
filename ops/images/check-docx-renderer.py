#!/usr/bin/env python3
"""Small actual offline DOCX conversion qualification for both worker images."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from climbing_ingest_worker.capture_cleanup import convert_docx
from climbing_ingest_worker.evidence import file_sha256

TYPE='<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
REL='<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
DOCUMENT='''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:r><w:rPr><w:rFonts w:ascii="DejaVu Sans" w:hAnsi="DejaVu Sans"/></w:rPr><w:t>São João — fonte de teste</w:t></w:r></w:p>
<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="dxa"/></w:tblPr><w:tblGrid><w:gridCol w:w="1000"/><w:gridCol w:w="2500"/><w:gridCol w:w="1500"/></w:tblGrid>
<w:tr><w:tc><w:p><w:r><w:t>12</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Via Âmbar</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>6a+ ?</w:t></w:r></w:p></w:tc></w:tr>
</w:tbl><w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>
</w:body></w:document>'''

def render(pdf, directory):
    info = subprocess.check_output(['pdfinfo', str(pdf)], text=True, timeout=20)
    assert any(line.split() == ['Pages:', '1'] for line in info.splitlines())
    text = subprocess.check_output(['pdftotext', '-layout', str(pdf), '-'], text=True, timeout=20)
    collapsed = ' '.join(text.split())
    assert 'São João — fonte de teste' in collapsed
    assert '12 Via Âmbar 6a+ ?' in collapsed
    raster = directory / 'page'
    subprocess.run(['pdftoppm', '-f', '1', '-l', '1', '-r', '72', '-singlefile', '-png',
                    str(pdf), str(raster)], check=True, timeout=20)
    file = raster.with_suffix('.png')
    assert 0 < file.stat().st_size < 2 * 1024**2
    return {'textSha256': sha256(text.encode()).hexdigest(), 'rasterSha256': file_sha256(file)}

def main():
    with tempfile.TemporaryDirectory(prefix='rockingest-docx-renderer-') as scratch:
        root = Path(scratch)
        src = root / 'input.docx'
        with ZipFile(src, 'w') as doc:
            doc.writestr('[Content_Types].xml', TYPE)
            doc.writestr('_rels/.rels', REL)
            doc.writestr('word/document.xml', DOCUMENT)
        original = file_sha256(src)
        results = []
        for arm in ('first', 'second'):
            dest = root / arm
            dest.mkdir()
            pdf, proof = convert_docx(src, dest)
            assert proof['version'].startswith('LibreOffice 25.2.3.2 ')
            assert proof['inputSha256'] == original == file_sha256(src)
            assert proof['outputSha256'] == file_sha256(pdf)
            assert proof['macros'] == proof['network'] == 'disabled'
            results.append({'conversionVersion': proof['version'], **render(pdf, dest)})
        assert results[0] == results[1], 'same source produced a different visible rendition'
        print(json.dumps({'contract': 'rockingest.docx-renderer-image-check.v1',
                          'inputSha256': original, 'visibleRenditionRepeatable': True,
                          'originalRetained': True, 'macros': 'disabled',
                          'network': 'disabled', **results[0]}, sort_keys=True))

if __name__ == '__main__':
    main()
