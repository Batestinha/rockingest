# python:3.12-slim
FROM python@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79

WORKDIR /app/workers/ingestion

COPY ops/images/rockingest-docx-renderer.pref /etc/apt/preferences.d/rockingest-docx-renderer

RUN apt-get update \
  && apt-get dist-upgrade -y \
  && apt-get install -y --no-install-recommends \
    file \
    libreoffice-writer=4:25.2.3-2+deb13u9 \
    libseccomp2 \
    fonts-dejavu-core=2.37-8 \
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

# Offline Docling layout/TableFormer model inputs. Changes require the matching
# model-lock.json update and native qualification; inference has no downloader.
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

RUN python -m pip install --no-cache-dir --upgrade \
    pip==26.2.1 \
    setuptools==84.0.0 \
    wheel==0.48.0

COPY workers/ingestion/pyproject.toml ./
COPY workers/ingestion/requirements-torch-cpu.txt ./
# Resolve heavyweight dependencies from the pinned manifest before copying code.
RUN python -c "import tomllib; print('\\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > requirements-runtime.txt
RUN python -m pip install --no-cache-dir -r requirements-torch-cpu.txt \
  && python -m pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements-runtime.txt \
  && python -c "import importlib.metadata as m; offenders=sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower().startswith(('cuda-', 'nvidia-'))); assert not offenders, f'GPU packages installed in CPU worker image: {offenders}'"

COPY packages/core/src/providerRegistry.json /app/providerRegistry.json
COPY workers/ingestion/src ./src
RUN python -m pip install --no-cache-dir --no-deps . \
  && python -m pip uninstall --yes pip setuptools wheel \
  && rm -rf /usr/local/lib/python3.12/ensurepip \
  && test -z "$(find /usr/local/lib/python3.12/site-packages -maxdepth 1 \
    \( -name 'pip' -o -name 'pip-*.dist-info' \
       -o -name 'setuptools' -o -name 'setuptools-*.dist-info' \
       -o -name 'wheel' -o -name 'wheel-*.dist-info' \) -print -quit)"

# Execute candidate application imports without network access.
RUN --network=none python -c "import climbing_ingest_worker.main, docling, img2table, PIL, psycopg, pytesseract"

RUN groupadd --gid 62005 rockingest \
  && useradd --uid 62005 --gid 62005 --no-create-home --shell /usr/sbin/nologin rockingest

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    HOME=/tmp/rockingest
COPY ops/images/check-docx-renderer.py /app/check-docx-renderer.py
USER 62005:62005
RUN --network=none python /app/check-docx-renderer.py
RUN --network=none python -c "from climbing_ingest_worker.model_provenance import qualified_model_manifest; assert len(qualified_model_manifest()['models']) == 2"
CMD ["rockingest-worker"]
