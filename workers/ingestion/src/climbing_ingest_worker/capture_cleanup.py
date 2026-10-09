"""Prepare PDFs without changing visible pages. Source promotion is elsewhere."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import ctypes
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import resource
import signal
import shutil
import time
import threading
import subprocess
import sys

from .capture_formats import PreparationError, MAX_BYTES, validate_docx
from .evidence import file_sha256, MAX_IMAGE_PIXELS

RECIPE = 'capture-cleanup-v2'
OCR_VERSION = '17.12.1'
RENDERER_VERSION = '5.13.0'
PDF_LIBRARY_VERSION = '10.13.0.post1'
PDF_SYNTAX_REPAIR_VERSION = 'pikepdf-visible-equivalence-v1'
PDF_TEXT_LAYER_VALIDATION_VERSION = 'admitted-positioned-sequence-v1'
TEXT_LAYER_ASSEMBLY_VERSION = 'accepted-positioned-hocr-exact-unicode-v3'
OFFLINE_FAILURE_DIAGNOSTICS_VERSION = 'bounded-offline-failure-v1'


def offline_failure(scratch: Path, returncode: int) -> PreparationError:
    """Keep the offline tool's bounded error before ephemeral scratch is removed."""
    logs = {}
    for name in ('preparation.log', 'converter.log'):
        path = scratch / name
        if path.is_file():
            with path.open('rb') as stream:
                stream.seek(max(0, path.stat().st_size - 4096))
                logs[name] = stream.read(4096).decode('utf-8', errors='replace')
    diagnostics = {'version': OFFLINE_FAILURE_DIAGNOSTICS_VERSION,
                   'exitCode': returncode, 'logs': logs}
    code = 'preparation_tool_failed'
    error_file = scratch / 'error.json'
    if error_file.is_file() and error_file.stat().st_size <= 32768:
        try:
            recorded = json.loads(error_file.read_text())
            candidate = recorded.get('code', '')
            if isinstance(candidate, str) and len(candidate) <= 80 and candidate.replace('_', '').isalnum():
                code = candidate
            nested = recorded.get('diagnostics')
            if (isinstance(nested, dict) and nested.get('version') == OFFLINE_FAILURE_DIAGNOSTICS_VERSION
                    and type(nested.get('exitCode')) is int and isinstance(nested.get('logs'), dict)
                    and all(name in ('preparation.log', 'converter.log') and isinstance(value, str)
                            and len(value) <= 4096 for name, value in nested['logs'].items())):
                diagnostics = nested
        except (ValueError, AttributeError, UnicodeError):
            pass
    return PreparationError(code, diagnostics=diagnostics)


def ocr_stack_manifest(engine: dict) -> dict:
    """Bind recognition behavior, not just the marketing parser version."""
    from .parser_version import DETERMINISTIC_PARSER_VERSION
    root = Path(__file__).parent
    components = {}
    for name in ('ocr_regions.py', 'rendered_tables.py', 'cleanup_ocr_plugin.py', 'capture_cleanup.py'):
        components[name] = file_sha256(root / name)
    value = {'schemaVersion': 'rockingest-ocr-stack.v1', 'parserVersion': DETERMINISTIC_PARSER_VERSION,
        'engine': engine, 'components': components, 'assembly': TEXT_LAYER_ASSEMBLY_VERSION,
        'visiblePagePolicy': 'preserve-exact-render-v1'}
    value['sha256'] = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False).encode('utf-8')).hexdigest()
    return value


