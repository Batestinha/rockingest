FROM node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef AS clients
RUN npm install -g @openai/codex@0.159.3 @anthropic-ai/claude-code@2.1.323 @google/gemini-cli@0.62.0 @xai-official/grok@1.0.49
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
# Link each package's declared bin; fail the build if any client is unusable.
RUN ln -s /usr/local/lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex && ln -s /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /usr/local/bin/claude && ln -s /usr/local/lib/node_modules/@google/gemini-cli/bundle/gemini.js /usr/local/bin/gemini \
  && ln -s /usr/local/lib/node_modules/@xai-official/grok/bin/grok-native /usr/local/bin/grok \
  && test "$(codex --version | awk '{print $2}')" = "0.159.3" \
  && test "$(HOME=/tmp claude --version | awk '{print $1}')" = "2.1.323" \
  && test "$(HOME=/tmp gemini --version)" = "0.62.0" \
  && test "$(HOME=/tmp GROK_HOME=/tmp/.grok grok --version | awk '{print $2}')" = "1.0.49" && rm -rf /tmp/.grok
COPY engine/requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY engine /app/engine
COPY scripts/qualification/foreground_*.py scripts/qualification/numbered_*.py scripts/qualification/dashed_line_graph.py scripts/qualification/shared_route_sections.py scripts/qualification/source_route_graph.py scripts/qualification/solid_web_lines.py scripts/qualification/read_sector_website.py scripts/qualification/read_website_photos.py /app/readers/
COPY scripts/qualification/website_clean_photo.py scripts/qualification/website_entry_inventory.py scripts/qualification/website_illustrations.py scripts/qualification/website_linked_map.py scripts/qualification/website_panorama.py scripts/qualification/website_photo_sources.py scripts/qualification/website_pitch_records.py scripts/qualification/website_pitch_topo.py scripts/qualification/website_pitch_views.py scripts/qualification/website_printed_grades.py scripts/qualification/website_rock_faces.py scripts/qualification/website_single_pitch.py scripts/qualification/website_station_symbols.py scripts/qualification/website_unlocated.py scripts/qualification/website_unnamed.py /app/readers/
COPY --from=climb-assembly /assembly-input/packages/climb-assembly/dist/assembler.mjs /app/engine/rockingest_engine/assembly/assembler.mjs
COPY workers/ingestion/src/climbing_ingest_worker /app/adapters/climbing_ingest_worker
COPY workers/web_capture/src/climbing_web_capture /app/adapters/climbing_web_capture
COPY packages/core/src/providerRegistry.json /app/providerRegistry.json
ENV PYTHONPATH=/app/engine:/app/adapters:/app/readers PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ARG RELEASE_COMMIT
ENV ROCKINGEST_ENGINE_REVISION=$RELEASE_COMMIT
RUN groupadd --gid 62005 rockingest && useradd --uid 62005 --gid 62005 --no-create-home rockingest && groupadd --gid 62010 extractor && useradd --uid 62010 --gid 62010 --no-create-home extractor
USER 62005:62005
CMD ["python", "-m", "rockingest_engine.main"]
