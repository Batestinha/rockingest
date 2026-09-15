# python:3.12-slim
FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79

WORKDIR /app/workers/ingestion

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends \
    file \
    libgl1 \
    libglib2.0-0 \
    poppler-utils=25.03.0-5+deb13u4 \
    tesseract-ocr=5.5.0-1+b1 \
    tesseract-ocr-eng=1:4.1.0-2 \
    tesseract-ocr-por=1:4.1.0-2 \
    gdal-bin=3.10.3+dfsg-1 \
    proj-bin=9.6.0-1 \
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
       -o -name 'wheel' -o -name 'wheel-*.dist-info' \) -print -quit)"

# Execute candidate application imports without network access.
RUN --network=none python -c "import climbing_ingest_worker.main, docling, img2table, PIL, psycopg, pytesseract"

RUN groupadd --gid 62005 rockingest \
  && useradd --uid 62005 --gid 62005 --no-create-home --shell /usr/sbin/nologin rockingest

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp/rockingest
USER 62005:62005
CMD ["rockingest-worker"]