def bounded_offline_child():
    """Restrict only the document subprocess, preserving its parent's DB socket."""
    # The document supervisor receives a termination signal even if its
    # controller is killed abruptly; it then kills its own isolated group.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
        raise PreparationError('offline_sandbox_unavailable')
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_BYTES, MAX_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (600, 600))
    resource.setrlimit(resource.RLIMIT_AS, (4 * 1024**3, 4 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # seccomp applies to descendants, including converters and OCR engines.
    # Returning EPERM for Internet sockets makes remote content unavailable.
    seccomp = ctypes.CDLL('libseccomp.so.2', use_errno=True)
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    class Compare(ctypes.Structure):
        _fields_ = [('arg', ctypes.c_uint), ('op', ctypes.c_int), ('a', ctypes.c_uint64), ('b', ctypes.c_uint64)]
    seccomp.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(Compare)]
    context = seccomp.seccomp_init(0x7fff0000)
    if not context:
        raise PreparationError('offline_sandbox_unavailable')
    try:
        syscall = seccomp.seccomp_syscall_resolve_name(b'socket')
        for family in (2, 10):  # AF_INET, AF_INET6
            if seccomp.seccomp_rule_add_array(context, 0x50000 | 1, syscall, 1, ctypes.byref(Compare(0, 4, family, 0))) != 0:
                raise PreparationError('offline_sandbox_unavailable')
        if seccomp.seccomp_load(context) != 0:
            raise PreparationError('offline_sandbox_unavailable')
    finally:
        seccomp.seccomp_release(context)


def run_offline(command: list[str], *, scratch: Path, extra_env: dict | None = None,
                timeout: int = 660, progress=None):
    env = {key: os.environ[key] for key in ('PATH', 'PYTHONPATH', 'TESSDATA_PREFIX', 'HF_HUB_OFFLINE',
           'TRANSFORMERS_OFFLINE') if key in os.environ}
    env.update({'HOME': str(scratch), 'TMPDIR': str(scratch), 'LANG': 'C.UTF-8', 'OMP_THREAD_LIMIT': '1',
                'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1',
                'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1', 'ROCKINGEST_CAPTURE_SANDBOX': '1',
                **(extra_env or {})})
    nested = os.environ.get('ROCKINGEST_CAPTURE_SANDBOX') == '1'
    log_path = scratch / ('converter.log' if nested else 'preparation.log')
    started = time.monotonic()
    previous_term = None
    def interrupted(_signal, _frame):
        raise KeyboardInterrupt('Capture preparation interrupted')
    if not nested and threading.current_thread() is threading.main_thread():
        previous_term = signal.signal(signal.SIGTERM, interrupted)
    try:
        with log_path.open('wb') as log:
            child = subprocess.Popen(command, cwd=scratch, env=env, stdout=log, stderr=log,
                preexec_fn=bounded_offline_child, start_new_session=not nested, close_fds=True)
            try:
                while child.poll() is None:
                    if time.monotonic() - started > timeout:
                        raise PreparationError('preparation_timeout')
                    if log.tell() > 5 * 1024 * 1024:
                        raise PreparationError('preparation_log_limit')
                    if progress:
                        progress()
                    time.sleep(0.2)
                if progress:
                    progress()
                if child.returncode:
                    raise offline_failure(scratch, child.returncode)
            finally:
                # Kill the entire preparation group, including converter/OCR children,
                # on timeouts, lost leases, cancellation and normal parent exit.
                if not nested:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif child.poll() is None:
                    child.kill()
                child.wait()
    finally:
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)


def convert_docx(source: Path, scratch: Path) -> tuple[Path, dict]:
    validate_docx(source, scratch / 'docx-package')
    profile = scratch / 'lo-profile'
    (profile / 'user').mkdir(parents=True)
    (profile / 'user' / 'registrymodifications.xcu').write_text('''<?xml version="1.0"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2</value></prop></item>
</oor:items>''')
    # A copy with the declared extension avoids converter type guessing.
    received = scratch / 'document.docx'
    shutil.copyfile(source, received)
    run_offline(['libreoffice', '--version'], scratch=scratch)
    version = (scratch / ('converter.log' if os.environ.get('ROCKINGEST_CAPTURE_SANDBOX') else 'preparation.log')).read_text().strip()
    if not version.startswith('LibreOffice 25.2.3.2 '):
        raise PreparationError('conversion_tool_version_mismatch')
    run_offline(['libreoffice', '-env:UserInstallation=' + profile.as_uri(), '--headless',
        '--nologo', '--nodefault', '--nofirststartwizard', '--convert-to', 'pdf:writer_pdf_Export',
        '--outdir', str(scratch), str(received)], scratch=scratch)
    output = scratch / 'document.pdf'
    if not output.is_file() or not 0 < output.stat().st_size <= MAX_BYTES:
        raise PreparationError('docx_conversion_missing')
    return output, {'tool': 'libreoffice', 'version': version, 'inputSha256': file_sha256(source),
                    'outputSha256': file_sha256(output), 'macros': 'disabled', 'network': 'disabled'}


