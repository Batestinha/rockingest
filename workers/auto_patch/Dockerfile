FROM node:22-trixie-slim

WORKDIR /app

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    gh \
    python3 \
    python3-pip \
    python3-venv \
  && rm -rf /var/lib/apt/lists/*

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY workers/ingestion/pyproject.toml workers/ingestion/pyproject.toml

RUN npm install
RUN npm install -g @openai/codex@0.144.5

COPY packages/core packages/core
COPY apps/api apps/api
COPY apps/web apps/web
COPY workers/ingestion workers/ingestion
COPY db db
COPY ops/auto-patch ops/auto-patch

RUN rm -f packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo \
  && npm --workspace @climbing-guide/core run build \
  && npm --workspace @climbing-guide/api run build

RUN python3 -m venv .venv \
  && .venv/bin/pip install --no-cache-dir ./workers/ingestion

CMD ["npm", "run", "auto-patch:worker"]
