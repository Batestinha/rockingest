# node:22-trixie-slim
FROM node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef

WORKDIR /app

ENV NPM_VERSION=12.0.2 \
    NPM_BRACE_EXPANSION_VERSION=5.0.9 \
    NPM_IP_ADDRESS_VERSION=10.3.1 \
    NPM_PACOTE_VERSION=22.0.0 \
    NPM_PICOMATCH_VERSION=4.0.4 \
    NPM_SIGSTORE_VERSION=5.0.0 \
    NPM_TAR_VERSION=7.5.21 \
    PYTHON_PIP_VERSION=26.2.1 \
    PYTHON_SETUPTOOLS_VERSION=84.0.0 \
    PYTHON_WHEEL_VERSION=0.48.0

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    gh \
    libseccomp2 \
    python3 \
    python3-pip \
    python3-venv \
  && rm -rf /var/lib/apt/lists/*

# Automation intentionally retains npm for isolated candidate verification.
# Refresh npm, then promote fixed transitive packages into its own dependency
# tree so the retained CLI does not carry the base image's vulnerable bundle.
RUN npm install --global "npm@$NPM_VERSION" \
  && npm install --prefix /usr/local/lib/node_modules/npm \
    --omit=dev --ignore-scripts --no-audit --no-fund --save-exact \
    "brace-expansion@$NPM_BRACE_EXPANSION_VERSION" \
    "ip-address@$NPM_IP_ADDRESS_VERSION" \
    "pacote@$NPM_PACOTE_VERSION" \
    "picomatch@$NPM_PICOMATCH_VERSION" \
    "sigstore@$NPM_SIGSTORE_VERSION" \
    "tar@$NPM_TAR_VERSION" \
  && test "$(npm --version)" = "$NPM_VERSION" \
  && node -e 'const root="/usr/local/lib/node_modules/npm/node_modules"; const expected={"brace-expansion":process.env.NPM_BRACE_EXPANSION_VERSION,"ip-address":process.env.NPM_IP_ADDRESS_VERSION,pacote:process.env.NPM_PACOTE_VERSION,picomatch:process.env.NPM_PICOMATCH_VERSION,sigstore:process.env.NPM_SIGSTORE_VERSION,tar:process.env.NPM_TAR_VERSION}; for (const [name,version] of Object.entries(expected)) { const actual=require(`${root}/${name}/package.json`).version; if (actual !== version) throw new Error(`${name}: expected ${version}, got ${actual}`); }' \
  && rm -rf /root/.npm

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

RUN rm -f packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo \
  && npm --workspace @topomare/rockingest-core run build \
  && npm --workspace @topomare/rockingest-api run build

RUN python3 -m venv .venv \
  && .venv/bin/python -m pip install --no-cache-dir --upgrade \
    "pip==$PYTHON_PIP_VERSION" \
    "setuptools==$PYTHON_SETUPTOOLS_VERSION" \
    "wheel==$PYTHON_WHEEL_VERSION" \
  && .venv/bin/python -m pip install --no-cache-dir -r workers/ingestion/requirements-torch-cpu.txt \
  && .venv/bin/python -m pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu ./workers/ingestion \
  && .venv/bin/python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'"

# Auto-patch operates on a release-bound repository snapshot inside the image.
# Production mounts only the mutable .git metadata and generated worktrees as
# named volumes; it never mounts a host checkout or Docker socket.
RUN git init -b main \
  && git config user.name Rockingest-Automation \
  && git config user.email rockingest-automation@invalid \
  && git add .gitignore package.json package-lock.json tsconfig.base.json packages/core apps/api workers/ingestion db \
  && GIT_AUTHOR_DATE=2026-08-20T00:00:00Z GIT_COMMITTER_DATE=2026-08-20T00:00:00Z \
     git commit -m 'Rockingest immutable automation source snapshot' \
  && git remote add origin https://github.com/Batestinha/rockingest.git

RUN groupadd --gid 10002 codex-child \
  && useradd --uid 10002 --gid 10002 --home-dir /home/codex --create-home \
    --shell /usr/sbin/nologin codex-child \
  && install -d -o 10002 -g 10002 -m 0700 /home/codex/.codex \
  && ln -s python3 /usr/bin/python

CMD ["npm", "run", "auto-patch:worker"]
