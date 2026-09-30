# Proposal Final Stamps

Human Final Stamps in Rockingest apply to individual proposals. In a source,
use **Review proposals**, or select a page and use **Review this page**. The
page review first selects a source candidate, then loads only proposals for
that exact candidate and source. Compare the proposal and its citations with
the original evidence, check the confirmation, and select **Record Final Stamp
for this proposal**. Refusal and source feedback also apply to that proposal.

The existing proposal finalization endpoint records the actual authenticated
Platform reviewer. It locks and finalizes the selected proposal; other
proposals remain independent. A changed source cycle or candidate binding
blocks the action. Changes to unrelated proposals do not invalidate this
selection merely because the whole source view hash changed.

Final Stamps are local human decisions. A pending RockDB source-copy receipt
does not prevent the stamp. Submission retains its separate source-copy and
authorization requirements. RockDB integration work remains deferred.

The legacy topo JSON archive has a distinct **Approve topo archive** action.
It is not a proposal Final Stamp and does not approve proposals for RockDB.
Its original artifacts and historical approvals remain immutable.

The web uses **AI Extraction Review** for the automated source check and
**RockDB** for the destination product. Existing API paths and wire identifiers
retain their stable names.

Verification includes web build, type checks and unit tests, a native
PostgreSQL check that approving/refusing proposals leaves other proposals
and document stamps untouched, and the isolated browser operator journey.
This UI release does not include the pending review-completion migration or
claim that Baía/Cabo model qualification is complete.
