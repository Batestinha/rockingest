#!/usr/bin/env python3
"""Score one run's photo readings against the whole-sector line reference.

Each traced appearance is one printed route number on one gallery photo. A
reading passes when it proposes exactly one line for that number and the line
meets the qualification tests used elsewhere: drawn in order, every part within
the tolerance of the reference, and both ends within the tolerance.
"""
import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

import numpy as np

from compare_foreground_guide import distance, in_order  # noqa: E402

TOLERANCE = 9


def line_error(reference, proposed):
    if len(proposed) < 2 or not np.isfinite(proposed).all() or not in_order(proposed, reference, TOLERANCE):
        return None
    return round(max(distance(proposed, reference), math.dist(proposed[0], reference[0]),
                     math.dist(proposed[-1], reference[-1])), 2)


def score(reference, plates_dir):
    rows, extras = [], []
    for slot_key, plate in sorted(reference.items(), key=lambda item: int(item[0])):
        reading = json.loads((Path(plates_dir) / ("slot-%02d.json" % int(slot_key))).read_text())
        if reading["originalSha256"] != plate["originalSha256"]:
            raise ValueError("slot %s was read from another original" % slot_key)
        frame = np.asarray(plate["frame"], float)
        lines = reading.get("lines", []) or []
        held = reading.get("held", []) or []
        for label, route in plate["routes"].items():
            if "points" not in route:
                continue
            mine = [line for line in lines if str(line.get("label")) == label]
            reasons = sorted({h.get("code", "?") for h in held if str(h.get("label")) == label})
            row = {"slot": int(slot_key), "title": plate.get("title"), "label": label, "proposed": len(mine)}
            if not mine:
                row.update(outcome="missing", holds=reasons)
            elif len(mine) > 1:
                row.update(outcome="wrong", why="several_lines")
            else:
                error = line_error(np.asarray(route["points"], float), np.asarray(mine[0]["points"], float) * frame)
                if error is None:
                    row.update(outcome="wrong", why="order_or_branch")
                elif error <= TOLERANCE:
                    row.update(outcome="pass", errorUnits=error)
                else:
                    row.update(outcome="wrong", why="off_line", errorUnits=error)
            rows.append(row)
        known = set(plate["routes"])
        for line in lines:
            if str(line.get("label")) not in known:
                extras.append({"slot": int(slot_key), "label": line.get("label")})
    return rows, extras


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True)
    parser.add_argument("--plates", required=True, action="append")
    parser.add_argument("--name", action="append")
    parser.add_argument("--out")
    args = parser.parse_args()
    reference = json.loads(Path(args.reference).read_text())
    report = {}
    for index, plates in enumerate(args.plates):
        name = args.name[index] if args.name else plates
        rows, extras = score(reference, plates)
        totals = Counter(row["outcome"] for row in rows)
        holds = Counter(code for row in rows if row["outcome"] == "missing" for code in (row["holds"] or ["no_hold_recorded"]))
        wrong = Counter(row["why"] for row in rows if row["outcome"] == "wrong")
        report[name] = {"appearances": len(rows), "totals": dict(totals), "extras": extras,
                        "missingHolds": dict(holds), "wrongReasons": dict(wrong), "rows": rows}
        print("== %s: %d appearances  pass=%d wrong=%d missing=%d  extra-lines=%d" % (
            name, len(rows), totals["pass"], totals["wrong"], totals["missing"], len(extras)))
        print("   missing by hold:", dict(holds.most_common()))
        print("   wrong by reason:", dict(wrong.most_common()))
        by_slot = {}
        for row in rows:
            by_slot.setdefault((row["slot"], row["title"]), Counter())[row["outcome"]] += 1
        for (slot, title), counts in sorted(by_slot.items()):
            print("   slot %2d %-28s pass=%d wrong=%d missing=%d" % (slot, (title or "")[:28], counts["pass"], counts["wrong"], counts["missing"]))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
