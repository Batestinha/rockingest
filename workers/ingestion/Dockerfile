# python:3.12-slim
FROM python@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

WORKDIR /app/workers/ingestion

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    file \
    libgl1 \
    libglib2.0-0 \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-por \
  && rm -rf /var/lib/apt/lists/*

COPY workers/ingestion/pyproject.toml ./
COPY workers/ingestion/requirements-torch-cpu.txt ./
COPY workers/ingestion/src ./src
RUN pip install --no-cache-dir -r requirements-torch-cpu.txt \
  && pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu . \
  && python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'"

RUN groupadd --gid 10001 climbing-ingest \
  && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin climbing-ingest

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp/climbing-ingest \
    XDG_CACHE_HOME=/tmp/climbing-ingest/cache \
    XDG_CONFIG_HOME=/tmp/climbing-ingest/config
USER 10001:10001
CMD ["climbing-ingest-worker"]
