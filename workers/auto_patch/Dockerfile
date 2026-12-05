# node:22-trixie-slim
FROM node@sha256:a05717adfe7289e2a0fa36a694dc430a510adab6467c7036e51551198935abef

WORKDIR /app

ENV NPM_VERSION=12.0.2 \
    NPM_BRACE_EXPANSION_VERSION=5.0.9 \
    NPM_IP_ADDRESS_VERSION=10.3.1 \
    NPM_TAR_VERSION=7.5.21 \
    PYTHON_PIP_VERSION=26.2.1 \
    PYTHON_SETUPTOOLS_VERSION=84.0.0 \
    PYTHON_WHEEL_VERSION=0.48.0

COPY ops/images/rockingest-docx-renderer.pref /etc/apt/preferences.d/rockingest-docx-renderer

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends \
    bubblewrap=0.12.0-1~deb13u1 \
    ca-certificates \
    fonts-dejavu-core=2.37-8 \
    git \
    jq \
    openssh-client \
    libseccomp2 \
    libreoffice-writer=4:25.2.3-2+deb13u9 \
    python3 \
    python3-venv \
    libgl1=1.7.0-1+b2 \
    libglib2.0-0t64=2.84.4-3~deb13u5 \
    poppler-utils=25.03.0-5+deb13u4 \
    tesseract-ocr=5.5.0-1+b1 \
    tesseract-ocr-eng=1:4.1.0-2 \
    tesseract-ocr-por=1:4.1.0-2 \
    gdal-bin=3.10.3+dfsg-1 \
    proj-bin=9.6.0-1 \
  && test "$(dpkg-query -W -f='${Version}' libreoffice-writer)" = '4:25.2.3-2+deb13u9' \
  && libreoffice --version | grep -E '^LibreOffice 25\.2\.3\.2 ' \
  && printf '%s  %s\n' \
    57f73e11f51999432bf7ab22ce55b6f945d5eca1bf824404cfa9ec2e3718c84e \
    /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf | sha256sum --check - \
  && rm -rf /var/lib/apt/lists/*

# Same qualified, offline layout/table models as the ingestion image.
ADD --checksum=sha256:fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d \
  https://huggingface.co/docling-project/docling-layout-heron/resolve/8f39ad3c0b4c58e9c2d2c84a38465abf757272d8/config.json /opt/docling-models/docling-project--docling-layout-heron/config.json
ADD --checksum=sha256:cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1 \
  https://huggingface.co/docling-project/docling-layout-heron/resolve/8f39ad3c0b4c58e9c2d2c84a38465abf757272d8/preprocessor_config.json /opt/docling-models/docling-project--docling-layout-heron/preprocessor_config.json
ADD --checksum=sha256:00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c \
  https://huggingface.co/docling-project/docling-layout-heron/resolve/8f39ad3c0b4c58e9c2d2c84a38465abf757272d8/model.safetensors /opt/docling-models/docling-project--docling-layout-heron/model.safetensors
ADD --checksum=sha256:984e122ceb8ccf84d84c9d2882f6f2302a44b4f1e577babd6289892c36f3cffd \
  https://huggingface.co/docling-project/docling-models/resolve/fc0f2d45e2218ea24bce5045f58a389aed16dc23/model_artifacts/tableformer/accurate/tm_config.json /opt/docling-models/docling-project--docling-models/model_artifacts/tableformer/accurate/tm_config.json
ADD --checksum=sha256:2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9 \
  https://huggingface.co/docling-project/docling-models/resolve/fc0f2d45e2218ea24bce5045f58a389aed16dc23/model_artifacts/tableformer/accurate/tableformer_accurate.safetensors /opt/docling-models/docling-project--docling-models/model_artifacts/tableformer/accurate/tableformer_accurate.safetensors
RUN find /opt/docling-models -type f -exec chmod 0644 {} +

ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1

# Automation intentionally retains npm for isolated candidate verification.
# Replace its bundled tree from checksum-pinned registry archives. Direct
# extraction avoids resolving npm's source-only workspaces while still making
# each retained vulnerable transitive package an exact, asserted input.
ADD --checksum=sha256:5dbb86c71d07a1957f2e90734092dd6a58bdcd9ebc2d8d41ca1c6e6a21d364e1 \
  https://registry.npmjs.org/npm/-/npm-12.0.2.tgz /tmp/npm.tgz
ADD --checksum=sha256:5d06001fddd25cbee90c96db4dc5b7b57711b984c3141e28d10f143deb52dbaf \
  https://registry.npmjs.org/brace-expansion/-/brace-expansion-5.0.9.tgz /tmp/npm-brace-expansion.tgz
ADD --checksum=sha256:ad1790063beea11a312c801df30d58e147de762f4f77787552376eb7424623e5 \
  https://registry.npmjs.org/ip-address/-/ip-address-10.3.1.tgz /tmp/npm-ip-address.tgz
ADD --checksum=sha256:bcedf25a21daecd1a18fb5e19ab855b7d79ec8ef1da175e8ba85cfc0ed0069d1 \
  https://registry.npmjs.org/tar/-/tar-7.5.21.tgz /tmp/npm-tar.tgz
RUN set -eux; \
  rm -rf /usr/local/lib/node_modules/npm; \
  install -d /usr/local/lib/node_modules/npm; \
  tar --extract --gzip --file /tmp/npm.tgz \
    --directory /usr/local/lib/node_modules/npm --strip-components=1; \
  for package in brace-expansion ip-address tar; do \
    rm -rf "/usr/local/lib/node_modules/npm/node_modules/$package"; \
    install -d "/usr/local/lib/node_modules/npm/node_modules/$package"; \
    tar --extract --gzip --file "/tmp/npm-$package.tgz" \
      --directory "/usr/local/lib/node_modules/npm/node_modules/$package" \
      --strip-components=1; \
  done; \
  rm -f /tmp/npm.tgz /tmp/npm-brace-expansion.tgz /tmp/npm-ip-address.tgz /tmp/npm-tar.tgz; \
  test "$(npm --version)" = "$NPM_VERSION"; \
  node -e 'const root="/usr/local/lib/node_modules/npm/node_modules"; const expected={"brace-expansion":process.env.NPM_BRACE_EXPANSION_VERSION,"ip-address":process.env.NPM_IP_ADDRESS_VERSION,pacote:"22.0.0",sigstore:"5.0.0",tar:process.env.NPM_TAR_VERSION,"tinyglobby/node_modules/picomatch":"4.0.5"}; for (const [name,version] of Object.entries(expected)) { const actual=require(`${root}/${name}/package.json`).version; if (actual !== version) throw new Error(`${name}: expected ${version}, got ${actual}`); }'; \
  rm -rf /root/.npm

COPY package.json package-lock.json tsconfig.base.json ./
COPY .gitignore .gitignore
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json
COPY workers/ingestion/pyproject.toml workers/ingestion/pyproject.toml
COPY workers/ingestion/requirements-torch-cpu.txt workers/ingestion/requirements-torch-cpu.txt

RUN npm ci

# Dependency installation is cached independently from candidate source.
RUN python3 -m venv .venv \
  && .venv/bin/python -m pip install --no-cache-dir --upgrade \
    "pip==$PYTHON_PIP_VERSION" \
    "setuptools==$PYTHON_SETUPTOOLS_VERSION" \
    "wheel==$PYTHON_WHEEL_VERSION" \
  && .venv/bin/python -m pip install --no-cache-dir -r workers/ingestion/requirements-torch-cpu.txt \
  && .venv/bin/python -c "import tomllib; p=tomllib.load(open('workers/ingestion/pyproject.toml','rb'))['project']; print('\\n'.join(p['dependencies']+p['optional-dependencies']['test']))" > /tmp/worker-requirements.txt \
  && .venv/bin/python -m pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r /tmp/worker-requirements.txt \
  && .venv/bin/python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'"

COPY packages/core/src/providerRegistry.json /app/providerRegistry.json
COPY packages/core packages/core
COPY apps/api apps/api
COPY workers/ingestion workers/ingestion
COPY db db

RUN rm -f packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo \
  && npm --workspace @topomare/rockingest-core run build \
  && npm --workspace @topomare/rockingest-api run build

RUN .venv/bin/python -m pip install --no-cache-dir --no-deps ./workers/ingestion \
  && .venv/bin/python -m pip uninstall --yes pip setuptools wheel \
  && test -z "$(find /app/.venv/lib -path '*/site-packages/*' \
    \( -name 'pip' -o -name 'pip-*.dist-info' \
       -o -name 'setuptools' -o -name 'setuptools-*.dist-info' \
       -o -name 'wheel' -o -name 'wheel-*.dist-info' \) -print -quit)"

# Execute candidate application imports without network access.
RUN --network=none .venv/bin/python -c "import climbing_ingest_worker.auto_patch, docling, img2table, PIL, psycopg, pytesseract"

# Creating the immutable application venv is the image's only packaging step.
# Remove ensurepip and its bundled wheels from the final runtime filesystem.
RUN apt-get purge -y --auto-remove python3-venv \
  && rm -rf /var/lib/apt/lists/* /var/cache/apt/* \
  && ! command -v pip \
  && ! command -v pip3

# Execute candidate application imports without network access.
RUN --network=none .venv/bin/python -c "import climbing_ingest_worker.auto_patch"

# Native client releases change independently of the heavyweight Python and
# application dependency/build layers. Keep those layers reusable.
COPY ops/native-clients/pins.json /app/native-client-pins.json
COPY ops/native-clients/install.mjs /app/native-client-install.mjs
RUN NODE_OPTIONS=--max-old-space-size=1024 node /app/native-client-install.mjs auto_patch /usr/local /app/native-client-pins.json

# The direct release supplies the exact canonical source history. Runtime only
# imports this immutable bundle into the named metadata volume; it has no remote.
COPY --from=rockingest-source /source.bundle /opt/rockingest-source.bundle
RUN git init -b main \
  && git config user.name Rockingest-Automation \
  && git config user.email rockingest-automation@invalid \
  && git fetch --no-tags /opt/rockingest-source.bundle refs/heads/main \
  && git reset --hard FETCH_HEAD \
  && git config topomare.repository rockingest

RUN groupadd --gid 62005 rockingest \
  && groupadd --gid 62010 codex-child \
  && useradd --uid 62010 --gid 62010 --home-dir /var/lib/rockingest/codex-child --create-home \
    --shell /usr/sbin/nologin codex-child \
  && install -d -o 62010 -g 62010 -m 0700 /var/lib/rockingest/codex-child/.codex \
  && ln -s python3 /usr/bin/python

# Candidate parser verification runs as the unprivileged Codex child. Root-only
# validation would miss the same model permission failure as ingestion.
RUN /app/.venv/bin/python -c "import os; os.setgid(62010); os.setuid(62010); from climbing_ingest_worker.model_provenance import qualified_model_manifest; assert len(qualified_model_manifest()['models']) == 2"

# Actual deterministic DOCX converter, as the unprivileged worker, with no network.
RUN --network=none /app/.venv/bin/python -c "import os,runpy; os.setgid(62010); os.setuid(62010); runpy.run_path('/app/ops/images/check-docx-renderer.py',run_name='__main__')"

RUN --network=none /app/.venv/bin/python -c "import os; os.setgid(62010); os.setuid(62010); os.execv('/usr/local/bin/node',['node','/app/native-client-install.mjs','verify','auto_patch','/usr/local','/app/native-client-pins.json'])"

CMD ["npm", "run", "auto-patch:worker"]
