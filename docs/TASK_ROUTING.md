# Exact task configurations and model results

Each of the seven task types has its own primary configuration and ordered fallback
list. An entry specifies provider, model identifier, API or subscription access,
endpoint, native reasoning settings, and optional account preference order.
Rockingest does not classify models or translate an effort scale into provider
parameters. Empty controls omit the corresponding provider parameter. Provider
budgets, booleans and enums retain their exact values, including supported sentinel
values such as Gemini’s `-1` (dynamic) and `0` (disabled).

Each entry tries its preferred accounts, then the optional global preferred
account, then any other suitable account. Matching requires the same provider,
access method and normalized API endpoint. Only configured entries are candidates.
The next fallback is considered after suitable accounts for the preceding entry.
Without an eligible entry, the task waits. An unconfigured task stays unconfigured.

Input modality, advertised context/output limits, access qualifications, cooldowns,
independent quality exclusions and the bounded execution budget remain eligibility
requirements. A task's execution limit can make a native budget unavailable; it is
never clamped or replaced by another effort setting. Credentials remain private.

Saving queues at most two new access checks per selection and six outstanding
checks overall. Checks validate the exact model, native settings and modality.
Browsing or refreshing catalogs never runs inference. Failed checks stay visible;
automatic retries wait 24 hours or a changed credential revision. Claude and Gemini
subscription catalogs use linked provider documentation where their official
clients do not expose account catalogs; those suggestions do not prove entitlement.

## Evidence and limits

Only independent task checks and attributable human decisions affect eligibility.
Request success, access checks and model agreement do not assess task quality.
Evidence is scoped by task, provider, endpoint, access method, exact model, native
settings and contract versions. Repeated cases count once and conflicting results
count as a failure. At least three distinct assessed cases and a smoothed pass
ratio `(passed + 2) / (assessed + 3)` below 0.5 exclude an entry. Evidence never
promotes, reorders or introduces configurations. This exclusion is a conservative
heuristic, not a calibrated probability or general model benchmark.

Equivalent historical settings reuse qualifications and independent cases only
when the old adapter's actual parameters match exactly. Old and new observations
of one case count once. Historical attempt records are never rewritten.

Current independent assessment producers are protected parser regression checks
after a fresh repair synthesis, and human decisions attributable to an exact
model-produced source unit, field and value. Human evidence is sampled fact
evidence, not approval of every fact in a response. Other tasks remain pending
independent assessment until an attributable check is available. A model's own
verdict is not used as its quality label. Missing evidence never becomes success.

The Models & results tab exposes real attempts, their selection basis and
assessment sources. Account cards identify subscriptions, APIs, compatible APIs
and local models; API email is explicitly User supplied. Identity is display
metadata and never changes credential identity, duplicate detection or routing.
OpenAI identity lookup falls back to selected display claims in that same
commissioned session's ID token if the current-account lookup supplies no email.
Those claims never authenticate an account or authorize any action.

## Provider contracts and migration

`packages/core/src/providerRegistry.json` lists supported native controls by model
and access method, with official documentation sources. Account-reported effort
values override the documented list. Unknown values are never mapped to a shared
scale. Only allowlisted parameter paths can enter requests. API and CLI adapters
validate combinations and pass values unchanged. New native calls pin the full
`reasoning_settings` object in immutable attempts; old display columns remain for
historical readers.

Migration 063 captures previews from the still-running v2 broker. Each explicit
group override is copied into its individual tasks. Otherwise each task receives
its currently eligible selection. A different eligible old selection becomes a
visible fallback for an explicit override. No eligible selection leaves a task
unconfigured. Revision and account-scope checks reject stale snapshots. Fresh,
untouched installations start with seven unconfigured tasks.

The direct release keeps the database backup and sanitized routing snapshot. After
this incompatible routing migration commits, an activation failure must resume the
same release, reusing built images. It cannot automatically restart a v2 worker
against v3 settings. Rollback requires the corresponding retained database backup.
