"""Read-only library imports shared by isolated PDF phases; no model instances."""
import gc

from docling.document_converter import DocumentConverter  # noqa: F401
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline  # noqa: F401
from docling_ibm_models.tableformer.data_management.tf_predictor import TFPredictor  # noqa: F401
from transformers import RTDetrV2ForObjectDetection  # noqa: F401

# The qualified Heron layout and TableFormer implementations lazily import
# PyTorch operators and transformer classes on their first use. Import those
# classes here too, before freezing the shared heap. Loading them in every
# page child repeatedly spends the bounded allocation on library startup.
# This creates no model, loads no weights, and initializes no inference state.

# Keep collection of a child's new objects from dirtying the shared library
# heap. The child enables collection again after starting its private session.
gc.disable()
gc.freeze()
