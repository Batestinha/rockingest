FROM python:3.12-slim

WORKDIR /app/workers/ingestion

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    file \
    poppler-utils \
    tesseract-ocr \
  && rm -rf /var/lib/apt/lists/*

COPY workers/ingestion/pyproject.toml ./
COPY workers/ingestion/src ./src
RUN pip install --no-cache-dir .

WORKDIR /app
CMD ["climbing-ingest-worker"]

