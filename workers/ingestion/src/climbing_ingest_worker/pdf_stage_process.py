"""Isolated PDF stage executable. No database or provider authority is needed."""
from __future__ import annotations

from dataclasses import asdict
import gc
import json
import math
import os
from pathlib import Path
import sys

from .pdf_stages import PIPELINE_VERSION, publish_stage, read_stage


def encode_docling(value):
    # Docling uses NaN for unavailable confidence. Preserve it explicitly in
    # the private intermediate representation; never emit non-standard JSON.
    if isinstance(value, float) and not math.isfinite(value):
        return {'nonFiniteDoclingFloat': repr(value)}
    if isinstance(value, dict):
        return {key: encode_docling(item) for key, item in value.items()}
    if isinstance(value, list):
        return [encode_docling(item) for item in value]
    return value


def decode_docling(value):
    if isinstance(value, dict):
        if set(value) == {'nonFiniteDoclingFloat'} and value['nonFiniteDoclingFloat'] in {'nan', 'inf', '-inf'}:
            return float(value['nonFiniteDoclingFloat'])
        return {key: decode_docling(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_docling(item) for item in value]
    return value


def restored_layout_pipeline(recorded: dict):
    # This adapter is bound to the qualified Docling version. It runs the same
    # table/assembly stages with saved layout output, without loading a layout
    # model a second time or holding both models concurrently.
    from docling.pipeline import standard_pdf_pipeline as pdf
    from docling.datamodel.base_models import Page

    class RecordedLayout:
        requires_layout_postprocessing = False

        def __call__(self, conv_res, pages):
            saved = Page.model_validate(decode_docling(recorded['layoutPage']))
            conv_res.confidence = type(conv_res.confidence).model_validate(decode_docling(recorded['confidence']))
            for page in pages:
                if page.page_no != saved.page_no or page.size != saved.size:
                    raise ValueError('Retained layout no longer matches its PDF page')
                page.predictions.layout = saved.predictions.layout
                page.parsed_page = saved.parsed_page
                yield page

    class RestoredLayoutPipeline(pdf.StandardPdfPipeline):
        def _init_models(self):
            options = self.pipeline_options
            self.keep_images, self.keep_backend = True, False
            self.preprocessing_model = pdf.PagePreprocessingModel(options=pdf.PagePreprocessingOptions(
                images_scale=options.images_scale, skip_cell_extraction=pdf.resolve_skip_cell_extraction(options)))
            self.ocr_model = self._make_ocr_model(self.artifacts_path)
            self.layout_model = RecordedLayout()
            lo = options.layout_options
            self.layout_postprocessing_model = pdf.LayoutPostprocessingModel(options=pdf.LayoutPostprocessorOptions(
                skip_cell_assignment=lo.skip_cell_assignment, keep_empty_clusters=lo.keep_empty_clusters,
                create_orphan_clusters=lo.create_orphan_clusters, run_postprocessor=False))
            self.table_model = pdf.get_table_structure_factory(allow_external_plugins=False).create_instance(
                options=options.table_structure_options, enabled=True, artifacts_path=self.artifacts_path,
                accelerator_options=options.accelerator_options, enable_remote_services=False)
            self.assemble_model = pdf.PageAssembleModel(options=pdf.PageAssembleOptions())
            self.reading_order_model = pdf.ReadingOrderModel(options=pdf.ReadingOrderOptions())
            self.heading_hierarchy_model = pdf.HeadingHierarchyModel(options=options.heading_hierarchy_options)
    return RestoredLayoutPipeline


def run(request: dict) -> dict:
    from .parsers import DoclingParser, PageArtifact
    parser = DoclingParser()
    stage, source, root = request['stage'], Path(request['path']), Path(request['storageDir'])
    number, document, run_id = request['pageNumber'], request['documentId'], request['runId']
    payload = {'pipelineVersion': PIPELINE_VERSION, 'pageNumber': number}
    if stage == 'layout':
        result = parser._converter(table_structure=False, page_images=False).convert(source, page_range=(number, number))
        if str(result.status.value) != 'success' or len(result.pages) != 1:
            raise RuntimeError('PDF layout did not return one complete source page')
        page = result.pages[0]
        payload.update(layoutPage=encode_docling(page.model_dump(mode='json', exclude={'assembled'})),
                       confidence=encode_docling(result.confidence.model_dump(mode='json')))
    elif stage == 'tables':
        recorded = read_stage(request['prior'], root)
        converter = parser._converter(pipeline_cls=restored_layout_pipeline(recorded))
        pages = parser._layout_pages('application/pdf', source, root, document, run_id,
                                     converter=converter, page_range=(number, number))
        if len(pages) != 1 or pages[0].page_number != number:
            raise RuntimeError('PDF tables did not return one complete source page')
        payload['page'] = asdict(pages[0])
    elif stage == 'ocr':
        previous = read_stage(request['prior'], root)
        page = parser._ocr_page(PageArtifact(**previous['page']), source, document, is_pdf=True)
        payload['page'] = asdict(page)
    else:
        raise ValueError('Unknown PDF processing stage')
    return publish_stage(payload, root, document, run_id)


def isolated_entrypoint(request_path: str) -> None:
    os.setsid()
    gc.enable()
    request = json.loads(Path(request_path).read_text())
    Path(request['outputPath']).write_text(json.dumps(run(request)))


if __name__ == '__main__':
    request = json.loads(Path(sys.argv[1]).read_text())
    Path(request['outputPath']).write_text(json.dumps(run(request)))
