"""Trusted source paths for read-only helpers in the clean native child."""
import sys
from pathlib import Path


def configure_paths():
    engine = Path(__file__).resolve().parent.parent
    source = engine.parent
    # The release image and an isolated qualification checkout use these two
    # layouts. Never depend on the controller environment or the task cwd.
    paths = (engine, source / 'adapters', source / 'workers/ingestion/src',
             source / 'workers/web_capture/src')
    for path in reversed(paths):
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))
