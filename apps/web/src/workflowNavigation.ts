import { useCallback, useEffect, useRef, useState } from "react";
import type { SourceWorkflow } from "./api.js";

export type SourceStage = "intake" | "codex" | "evidence" | "reconcile" | "editions" | "stamp" | "submit";
export type WorkspaceLocation =
  | { view: "dashboard" | "sources" | "review" | "inbox" | "runs" | "parsers" | "submissions" }
  | { view: "operations"; sourceId?: string }
  | { view: "source"; sourceId: string; stage: SourceStage; itemId?: string; subjectId?: string; documentId?: string };
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/iu;
const sourceStages: readonly string[] = ["intake", "codex", "evidence", "reconcile", "editions", "stamp", "submit"];
const unsavedEditors = new Set<symbol>();

export function useUnsavedNavigationGuard(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return;
    const editor = Symbol("unsaved evidence");
    unsavedEditors.add(editor);
    return () => { unsavedEditors.delete(editor); };
  }, [dirty]);
}
const canLeave = () => unsavedEditors.size === 0 || window.confirm("Discard unsaved evidence edits? Save the current revision to keep your changes, or cancel to continue editing.");

export function parseWorkspaceLocation(search: string, fallback: "dashboard" | "review" | "inbox"): WorkspaceLocation {
  const query = new URLSearchParams(search);
  const view = query.get("view");
  const sourceId = query.get("source");
  if (view === "source" && sourceId && uuid.test(sourceId)) {
    const stage = query.get("stage") ?? "intake";
    const itemId = query.get("item");
    const subjectId = query.get("subject");
    const documentId = query.get("document");
    return { view, sourceId, stage: sourceStages.includes(stage) ? stage as SourceStage : "intake",
      ...(itemId && uuid.test(itemId) && ["stamp", "submit"].includes(stage) ? { itemId } : {}),
      ...(subjectId && uuid.test(subjectId) && ["evidence", "reconcile"].includes(stage) ? { subjectId } : {}),
      ...(documentId && uuid.test(documentId) ? { documentId } : {}) };
  }
  if (view === "inbox" || view === "runs" || view === "parsers" || view === "submissions") return { view };
  if (view === "operations") return { view, ...(sourceId && uuid.test(sourceId) ? { sourceId } : {}) };
  if (view === "dashboard" || view === "sources" || view === "review") return { view };
  return { view: fallback };
}

export function workspaceHref(location: WorkspaceLocation): string {
  const query = new URLSearchParams({ view: location.view });
  if ("sourceId" in location && location.sourceId) query.set("source", location.sourceId);
  if (location.view === "source") {
    query.set("stage", location.stage);
    if (location.itemId) query.set("item", location.itemId);
    if (location.subjectId) query.set("subject", location.subjectId);
    if (location.documentId) query.set("document", location.documentId);
  }
  return `?${query}`;
}

export function nextSourceStage(action: string, source?: SourceWorkflow): SourceStage {
  switch (action) {
    case "inspect_codex_runtime": return "codex";
    case "final_stamp": return "stamp";
    case "reconcile_source_candidates": return "reconcile";
    case "inspect_evidence_queue":
    case "review_source_evidence":
    case "resolve_stale_or_blocked_evidence": return "evidence";
    case "map_and_submit":
    case "inspect_final_decisions":
    case "inspect_receipt": return "submit";
    case "wait": return source?.phases.parse === "complete" ? "codex" : "intake";
    default: return "intake";
  }
}

export function sourceEvidencePhase(source: Pick<SourceWorkflow, "phases" | "evidenceReview">): SourceWorkflow["phases"]["parse"] {
  if (source.phases.parse !== "complete") return "not_started";
  if (!source.evidenceReview) return source.phases.humanReview === "complete" ? "complete" : "not_started";
  return source.evidenceReview.status === "current" && source.evidenceReview.complete ? "complete" : "awaiting_action";
}

export function useWorkspaceNavigation(fallback: "dashboard" | "review" | "inbox") {
  const [location, setLocation] = useState(() => parseWorkspaceLocation(window.location.search, fallback));
  const historyIndex = useRef<number>(window.history.state?.rockingestIndex ?? 0);
  const restoring = useRef(false);
  useEffect(() => {
    window.history.replaceState({ ...window.history.state, rockingestIndex: historyIndex.current }, "");
    const restore = (event: PopStateEvent) => {
      if (restoring.current) { restoring.current = false; return; }
      const nextIndex = Number(event.state?.rockingestIndex ?? 0);
      if (!canLeave()) {
        restoring.current = true;
        window.history.go(historyIndex.current - nextIndex);
        return;
      }
      historyIndex.current = nextIndex;
      setLocation(parseWorkspaceLocation(window.location.search, fallback));
    };
    window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, [fallback]);
  const navigate = useCallback((next: WorkspaceLocation, options?: { replace?: boolean }) => {
    const href = workspaceHref(next)+(new URLSearchParams(window.location.search).get("legacy")==="1"?"&legacy=1":"");
    if (href === window.location.search) return;
    if (!canLeave()) return;
    if (options?.replace) window.history.replaceState({ ...window.history.state, rockingestIndex: historyIndex.current }, "", href);
    else window.history.pushState({ rockingestIndex: ++historyIndex.current }, "", href);
    setLocation(next);
  }, []);
  return [location, navigate] as const;
}
