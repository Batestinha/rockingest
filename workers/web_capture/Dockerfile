# python:3.12-slim
FROM python@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

WORKDIR /app/workers/web_capture

COPY workers/web_capture/pyproject.toml ./
COPY workers/web_capture/src ./src
COPY ops/web_capture/storage_entrypoint.py /usr/local/bin/web-capture-storage-entrypoint.py

RUN pip install --no-cache-dir .

WORKDIR /app
ENTRYPOINT ["python", "/usr/local/bin/web-capture-storage-entrypoint.py"]
CMD ["rockingest-web-capture-worker"]
