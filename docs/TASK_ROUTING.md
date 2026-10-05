# Task policies and model results

The Tasks tab contains independently configurable extraction, verification and
recovery policies. Efficient, Balanced and Frontier are starting recommendations,
not universal capability scores. All categories are initially allowed. Operators
may restrict automatic eligibility, change the starting effort, or prefer an exact
model/native effort or thinking budget. Reasoning controls follow the selected
model's metadata; fixed models display Provider controlled.

An exact override tries preferred accounts in order, then other suitable accounts
for the same configuration, then the task's automatic policy. With no account
order any suitable connected account may serve it. The optional global account
preference breaks ties among suitable automatic configurations. It never removes
other accounts or introduces a global model.

Automatic candidates must have credentials (or a commissioned local endpoint), an
allowed category, appropriate input modalities, sufficient advertised context and
output limits, and a successful access check for their exact native settings.
Account cooldowns and bounded execution still apply. Missing provider limits are
unknown; an access check and runtime validation remain necessary. Unclassified
models are visible in Models & results. Their category can be supplied there, or
they can be selected explicitly and checked before use.

Saving a policy does not wait for inference. The broker queues at most two new
checks per selection and at most six outstanding checks. Workers continue with
eligible fallbacks. Failed checks are retained and can be retried explicitly;
automatic retry waits 24 hours or a changed credential revision. Catalog refresh
and selection previews do not run inference. Catalogs survive refresh failure as
stale data. Claude and Gemini subscription suggestions come from the registry's
linked provider documentation where no account catalog is available; suggestions
do not imply entitlement.

## Evidence and limits

Request completion, access checks, independent task assessments and human
decisions are separate records. A completed request is not a quality result.
Historical calls without configuration identity stay unassessed. Model agreement
is diagnostic only and does not improve automatic ranking.

Evidence is grouped by task, provider, endpoint, access method, exact model,
native effort/budget, registry version and task-contract version. Repeated calls
on one case count once. Image tasks identify a case by source image hashes;
text-only work uses its durable job identity. Conflicting independent assessments
of a case count as a failure. Fewer than three distinct assessed cases leave the
starting recommendation in control. Thereafter the smoothed score is
`(passed + 2) / (assessed + 3)`: below 0.5 excludes the configuration, and at least
0.8 can promote it across the allowed categories. These are conservative routing
heuristics, not calibrated probabilities or a claim of general model quality.
Explicit overrides remain preferred while suitable; hard requirements still win.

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

## Maintaining the registry

`packages/core/src/providerRegistry.json` is shared by browser and workers.
Account catalog metadata overrides built-in native controls. Review the linked
official provider documentation before adding a model family or adapter setting;
do not infer support just from a model name. Bump the registry version for changed
selection semantics so old checks and evidence cannot silently qualify a new
configuration. Legacy checks without a version are retained only for unchanged
exact native settings, until versioned checks exist for that model.

Task contract changes also require bumping the task-contract version in
`task_routing.configuration_key`. Migration 062 creates immutable assessment
records and protects attempt identity. Runtime role reconciliation and recovery
verification must preserve those boundaries. The database recovery image ships
the updated verifier and migration files.
