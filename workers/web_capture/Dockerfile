# python:3.12-slim
FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79

WORKDIR /app/workers/web_capture

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 fonts-dejavu-core=2.37-8 poppler-utils=25.03.0-5+deb13u4 \
  && rm -rf /var/lib/apt/lists/* \
  && python -m pip install --no-cache-dir --upgrade \
    pip==26.2.1 \
    setuptools==84.0.0 \
    wheel==0.48.0

COPY workers/web_capture/pyproject.toml ./
COPY workers/web_capture/src ./src
# Share the exact pure coordinate parser without installing OCR/model engines.
# Native image dependencies in these modules are imported only by image calls.
COPY workers/ingestion/src/climbing_ingest_worker/__init__.py workers/ingestion/src/climbing_ingest_worker/evidence.py workers/ingestion/src/climbing_ingest_worker/topo_extraction.py workers/ingestion/src/climbing_ingest_worker/map_extraction.py workers/ingestion/src/climbing_ingest_worker/resource_receipt.py workers/ingestion/src/climbing_ingest_worker/worker_result.py workers/ingestion/src/climbing_ingest_worker/workflow.py /app/source-coordinate-parser/climbing_ingest_worker/
ENV PYTHONPATH=/app/source-coordinate-parser
COPY ops/web_capture/storage_entrypoint.py /usr/local/bin/web-capture-storage-entrypoint.py

RUN python -m pip install --no-cache-dir . \
  && python -m pip uninstall --yes pip setuptools wheel \
  && rm -rf /usr/local/lib/python3.12/ensurepip \
  && test -z "$(find /usr/local/lib/python3.12/site-packages -maxdepth 1 \
    \( -name 'pip' -o -name 'pip-*.dist-info' \
       -o -name 'setuptools' -o -name 'setuptools-*.dist-info' \
       -o -name 'wheel' -o -name 'wheel-*.dist-info' \) -print -quit)" \
  && python -B -c "import climbing_web_capture.main, bs4, httpx, psycopg; from climbing_ingest_worker.worker_result import emit_result"

WORKDIR /app
ENTRYPOINT ["python", "/usr/local/bin/web-capture-storage-entrypoint.py"]
CMD ["rockingest-web-capture-worker"]
