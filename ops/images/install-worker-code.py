"""Replace only this pure-Python wheel's code, retaining qualified dependencies.

The controller requires byte-identical pyproject.toml, including metadata and
entry points. No installer or network is needed in the immutable runtime image.
Keep the installed wheel RECORD accurate for the new application bytes.
"""
import base64
import csv
import hashlib
import importlib.metadata
import shutil
import sysconfig
import tomllib
from pathlib import Path

project = tomllib.loads(Path("workers/ingestion/pyproject.toml").read_text())["project"]
dist = importlib.metadata.distribution(project["name"])
assert dist.version == project["version"]
purelib = Path(sysconfig.get_path("purelib")).resolve()
package = "climbing_ingest_worker"
target = purelib / package
assert target.is_dir() and not target.is_symlink()
records = [f for f in dist.files if f.name == "RECORD" and f.parent.name.endswith(".dist-info")]
assert len(records) == 1
record = Path(dist.locate_file(records[0]))
assert record.parent.parent.resolve() == purelib
with record.open(newline="") as stream:
    rows = [r for r in csv.reader(stream) if not r[0].startswith(f"{package}/")]
shutil.rmtree(target)
shutil.copytree(Path("workers/ingestion/src") / package, target,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
for path in sorted(target.rglob("*")):
    assert not path.is_symlink()
    if path.is_file():
        data = path.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append([str(path.relative_to(purelib)), f"sha256={digest}", str(len(data))])
with record.open("w", newline="") as stream:
    csv.writer(stream).writerows(rows)
