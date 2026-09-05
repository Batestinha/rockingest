# python:3.12-slim
FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79

WORKDIR /app/workers/ingestion

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends \
    file \
    libgl1 \
    libglib2.0-0 \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-por \
  && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir --upgrade \
    pip==26.2.1 \
    setuptools==84.0.0 \
    wheel==0.48.0

COPY workers/ingestion/pyproject.toml ./
COPY workers/ingestion/requirements-torch-cpu.txt ./
COPY workers/ingestion/src ./src
RUN python -m pip install --no-cache-dir -r requirements-torch-cpu.txt \
  && python -m pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu . \
  && python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'" \
  && python -m pip uninstall --yes pip setuptools wheel \
  && rm -rf /usr/local/lib/python3.12/ensurepip \
  && test -z "$(find /usr/local/lib/python3.12/site-packages -maxdepth 1 \
    \( -name 'pip' -o -name 'pip-*.dist-info' \
       -o -name 'setuptools' -o -name 'setuptools-*.dist-info' \
       -o -name 'wheel' -o -name 'wheel-*.dist-info' \) -print -quit)" \
  && python -c "import climbing_ingest_worker.main, docling, img2table, PIL, psycopg, pytesseract"

RUN groupadd --gid 10001 rockingest \
  && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin rockingest

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp/rockingest \
    XDG_CACHE_HOME=/tmp/rockingest/cache \
    XDG_CONFIG_HOME=/tmp/rockingest/config
USER 10001:10001
CMD ["rockingest-worker"]
