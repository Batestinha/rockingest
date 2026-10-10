"""Display-only orientation and reading size, isolated from fact authority."""
from __future__ import annotations

import ctypes
from collections import Counter
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
from typing import Any

VERSION = 'review-page-presentation-v1'
MAX_CHARACTERS = 40_000
MAX_REGIONS = 1024


def dominant_rotation(samples: list[dict[str, Any]]) -> int | None:
    votes = Counter(sample['rotation'] for sample in samples)
    if not votes or len(samples) < 20:
        return None
    rotation, count = votes.most_common(1)[0]
    return rotation if count / len(samples) >= .8 else None


def _valid_box(box: Any) -> bool:
    return isinstance(box, dict) and all(isinstance(box.get(k), (int, float)) and math.isfinite(box[k]) for k in ('x','y','width','height')) and box['x'] >= 0 and box['y'] >= 0 and box['width'] > 0 and box['height'] > 0 and box['x']+box['width'] <= 1.001 and box['y']+box['height'] <= 1.001


def native_samples(path: Path, page_number: int, width: int, height: int) -> list[dict[str, Any]]:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    from .pdf_objects import page_transform, transform
    from .pdf_page_input import isolated_pdf_page
    samples = []
    with isolated_pdf_page(path, page_number) as selected, pdfium.PdfDocument(selected) as document:
        with closing(document[0]) as page, closing(page.get_textpage()) as textpage:
            matrix = page_transform(page.get_bbox(), page.get_rotation())
            for index in range(min(MAX_CHARACTERS, textpage.count_chars())):
                char = chr(raw.FPDFText_GetUnicode(textpage, index))
                if not char.isalnum():
                    continue
                # PDFium reports clockwise character angles; PDF object space
                # has its y axis upwards. Convert before applying page rotation.
                angle = -float(raw.FPDFText_GetCharAngle(textpage,index))
                dx = (matrix[0]*math.cos(angle)+matrix[1]*math.sin(angle))*width
                dy = (matrix[3]*math.cos(angle)+matrix[4]*math.sin(angle))*height
                direction = math.degrees(math.atan2(dy,dx)) % 360
                nearest = round(direction/90)*90 % 360
                if abs((direction-nearest+180)%360-180)>7.5:
                    continue
                try:
                    left,bottom,right,top = textpage.get_charbox(index)
                except Exception:
                    continue
                corners = [transform(matrix,[x,y]) for x,y in [(left,bottom),(left,top),(right,bottom),(right,top)]]
                x,y = min(p[0] for p in corners),min(p[1] for p in corners)
                w,h = max(p[0] for p in corners)-x,max(p[1] for p in corners)-y
                box = {'x':x,'y':y,'width':w,'height':h}
                # Use the font em size, not the ink bounds of lowercase glyphs.
                # Otherwise already legible text is enlarged by nearly 2x.
                font_size=float(raw.FPDFText_GetFontSize(textpage,index))
                text_matrix=raw.FS_MATRIX()
                has_matrix=raw.FPDFText_GetMatrix(textpage,index,ctypes.byref(text_matrix))
                perpendicular=math.hypot((matrix[0]*text_matrix.c+matrix[1]*text_matrix.d)*width,
                                         (matrix[3]*text_matrix.c+matrix[4]*text_matrix.d)*height)
                text_height=font_size*perpendicular if font_size>0 and has_matrix else (w*width if nearest in (90,270) else h*height)
                if _valid_box(box) and 2 <= text_height <= 160:
                    samples.append({'box':box,'rotation':(-nearest)%360,'textHeight':text_height})
    return samples


