# Unattended complete-source qualification

Rockingest retired the previous scheduler and recovery system on 28 November 2026. The engineering observation ended without a formal qualification run. This procedure applies to a replacement.

The acceptance target is complete, correct owner-confirmed imports for three
frozen sources within 48 elapsed hours, without engineering intervention.
Job completion, empty queues, extracted facts and a daily import count are not
substitutes for this target.

`scripts/qualification/unattended-20261128.json` freezes the Cabo, Baia and
held-out originals. Its `not_started` status is intentional: the existing
Cabo/Baia references do not cover complete source inventories, and the held-out
source still needs independent annotation. The observation started on
2026-11-28 is engineering evidence, not a formal qualification run.

The [29 November field inventory](../scripts/qualification/gold/baia-inventory-20261129.json) retained the original photo traces.
The user approved one correction to the 797 field references. The description
of *Traseiro*, S6, ended on page 12. The earlier reference appended the sector
heading from page 13. Both editions retained the same 142 hand-traced lines.
Rockexplorer assigns display numbers per photograph. The scorer follows each
published number through its climb ID to the printed rock and problem number.
[Decision and reference hashes](../scripts/qualification/gold/acceptance-baia-20261129.json).

The full-route reference records 12 shared starts or finishes in ten numbered
Baía climbs. Each drawing must follow the distinctive branch and the visible
common section in order. Its published record must resolve the printed
reference to the correct climb on the same boulder. Different photographs
retain their own coordinates. Earlier field and photo scores remain
reproducible under their recorded hashes. [Full-route reference](../scripts/qualification/gold/baia-full-routes-20261129.json).

For a single numbered climb offering a drop-off or a top-out, the drawing
continues to the top and the description retains the optional drop-off. The
new Baía reference applied that decision to Eclipse Solar (O4) on page 8.
Endomorfismo (O6) on page 9 already had a full reference line.
[Optional-finish source evidence and waypoints](../scripts/qualification/gold/baia-optional-finishes-20261129.json).

The next reference recorded five user-approved measurements from four
original photographs. B3, J1 and J4 included their visible common starts.
A′2 began at the end of the last yellow dash. M2 retained its route tip and
gained a separate point at the centre of its printed numeral. Each correction
identified the embedded original by SHA-256. The line and numeral tolerances
stayed at ten and eighteen page pixels.
[Frozen photographs and waypoints](../scripts/qualification/gold/baia-photo-measurements-20261129.json).

Before a formal run, freeze an independent reference covering every source's
climbs, context, omissions, safety facts, locations and topo evidence. Bind its
digest as `completeSourceGoldSha256` in a new `qualified_run` manifest and use a
new output directory. Do not relabel an existing observation or replace its
baseline. The existing field-level gold evaluator alone does not establish
complete owner inventory coverage.

Run `python -m rockingest_engine.unattended_report --manifest MANIFEST --output
DIRECTORY` inside the engine runtime. The observer uses bounded, read-only,
repeatable-read snapshots. Host scheduling must respect the pressure and
starvation guards. Preserve the original baseline, manifest, cursor, reports
and any `completion-observation.json`.

The observer retains the latest complete observation obtained by the deadline.
The timestamp is taken after the consistent read finishes. It cannot infer an
on-time completion from the first poll after hour 48. A missed sample leaves
the deadline unproven. Rounded display hours never trigger milestone reports.

An independent full-source comparison must bind the reference hash, all three
source versions and the digest of that exact observation. Supply its result
with `--comparison FILE`; the required fields are `referenceSha256`,
`observationSha256`, `sourceVersions`, `scope: complete_sources`,
`independent: true` and `passed`. These declarations must come from the
independent comparison, never from queue state or from the candidate's own
assessment. The report does not construct missing gold or perform that
comparison on its own.

A delayed comparison may use the retained completion observation only while
all payload receipts and owner identities still match it. Corrections made
after the deadline cannot retroactively qualify earlier output. A pass also
requires the full elapsed window, current operational completeness, no retained
failure, a caught-up audit cursor, the permitted account policy and complete
billing within every account's allowance. Pauses and deployment changes remain
visible; elapsed time is never subtracted.

Read-only observer fixes can be installed separately from ingestion. Record
their source commit and hash, execute the committed source inside the existing
engine image, and keep the application revision and original observation clock.
This avoids restarting ingestion to change a measurement tool. Retain that
source and its receipt with the observation until the outcome is reviewed.
