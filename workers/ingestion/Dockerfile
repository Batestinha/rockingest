FROM python:3.12-slim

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

WORKDIR /app
CMD ["climbing-ingest-worker"]