def summarize(samples: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> dict[str, Any]:
    rotation = dominant_rotation(samples)
    heights = [s['textHeight'] for s in samples if rotation is None or s['rotation']==rotation]
    regions = []
    for block in blocks[:MAX_REGIONS]:
        box = block.get('boundingBox')
        if not _valid_box(box):
            continue
        contained = [s for s in samples if box['x']-.001 <= s['box']['x']+s['box']['width']/2 <= box['x']+box['width']+.001 and
                     box['y']-.001 <= s['box']['y']+s['box']['height']/2 <= box['y']+box['height']+.001]
        # Small labels may inherit the confident page direction. Mixed regions
        # need their own agreement before overriding it.
        angle = dominant_rotation(contained) if len(contained)>=20 else rotation
        sized = [s['textHeight'] for s in contained if s['rotation']==angle]
        if angle is not None and sized:
            regions.append({'box':box,'rotation':angle,'textHeight':statistics.median(sized)})
    return {'version':VERSION,'rotation':rotation,'textHeight':statistics.median(heights) if heights else None,'regions':regions}


def compute(request: dict[str, Any]) -> dict[str, Any]:
    from PIL import Image
    from .evidence import MAX_IMAGE_PIXELS
    image_path=Path(request['imagePath'])
    with Image.open(image_path) as image:
        width,height=image.size
        if width*height>MAX_IMAGE_PIXELS or width!=request['width'] or height!=request['height']:
            raise ValueError('presentation_page_dimensions')
    samples = []
    source=Path(request['sourcePath'])
    if request['mediaType']=='application/pdf':
        samples=native_samples(source,request['pageNumber'],width,height)
    presentation=summarize(samples,request.get('blocks',[]))
    if presentation['rotation'] is None:
        # OSD is a bounded display hint. Its text never becomes extracted facts.
        attempt=subprocess.run(['tesseract',str(image_path),'stdout','--psm','0'],capture_output=True,text=True,timeout=20,check=False)
        match=re.search(r'Rotate:\s*(0|90|180|270)\b',attempt.stdout)
        confidence=re.search(r'Orientation confidence:\s*([\d.]+)',attempt.stdout)
        if attempt.returncode==0 and match and confidence and float(confidence[1])>=15:
            presentation['rotation']=int(match[1])
    return presentation


def next_presentation(db: Any) -> str | None:
    from .workflow import peek
    task = peek(db, 'rockingest-evidence', 'background', kind='page.present')
    return task['input']['jobId'] if task else None


def process_presentation(db: Any, job_id: str, *, storage_dir: Path) -> str | None:
    from .workflow import claim as workflow_claim
    with db.connect() as conn:
        binding=conn.execute('SELECT workflow_task_id FROM source_page_presentation_jobs WHERE id=%s',[job_id]).fetchone()
    if not binding or not binding['workflow_task_id']:
        return None
    with workflow_claim(db,'rockingest-evidence','background',task_id=str(binding['workflow_task_id'])) as claim:
        return _process_presentation(db,job_id,storage_dir=storage_dir,claim=claim) if claim else None


def _process_presentation(db: Any, job_id: str, *, storage_dir: Path, claim) -> str | None:
    from psycopg.types.json import Jsonb
    from .evidence import file_sha256,validate_artifact_size
    with db.connect() as conn:
        with conn.transaction():
            claim.require(conn)
            job=conn.execute("""SELECT j.*,p.image_storage_path,p.page_number,p.width,p.height,p.artifact,p.ingestion_run_id,
                d.storage_path,d.media_type,d.sha256 FROM source_page_presentation_jobs j JOIN source_pages p ON p.id=j.source_page_id
                JOIN source_documents d ON d.id=p.source_document_id WHERE j.id=%s AND j.state NOT IN ('succeeded','failed')
                  AND rockingest_automation_allowed() AND rockingest_cycle_allowed(p.ingestion_run_id) FOR UPDATE OF j SKIP LOCKED""",[job_id]).fetchone()
            if not job:
                claim.defer(conn,'presentation_input_unavailable',state='defective',classification='defective',retry_seconds=300)
                return 'deferred'
            conn.execute("UPDATE source_page_presentation_jobs SET state='running',attempt_count=attempt_count+1,lease_expires_at=now()+make_interval(secs=>%s) WHERE id=%s",[claim.lease_seconds,job_id])
    try:
        for name in ('storage_path','image_storage_path'):
            path=Path(job[name])
            if path.is_symlink() or not path.resolve().is_relative_to(storage_dir.resolve()):
                raise ValueError('presentation_storage_boundary')
        if job['source_sha256']!=job['sha256']:
            raise ValueError('presentation_source_changed')
        image_hash=file_sha256(Path(job['image_storage_path']))
        request={'sourcePath':job['storage_path'],'imagePath':job['image_storage_path'],'mediaType':job['media_type'],
                 'pageNumber':job['page_number'],'width':job['width'],'height':job['height'],'blocks':(job['artifact'] or {}).get('nativeTextBlocks',[])[:MAX_REGIONS]}
        environment={key:os.environ[key] for key in ('PATH','LANG','PYTHONPATH','TESSDATA_PREFIX') if key in os.environ}
        environment['OMP_THREAD_LIMIT']='1'
        result=subprocess.run([sys.executable,'-m','climbing_ingest_worker.page_presentation'],input=json.dumps(request),text=True,
            capture_output=True,timeout=55,env=environment,check=True)
        if len(result.stdout)>512*1024:
            raise ValueError('presentation_output_bound')
        presentation=json.loads(result.stdout)
        payload={'jobId':job_id,'sourceSha256':job['source_sha256'],'pageImageSha256':image_hash,'presentation':presentation}
        validate_artifact_size(payload)
        with db.connect() as conn:
            with conn.transaction():
                claim.require(conn)
                live=conn.execute("SELECT id FROM source_page_presentation_jobs WHERE id=%s AND state='running' FOR UPDATE",[job_id]).fetchone()
                if not live:
                    return
                artifact=conn.execute("""INSERT INTO extraction_artifacts(ingestion_run_id,source_page_id,artifact_type,extractor_name,extractor_version,payload)
                    VALUES(%s,%s,%s,'page-presentation',%s,%s) RETURNING id""",[job['ingestion_run_id'],job['source_page_id'],VERSION,VERSION,Jsonb(payload)]).fetchone()
                conn.execute("UPDATE source_page_presentation_jobs SET state='succeeded',artifact_id=%s,completed_at=now(),lease_expires_at=NULL,error_code=NULL WHERE id=%s",[artifact['id'],job_id])
                claim.finish(conn,{'artifactId':str(artifact['id']),'sourcePageId':str(job['source_page_id']),
                    'sourceSha256':job['source_sha256'],'pageImageSha256':image_hash})
        return 'completed'
    except KeyboardInterrupt:
        with db.connect() as conn:
            claim.require(conn)
            conn.execute("UPDATE source_page_presentation_jobs SET state='queued',lease_expires_at=NULL WHERE id=%s",[job_id])
            claim.defer(conn,'worker_interrupted')
        raise
    except Exception:
        with db.connect() as conn:
            claim.require(conn)
            conn.execute("""UPDATE source_page_presentation_jobs SET state='queued',
                error_code='page_presentation_failed',lease_expires_at=NULL WHERE id=%s""",[job_id])
            claim.defer(conn,'page_presentation_failed',state='defective',classification='defective',retry_seconds=300)
        raise


def main() -> None:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU,(45,45))
    resource.setrlimit(resource.RLIMIT_AS,(1536*1024*1024,1536*1024*1024))
    resource.setrlimit(resource.RLIMIT_FSIZE,(256*1024*1024,256*1024*1024))
    request=json.loads(sys.stdin.read(512*1024+1))
    print(json.dumps(compute(request),separators=(',',':')))


if __name__=='__main__':
    main()
