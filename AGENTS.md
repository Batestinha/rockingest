# AGENTS.md

## Project Overview

This is a local/private climbing guide ingestion and review app. The importer treats extracted data as candidates, not truth. UI changes must preserve the review boundary: source files remain immutable, extraction output stays reviewable, and canonical records are created only through explicit review decisions.

## Build And Test Commands

- `npm install`
- `npm run db:migrate`
- `npm run typecheck`
- `npm test`
- `npm run test:worker`
- `npm run build`
- `docker compose up --build`

## Web UI Changes

- Treat changes under `apps/web`, API routes that feed the review console, runtime settings surfaced in the console, and parser-gap/auto-patch controls as web-UI-affecting changes.
- Web-UI-affecting changes must also update the Tailscale-served console path. Rebuild/restart the Compose services that serve that path (`web`, `console`, and `tailscale`, plus `api`/worker services when their code or contracts changed) and verify Tailscale still serves `http://console:8080` before handoff.
- Web UI additions should use Ant Design components, `lucide-react` icons, and existing shared local patterns before adding bespoke UI.
- Raw JSON editing must not be a normal review UI path. Use forms, selectors, lists, toggles, and schema-aware controls for editing candidate data or runtime settings. Read-only JSON inspection is acceptable for diagnostic artifacts and reports.
- Keep extraction provenance visible. Candidate and review screens should show source document/page context, extraction source, confidence, provider/model/prompt version when available, warnings, and citations before approval actions.
- Access, hazard, and other safety-sensitive notes must remain visibly marked and require explicit review before promotion.
- Prefer responsive lists, card lists, description lists, timelines, collapses, tabs, and workbench-style layouts for arrays. Use tables only for narrow, predictable datasets where columns fit without routine horizontal scrolling.
- UI pieces that identify guides, pages, candidates, parser gaps, patch runs, reviews, or canonical entities should show a human-readable name or summary first. IDs may be shown as secondary copyable/reference text, but must not be the only label when readable text exists.
- Add search or filtering wherever a reviewer is likely to scan more than a small screen of documents, candidates, runtime reviews, parser gaps, patch runs, or entity choices. Searches should cover readable labels and stable IDs.
- Use semantic action icons: `Eye` for view/inspect, `Pencil` for edit, `Trash2`/`X` for delete/cancel/reject, `Plus` for create/add, `RefreshCw` for refresh/sync, `Play` for run/start, `Square` for stop, `Search` for search, `Copy` for copy, `ExternalLink` for open, `Download` for export/download, and `ShieldAlert` for dangerous or elevated actions. Icon-only buttons must include accessible labels.
- Do not add semantically duplicated controls, pages, or forms when the same workflow exists elsewhere. Reuse the existing API action, component, or renderer pattern unless a distinct workflow genuinely needs a separate surface.
- Top-level tabs should contain the primary reviewer/operator workflow. Use modals or drawers only for transient inspection, confirmations, secondary context, or small focused tasks.

## Runtime And Verification

- For frontend-only work, run at least `npm --workspace @climbing-guide/web run typecheck`. For shared type/API changes, run `npm run typecheck` and the relevant API tests. For worker/parser changes, run `npm run test:worker`.
- If a change affects files required inside Docker images or runtime wiring, verify with the appropriate Compose rebuild before handoff.
- Do not reset the Postgres database, storage directories, Tailscale state, or other persistent volumes unless explicitly asked.

## Auto-Patch Safety

- The ingestion worker must never edit parser code while processing documents.
- Auto-patch changes must stay in the isolated auto-patch worker flow, remain test-gated, and preserve evidence links back to parser gaps.
- Do not auto-promote access or hazard behavior, canonical promotion changes, schema changes, dependency changes, or broad refactors.
