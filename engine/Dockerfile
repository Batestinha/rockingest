FROM node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef AS clients
COPY ops/native-clients/pins.json /tmp/native-client-pins.json
COPY ops/native-clients/install.mjs /tmp/native-client-install.mjs
RUN NODE_OPTIONS=--max-old-space-size=1024 node /tmp/native-client-install.mjs engine /usr/local /tmp/native-client-pins.json
FROM clients AS climb-assembly
WORKDIR /assembly-input/packages/climb-assembly
COPY vendor/rockexplorer /assembly-input/vendor/rockexplorer
COPY packages/climb-assembly/package*.json ./
RUN npm ci --no-audit --no-fund
COPY packages/climb-assembly/src ./src
RUN npm run build
FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends chromium bubblewrap libseccomp2 ca-certificates 7zip-standalone tesseract-ocr tesseract-ocr-eng tesseract-ocr-por libpango-1.0-0 libpangoft2-1.0-0 fonts-dejavu-core poppler-utils && rm -rf /var/lib/apt/lists/*
COPY --from=clients /usr/local/bin/node /usr/local/bin/node
COPY --from=clients /usr/local/lib/node_modules/@openai /usr/local/lib/node_modules/@openai
COPY --from=clients /usr/local/lib/node_modules/@anthropic-ai /usr/local/lib/node_modules/@anthropic-ai
COPY --from=clients /usr/local/lib/node_modules/@google /usr/local/lib/node_modules/@google
COPY --from=clients /usr/local/lib/node_modules/@xai-official /usr/local/lib/node_modules/@xai-official
COPY --from=clients /usr/local/share/rockingest/native-client-build.json /usr/local/share/rockingest/native-client-build.json
COPY ops/native-clients/pins.json /app/native-client-pins.json
COPY ops/native-clients/install.mjs /app/native-client-install.mjs
# Link each package's declared executable, then reopen exact installed receipt.
RUN ln -s /usr/local/lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex && ln -s /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /usr/local/bin/claude && ln -s /usr/local/lib/node_modules/@google/gemini-cli/bundle/gemini.js /usr/local/bin/gemini \
  && ln -s /usr/local/lib/node_modules/@xai-official/grok/bin/grok /usr/local/bin/grok
COPY engine/requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY engine /app/engine
COPY --from=climb-assembly /assembly-input/packages/climb-assembly/dist/assembler.mjs /app/engine/rockingest_engine/assembly/assembler.mjs
COPY workers/ingestion/src/climbing_ingest_worker /app/adapters/climbing_ingest_worker
COPY workers/web_capture/src/climbing_web_capture /app/adapters/climbing_web_capture
COPY packages/core/src/providerRegistry.json /app/providerRegistry.json
ENV PYTHONPATH=/app/engine:/app/adapters PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ARG RELEASE_COMMIT
ENV ROCKINGEST_ENGINE_REVISION=$RELEASE_COMMIT
RUN groupadd --gid 62005 rockingest && useradd --uid 62005 --gid 62005 --no-create-home rockingest && groupadd --gid 62010 extractor && useradd --uid 62010 --gid 62010 --no-create-home extractor
USER 62005:62005
RUN --network=none node /app/native-client-install.mjs verify engine /usr/local /app/native-client-pins.json
CMD ["python", "-m", "rockingest_engine.main"]
