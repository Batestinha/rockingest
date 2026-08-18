# node:22-trixie-slim
FROM node@sha256:db8a96a63e5264607ada2d206758876ebbed6a12be2ada7517793cbfb0c2a29c

WORKDIR /app

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    gh \
    libseccomp2 \
    python3 \
    python3-pip \
    python3-venv \
  && rm -rf /var/lib/apt/lists/*

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY workers/ingestion/pyproject.toml workers/ingestion/pyproject.toml
COPY workers/ingestion/requirements-torch-cpu.txt workers/ingestion/requirements-torch-cpu.txt

RUN npm install
RUN npm install -g @openai/codex@0.144.5

COPY packages/core packages/core
COPY apps/api apps/api
COPY workers/ingestion workers/ingestion
COPY db db
COPY ops/auto-patch ops/auto-patch

RUN rm -f packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo \
  && npm --workspace @climbing-guide/core run build \
  && npm --workspace @climbing-guide/api run build

RUN python3 -m venv .venv \
  && .venv/bin/pip install --no-cache-dir -r workers/ingestion/requirements-torch-cpu.txt \
  && .venv/bin/pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu ./workers/ingestion \
  && .venv/bin/python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'"

RUN groupadd --gid 10002 codex-child \
  && useradd --uid 10002 --gid 10002 --home-dir /home/codex --create-home \
    --shell /usr/sbin/nologin codex-child \
  && install -d -o 0 -g 0 -m 0700 /root/.codex \
  && install -d -o 10002 -g 10002 -m 0700 /home/codex/.codex

CMD ["npm", "run", "auto-patch:worker"]
