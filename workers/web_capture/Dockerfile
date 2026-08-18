FROM python:3.12-slim

WORKDIR /app/workers/web_capture

COPY workers/web_capture/pyproject.toml ./
COPY workers/web_capture/src ./src
COPY ops/web_capture/storage_entrypoint.py /usr/local/bin/web-capture-storage-entrypoint.py

RUN pip install --no-cache-dir .

WORKDIR /app
ENTRYPOINT ["python", "/usr/local/bin/web-capture-storage-entrypoint.py"]
CMD ["climbing-web-capture-worker"]