def _object_text(obj, textpage) -> str:
    import pypdfium2.raw as raw
    length = raw.FPDFTextObj_GetText(obj, textpage, None, 0)
    if length <= 0 or length > 2_000_000:
        return ''
    buffer = (ctypes.c_ushort * ((length+1)//2))()
    raw.FPDFTextObj_GetText(obj, textpage, buffer, length)
    # PDF text renderers commonly append positioning whitespace to each word
    # object. It is layout syntax rather than source text and would otherwise
    # become doubled when object strings are joined for extraction.
    text = bytes(buffer).decode('utf-16-le').rstrip('\x00').rstrip()
    if '\x02' in text:
        # PDFium substitutes U+0002 for a detected line-ending hyphen even in
        # FPDFTextObj_GetText. Restore only markers explicitly identified by
        # its character API and bound to this exact text object; an arbitrary
        # control character must still fail text-layer validation.
        address = ctypes.cast(obj.raw, ctypes.c_void_p).value
        hyphens = 0
        for index in range(raw.FPDFText_CountChars(textpage)):
            if raw.FPDFText_GetUnicode(textpage, index) != 2 or raw.FPDFText_IsHyphen(textpage, index) != 1:
                continue
            owner = raw.FPDFText_GetTextObject(textpage, index)
            if ctypes.cast(owner, ctypes.c_void_p).value == address:
                hyphens += 1
        if hyphens == text.count('\x02'):
            text = text.replace('\x02', '-')
    return text


def inspect_page(page) -> dict:
    import pypdfium2.raw as raw
    width, height = page.get_size()
    if width <= 0 or height <= 0 or width * height * 4 > MAX_IMAGE_PIXELS:
        raise PreparationError('pdf_page_pixel_limit')
    bitmap = page.render(scale=2, draw_annots=True)
    image = bitmap.to_pil()
    render_hash = hashlib.sha256(image.tobytes()).hexdigest()
    image.close()
    bitmap.close()
    from .pdf_objects import IDENTITY, compose, page_transform, transform
    matrix = page_transform(page.get_bbox(), page.get_rotation())
    visible, hidden = [], []
    with closing(page.get_textpage()) as textpage:
        for obj in page.get_objects(max_depth=32):
            if obj.type != raw.FPDF_PAGEOBJ_TEXT:
                continue
            text = _object_text(obj, textpage)
            box = list(obj.get_bounds())
            # PDFium reports bounds relative to the containing Form XObject.
            # Include every parent transform before applying page rotation;
            # otherwise a correctly grafted rotated layer appears misplaced.
            parent_matrix = IDENTITY
            container = obj.container
            while container is not None:
                parent = container.get_matrix()
                parent_matrix = compose([parent.a, parent.c, parent.e, parent.b, parent.d, parent.f], parent_matrix)
                container = container.container
            page_corners = [transform(parent_matrix, [x,y]) for x in (box[0],box[2]) for y in (box[1],box[3])]
            box = [min(p[0] for p in page_corners), min(p[1] for p in page_corners),
                   max(p[0] for p in page_corners), max(p[1] for p in page_corners)]
            corners = [transform(matrix, point) for point in page_corners]
            xs, ys = [p[0] for p in corners], [p[1] for p in corners]
            item = {'text': text, 'box': box, 'boundingBox': {'x': min(xs), 'y': min(ys),
                    'width': max(xs)-min(xs), 'height': max(ys)-min(ys)}}
            (hidden if raw.FPDFTextObj_GetTextRenderMode(obj) == 3 else visible).append(item)
    return {'width': width, 'height': height, 'rotation': page.get_rotation(),
        'renderSha256': render_hash, 'visibleText': visible, 'hiddenText': hidden}


def pdf_snapshot(source: Path, *, allow_syntax_warnings: bool = False) -> dict:
    import pikepdf
    import pypdfium2 as pdfium
    with pikepdf.open(source) as pdf:
        warnings = pdf.check_pdf_syntax()
        if pdf.is_encrypted or (warnings and not allow_syntax_warnings):
            raise PreparationError('pdf_invalid')
        page_refs = {page.obj.objgen: index for index, page in enumerate(pdf.pages)}
        def canonical(value, depth=0):
            if depth > 20:
                raise PreparationError('pdf_annotation_depth')
            if isinstance(value, pikepdf.Object) and value.is_indirect and value.objgen in page_refs:
                return {'pageIndex': page_refs[value.objgen]}
            if isinstance(value, pikepdf.Dictionary):
                return {str(k): canonical(v, depth+1) for k, v in value.items() if str(k) not in {'/P','/Parent','/AP'}}
            if isinstance(value, pikepdf.Array):
                return [canonical(v, depth+1) for v in value]
            return str(value)
        structure = [{'mediaBox': str(page.MediaBox), 'cropBox': str(page.obj.get('/CropBox', page.MediaBox)),
                      'annotations': canonical(page.obj.get('/Annots', pikepdf.Array()))} for page in pdf.pages]
    with pdfium.PdfDocument(source) as document:
        if not 1 <= len(document) <= 10000:
            raise PreparationError('pdf_page_count_limit')
        pages = []
        for index in range(len(document)):
            with closing(document[index]) as page:
                pages.append({**inspect_page(page), **structure[index]})
    return {'pages': pages, 'syntaxWarnings': warnings}


def _compact_ocr_text(value: str) -> str:
    """Normalize text while tolerating only PDF extraction whitespace."""
    from .ocr_regions import normalize_ocr_text
    return ''.join(normalize_ocr_text(value).split())


def _expected_rebuilt_text(region_set: dict) -> str:
    """Recreate the exact ordered text supplied to the PDF renderer."""
    from .cleanup_ocr_plugin import positioned_words
    if not region_set['regions']:
        return ''
    words, _ = positioned_words(region_set['regions'], int(region_set['width']), int(region_set['height']))
    return _compact_ocr_text(' '.join(word['text'] for word in words))


def validate_pdf(before: dict, after: dict, allowed: dict, *, rebuilt_text_layer: bool = False) -> dict:
    from .ocr_regions import normalize_ocr_text
    if len(before['pages']) != len(after['pages']):
        raise PreparationError('pdf_page_count_changed')
    checks = []
    for number, (old, new) in enumerate(zip(before['pages'], after['pages']), 1):
        for key in ('width', 'height', 'rotation', 'mediaBox', 'cropBox', 'annotations', 'renderSha256', 'visibleText'):
            if old[key] != new[key]:
                raise PreparationError('pdf_visual_mismatch' if key == 'renderSha256' else 'pdf_structure_changed')
        if allowed:
            supported = Counter(normalize_ocr_text(' '.join(r['admittedText'] for r in allowed[str(number)]['regions'] if r.get('admittedText'))).split())
            actual = Counter(normalize_ocr_text(' '.join(r['text'] for r in new['hiddenText'])).split())
            visible = Counter(normalize_ocr_text(' '.join(r['text'] for r in old['visibleText'])).split())
            if rebuilt_text_layer:
                expected_text = _expected_rebuilt_text(allowed[str(number)])
                actual_text = _compact_ocr_text(' '.join(r['text'] for r in new['hiddenText']))
                if actual_text != expected_text:
                    if Counter(actual_text) - Counter(expected_text) or Counter(actual_text) == Counter(expected_text):
                        raise PreparationError('pdf_unsupported_text_layer')
                    raise PreparationError('pdf_adopted_text_missing')
            else:
                if actual - supported:
                    raise PreparationError('pdf_unsupported_text_layer')
                previously_supported = Counter(normalize_ocr_text(' '.join(r['text'] for r in old['hiddenText'])).split()) & supported
                if (previously_supported - visible) - actual:
                    raise PreparationError('pdf_legitimate_text_missing')
                adopted = Counter(normalize_ocr_text(' '.join(r['admittedText'] for r in allowed[str(number)]['regions']
                    if r.get('admittedText') and r.get('admissionBasis') != 'native_text_agreement')).split())
                if adopted - visible - actual:
                    raise PreparationError('pdf_adopted_text_missing')
            for span in new['hiddenText']:
                box = span['boundingBox']
                x,y = box['x']+box['width']/2,box['y']+box['height']/2
                if span['text'].strip() and not any(r.get('admittedText') and
                    r['boundingBox']['x']-.01<=x<=r['boundingBox']['x']+r['boundingBox']['width']+.01 and
                    r['boundingBox']['y']-.01<=y<=r['boundingBox']['y']+r['boundingBox']['height']+.01
                    for r in allowed[str(number)]['regions']):
                    raise PreparationError('pdf_text_outside_supported_region')
            duplicates = Counter((r['text'], tuple(round(v, 2) for v in r['box'])) for r in new['hiddenText'] if r['text'].strip())
            if any(count > 1 for count in duplicates.values()):
                raise PreparationError('pdf_duplicate_text_layer')
        checks.append({'page': number, 'renderSha256': new['renderSha256'], 'structure': 'equal', 'textLayer': 'validated'})
    return {'passed': True, 'textLayerValidationVersion': PDF_TEXT_LAYER_VALIDATION_VERSION,
            'pages': checks}


def clean_pdf(source: Path, scratch: Path, checkpoint=lambda _phase, _data: None) -> tuple[Path, dict]:
    versions = {name: importlib.metadata.version(name) for name in ('ocrmypdf', 'pypdfium2', 'pikepdf')}
    if versions['ocrmypdf'] != OCR_VERSION or versions['pypdfium2'] != RENDERER_VERSION or versions['pikepdf'] != PDF_LIBRARY_VERSION:
        raise PreparationError('cleanup_tool_version_mismatch')
    checkpoint('inspection', {})
    before = pdf_snapshot(source, allow_syntax_warnings=True)
    inspected = before
    syntax_repair = None
    if before.get('syntaxWarnings'):
        import pikepdf
        checkpoint('repairing_pdf_syntax', {'warningCount': len(before['syntaxWarnings'])})
        normalized = scratch / 'syntax-normalized.pdf'
        with pikepdf.open(source) as pdf:
            pdf.save(normalized)
        inspected = pdf_snapshot(normalized)
        equivalence = validate_pdf(before, inspected, {})
        if any(old['hiddenText'] != new['hiddenText'] for old,new in zip(before['pages'],inspected['pages'])):
            raise PreparationError('pdf_syntax_repair_text_changed')
        syntax_repair = {'version': PDF_SYNTAX_REPAIR_VERSION,
            'inputSha256': file_sha256(source), 'outputSha256': file_sha256(normalized),
            'warnings': before['syntaxWarnings'], 'validation': equivalence}
        source = normalized
    supported = {}
    stack = None
    output = source
    preparation_pages = [number for number, page in enumerate(before['pages'], 1)
                         if page['hiddenText'] or not page['visibleText']]
    if preparation_pages:
        from PIL import Image
        from .parsers import DoclingParser
        from .ocr_regions import extract_region_set, engine_manifest, admit_region
        parser = DoclingParser()
        converter = None
        completed_ocr_pages = 0
        for number in range(1, len(before['pages'])+1):
            if number not in preparation_pages:
                supported[str(number)] = {'schemaVersion': 'ocr_region_set_v2', 'engine': {},
                    'width': 0, 'height': 0, 'regions': []}
                continue
            cached = scratch / f'regions-{number}.json'
            reused = cached.exists()
            if reused:
                region_set = json.loads(cached.read_text())
                cached_engine = region_set.get('engine')
                if stack is None and isinstance(cached_engine, dict) and cached_engine:
                    stack = cached_engine if cached_engine.get('schemaVersion') == 'rockingest-ocr-stack.v1' else ocr_stack_manifest(cached_engine)
            else:
                if stack is None:
                    stack = ocr_stack_manifest(engine_manifest())
                if converter is None:
                    converter = parser._converter()
                pages = parser._layout_pages('application/pdf', source, scratch, 'capture',
                    converter=converter, page_range=(number, number))
                if len(pages) != 1:
                    raise PreparationError('cleanup_layout_missing')
                page = pages[0]
                with Image.open(page.image_storage_path) as image:
                    # Hidden native text never corroborates itself.
                    region_set = extract_region_set(image, page.artifact, manifest=stack, native_blocks=[])
                for index, region in enumerate(region_set['regions']):
                    if region.get('admissionBasis') == 'valid_table_structure':
                        # Table text may originate in the defective layer.
                        # Cleanup admits agreement from rendered pixels.
                        region = admit_region({**region,'rows':[],'layoutText':'','nativeText':''})
                    region_set['regions'][index] = admit_cleanup_lines(region)
                cached.write_text(json.dumps(region_set))
            supported[str(number)] = region_set
            completed_ocr_pages += 1
            checkpoint('cleaning_existing_ocr', {'completedPages': number, 'totalPages': len(before['pages']),
                                                'completedOcrPages': completed_ocr_pages,
                                                'totalOcrPages': len(preparation_pages),
                                                'regionSet': region_set, 'reused': reused})
        # Bare cached sets exist only in deterministic tests. Production
        # checkpoints from v2 always carry the complete stack identity.
        if stack is None:
            stack = ocr_stack_manifest({'cachedFixture': True})
        # If the existing invisible layer already passes admission and has no
        # duplicates, preserve the exact original bytes.
        try:
            validate_pdf(before, before, supported)
        except PreparationError:
            manifest = scratch / 'regions.json'
            manifest.write_text(json.dumps(supported))
            output = scratch / 'cleaned.pdf'
            run_offline([sys.executable, '-m', 'ocrmypdf', '--redo-ocr', '--output-type', 'pdf', '--optimize', '0',
                '--jobs', '1', '--oversample', '300', '--pdf-renderer', 'fpdf2', '--rasterizer', 'pypdfium', '--tesseract-timeout', '90',
                '--plugin', 'climbing_ingest_worker.cleanup_ocr_plugin', '--language', 'por+eng', str(source), str(output)],
                scratch=scratch, extra_env={'ROCKINGEST_CLEANUP_REGIONS': str(manifest)})
    checkpoint('validation', {})
    after = inspected if output == source else pdf_snapshot(output)
    validation = validate_pdf(before, after, supported, rebuilt_text_layer=output != source)
    if syntax_repair:
        validation['syntaxRepair'] = syntax_repair
    from .ocr_regions import normalize_ocr_text
    issues = []
    for number, region_set in supported.items():
        excluded_file = scratch / f'ocr-exclusions-{number}.json'
        if excluded_file.exists():
            issues.extend({'page':int(number),**item} for item in json.loads(excluded_file.read_text()))
        allowed_text = Counter(normalize_ocr_text(' '.join(r['admittedText'] for r in region_set['regions'] if r.get('admittedText'))).split())
        for span in before['pages'][int(number)-1]['hiddenText']:
            if Counter(normalize_ocr_text(span['text']).split()) - allowed_text:
                issues.append({'page':int(number),'boundingBox':span['boundingBox'],
                               'code':'unsupported_embedded_ocr_excluded','sourceText':span['text']})
        for region in region_set['regions']:
            if not region.get('admittedText') and any(h.get('text') for h in region.get('hypotheses', [])):
                issues.append({'page':int(number),'regionId':region['regionId'],'boundingBox':region['boundingBox'],
                               'code':region['rejectionReason']})
    final_text = [{'page': number, 'hiddenText': page['hiddenText'], 'visibleText': page['visibleText']}
                  for number, page in enumerate(after['pages'], 1)]
    final_extraction = {'freshOcr': False, 'pages': final_text}
    final_extraction['sha256'] = hashlib.sha256(json.dumps(final_extraction, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False).encode('utf-8')).hexdigest()
    from .cleanup_ocr_plugin import TEXT_LAYER_ASSEMBLY_VERSION
    return output, {'validation': validation, 'toolVersions': versions, 'ocrStack': stack,
        'textLayerAssembly': TEXT_LAYER_ASSEMBLY_VERSION if output != source else 'original-preserved',
        'finalExtraction': final_extraction,
        'pageMapping': [{'input': i, 'output': i} for i in range(1, len(before['pages'])+1)], 'issues': issues}


def admit_cleanup_lines(region):
    """Keep independently corroborated lines when a neighbouring line differs.

    This narrows the existing region admission rule to observed lines. It never
    combines words into a guessed sentence or uses the defective input layer.
    OCRmyPDF still places the admitted words at their observed pixel locations.
    """
    from .ocr_regions import TEXT_ROLES, TYPED_TEXT_ROLES, normalize_ocr_text
    if region.get('admittedText') or region.get('role') not in TEXT_ROLES | TYPED_TEXT_ROLES:
        return region
    hypotheses=[h for h in region.get('hypotheses',[]) if not h.get('rejectionReason')]
    counts={}
    for hypothesis in hypotheses:
        for line in str(hypothesis.get('text') or '').splitlines():
            key=normalize_ocr_text(line)
            if key:
                counts.setdefault(key,set()).add(hypothesis.get('recipe'))
    # Select one recorded layout/order. Do not assemble a novel text from
    # mutually incompatible hypotheses, and require distinct recipes per line.
    choices=[(h,[line for line in str(h.get('text') or '').splitlines()
        if len(counts.get(normalize_ocr_text(line),set())-{None})>=2]) for h in hypotheses]
    if not choices:
        return region
    hypothesis,lines=max(choices,key=lambda item:sum(len(line) for line in item[1]))
    if not lines:
        return region
    return {**region,'admittedText':'\n'.join(lines),'admissionBasis':'ocr_line_variant_agreement',
            'ordinaryProse':region['role'] in TEXT_ROLES,'rejectionReason':None,
            'lineAdmission':{'version':'observed-lines-v1','hypothesisId':hypothesis.get('hypothesisId'),
                'lines':[{'text':line,'recipes':sorted(counts[normalize_ocr_text(line)])} for line in lines]}}
