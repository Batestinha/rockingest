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
COPY .gitignore .gitignore
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY workers/ingestion/pyproject.toml workers/ingestion/pyproject.toml
COPY workers/ingestion/requirements-torch-cpu.txt workers/ingestion/requirements-torch-cpu.txt

RUN npm ci
RUN npm install -g @openai/codex@0.152.1 \
  && test "$(codex --version | awk '{print $2}')" = "0.152.1"

COPY packages/core packages/core
COPY apps/api apps/api
COPY workers/ingestion workers/ingestion
COPY db db
COPY ops/auto-patch ops/auto-patch

RUN rm -f packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo \
  && npm --workspace @topomare/rockingest-core run build \
  && npm --workspace @topomare/rockingest-api run build

RUN python3 -m venv .venv \
  && .venv/bin/pip install --no-cache-dir -r workers/ingestion/requirements-torch-cpu.txt \
  && .venv/bin/pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu ./workers/ingestion \
  && .venv/bin/python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'"

# Auto-patch operates on a release-bound repository snapshot inside the image.
# Production mounts only the mutable .git metadata and generated worktrees as
# named volumes; it never mounts a host checkout or Docker socket.
RUN git init -b main \
  && git config user.name Rockingest-Automation \
  && git config user.email rockingest-automation@invalid \
  && git add .gitignore package.json package-lock.json tsconfig.base.json packages/core apps/api workers/ingestion db ops \
  && GIT_AUTHOR_DATE=2026-08-20T00:00:00Z GIT_COMMITTER_DATE=2026-08-20T00:00:00Z \
     git commit -m 'Rockingest immutable automation source snapshot' \
  && git remote add origin https://github.com/Batestinha/rockingest.git

RUN groupadd --gid 10002 codex-child \
  && useradd --uid 10002 --gid 10002 --home-dir /home/codex --create-home \
    --shell /usr/sbin/nologin codex-child \
  && install -d -o 10002 -g 10002 -m 0700 /home/codex/.codex \
  && ln -s python3 /usr/bin/python

CMD ["npm", "run", "auto-patch:worker"]
