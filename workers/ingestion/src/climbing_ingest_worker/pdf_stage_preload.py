"""Read-only library imports shared by isolated PDF phases; no model instances."""
import gc

from docling.document_converter import DocumentConverter  # noqa: F401
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline  # noqa: F401

# Keep collection of a child's new objects from dirtying the shared library
# heap. The child enables collection again after starting its private session.
gc.disable()
gc.freeze()
