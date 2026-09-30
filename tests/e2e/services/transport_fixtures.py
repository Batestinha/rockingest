"""Create small synthetic image, DOCX and ZIP inputs inside the QA container."""
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
import pypdfium2

root = Path('/fixtures')
source = Path('/source/guide.pdf')
with pypdfium2.PdfDocument(source) as pdf:
    assert len(pdf) == 1
    page = pdf[0]
    try:
        bitmap = page.render(scale=2)
        try:
            bitmap.to_pil().save(root / 'guide-image.png')
        finally:
            bitmap.close()
    finally:
        page.close()
document = Document()
document.add_heading('Synthetic guide', 0)
document.add_paragraph('1 Moonlit Arete 6a')
document.add_paragraph('2 Sunlit Slab 6b')
document.save(root / 'guide.docx')
entry = ZipInfo('zip-guide.pdf', date_time=(2026, 9, 30, 0, 0, 0))
entry.compress_type = ZIP_DEFLATED
with ZipFile(root / 'guide.zip', 'w') as archive:
    archive.writestr(entry, source.read_bytes())
with (root / 'transport-checksums.sha256').open('x') as receipt:
    for name in ['guide-image.png', 'guide.docx', 'guide.zip']:
        receipt.write(f'{hashlib.sha256((root / name).read_bytes()).hexdigest()}  {name}\n')
