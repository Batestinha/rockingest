#!/usr/bin/env python3
"""Remove stale duplicate .dist-info directories from a Python site-packages tree.

Dockerfile.visual copies the visual runtime's whole site-packages over the engine's and then re-pins only the
engine's direct requirements. Transitive packages present in both trees kept two .dist-info directories (8 in
the qualified engine base, 2026-11-10: certifi, fonttools, pycparser, pydantic, pydantic_core, rpds-py,
soupsieve, websockets), while their module files are one version's. pip and importlib.metadata then report
whichever directory readdir returns first.

For each project with more than one .dist-info, the one whose RECORD hashes match the files on disk is the
installed one; the others are removed. Only metadata directories are removed, never module files, so the
code that runs does not change. If no candidate clearly matches, nothing is removed and the run fails.
usage: dedupe-dist-info.py [site-packages] [--check]
"""
import base64
import collections
import csv
import hashlib
import os
import re
import shutil
import sys


def project(directory):
    return re.sub(r"[-_.]+", "_", directory[: -len(".dist-info")].rsplit("-", 1)[0]).lower()


def score(root, directory):
    """(files whose hash matches its RECORD, files that are missing or differ)."""
    matched = differing = 0
    with open(os.path.join(root, directory, "RECORD"), newline="") as handle:
        for row in csv.reader(handle):
            if len(row) < 2 or not row[1] or ".dist-info/" in row[0]:
                continue
            algorithm, _, expected = row[1].partition("=")
            try:
                with open(os.path.normpath(os.path.join(root, row[0])), "rb") as installed:
                    actual = base64.urlsafe_b64encode(hashlib.new(algorithm, installed.read()).digest()).rstrip(b"=").decode()
            except OSError:
                differing += 1
                continue
            if actual == expected:
                matched += 1
            else:
                differing += 1
    return matched, differing


def plan(root):
    groups = collections.defaultdict(list)
    for name in os.listdir(root):
        if name.endswith(".dist-info") and os.path.isdir(os.path.join(root, name)):
            groups[project(name)].append(name)
    stale, unresolved = [], []
    for name, directories in sorted(groups.items()):
        if len(directories) < 2:
            continue
        scored = sorted(((score(root, d), d) for d in directories), key=lambda item: (item[0][1], -item[0][0]))
        (best_matched, best_differing), keep = scored[0]
        # The installed copy matches strictly better than every other one; anything less is a guess.
        if best_matched == 0 or any((m, d) == (best_matched, best_differing) or d <= best_differing and m >= best_matched
                                    for (m, d), _ in scored[1:]):
            unresolved.append((name, directories))
            continue
        stale.extend(directory for _, directory in scored[1:])
        print(f"{name}: keep {keep} ({best_matched} files match), remove {', '.join(d for _, d in scored[1:])}")
    return stale, unresolved


def main(argv):
    root = next((a for a in argv if not a.startswith("--")), "/usr/local/lib/python3.12/site-packages")
    stale, unresolved = plan(root)
    for name, directories in unresolved:
        print(f"{name}: cannot tell which of {', '.join(sorted(directories))} is installed", file=sys.stderr)
    if unresolved:
        return 1
    if "--check" in argv:
        return 1 if stale else 0
    for directory in stale:
        shutil.rmtree(os.path.join(root, directory))
    left, _ = plan(root)
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
