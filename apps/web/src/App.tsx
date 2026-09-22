import { AUTH_INVALID_EVENT, SIGNED_OUT_EVENT, authCopy, autoSignIn, resetLoginAttempt } from "./browser-auth.js";
import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Collapse,
  ConfigProvider,
  Descriptions,
  Empty,
  Input,
  Layout,
  List,
  Modal,
  Pagination,
  Select,
  Space,
  Spin,
  Tag,
  Tabs,
  Typography
} from "antd";
import {
  BarChart3,
  CheckCircle2,
  Database,
  Eye,
  Home,
  LogIn,
  LogOut,
  RefreshCw,
  Search,
  Send,
  ShieldAlert,
  Wrench,
  X
} from "lucide-react";
import { Component, useCallback, useEffect, useMemo, useRef, useState, type ErrorInfo, type ReactNode } from "react";
import {
  ApiError,
  beginLogin,
  ingestApi,
  type CatalogSearchResult,
  type CatalogSubmission,
  type FinalStampMutation,
  type ReviewProposal,
  type Session,
  type Visibility,
  type WorkspaceAccess
} from "./api.js";
import { CatalogEntitySelect } from "./CatalogEntitySelect.js";
import { Dashboard } from "./Dashboard.js";
import { Operations } from "./Operations.js";
import { Inbox, DocumentWorkspace, CaptureBatches, Submissions } from "./ExceptionWorkspace.js";
import { Sources } from "./Sources.js";
import { ReconciliationWorkspace } from "./ReconciliationWorkspace.js";
import { SourceEditions } from "./SourceEditions.js";
import { EvidenceWorkspace } from "./EvidenceWorkspace.js";
import { SourceJourney, SourceQueue } from "./SourceJourney.js";
import { nextSourceStage, useWorkspaceNavigation } from "./workflowNavigation.js";
import {
  buildCatalogSelection,
  catalogMappingRule,
  supportedEntityType
} from "./catalogMapping.js";
import "./styles.css";

const { Header, Content } = Layout;
const { Paragraph, Text, Title } = Typography;
const { Search: SearchInput, TextArea } = Input;

type ProposalStatus = "proposed" | "applied" | "blocked" | "refused" | "all";

const FIELD_LABELS: Record<string, string> = {
  name: "Name",
  parentName: "Parent",
  areaName: "Area",
  cragName: "Crag",
  grade: "Grade",
  gradeSystem: "Grade system",
  description: "Description",
  notes: "Notes",
  aspect: "Aspect",
  sitStart: "Sit start",
  lengthMeters: "Length",
  protection: "Protection",
  firstAscent: "First ascent",
  status: "Access status",
  note: "Safety note",
  severity: "Severity",
  targetName: "Target"
};

const ENTITY_FIELDS: Record<string, readonly string[]> = {
  area: ["name", "parentName", "notes"],
  crag: ["name", "areaName", "aspect", "notes"],
  sector: ["name", "cragName", "notes"],
  boulder_problem: ["name", "gradeSystem", "grade", "description", "sitStart", "firstAscent"],
  sport_route: ["name", "gradeSystem", "grade", "description", "lengthMeters", "protection"],
  access_note: ["targetName", "status", "note"],
  hazard_note: ["targetName", "severity", "note"]
};

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function extractedValue(value: unknown): string | null {
  const field = record(value);
  const unwrapped = field && Object.hasOwn(field, "value") ? field.value : value;
  if (typeof unwrapped === "string") return unwrapped;
  if (typeof unwrapped === "number" || typeof unwrapped === "boolean") return String(unwrapped);
  if (Array.isArray(unwrapped)) {
    const values = unwrapped.map(extractedValue).filter((item): item is string => item !== null);
    return values.length ? values.join(", ") : null;
  }
  return null;
}

function reviewedPayload(proposal: ReviewProposal): Record<string, unknown> {
  return record(proposal.editedPayload) ?? record(proposal.candidate.rawPayload) ?? {};
}

function candidateName(proposal: ReviewProposal): string {
  return proposal.candidate.displayName
    ?? extractedValue(reviewedPayload(proposal).name)
    ?? extractedValue(reviewedPayload(proposal).title)
    ?? `${proposal.candidate.entityType} candidate`;
}

function statusColor(status: ReviewProposal["status"]): string {
  return status === "applied" ? "green" : status === "proposed" ? "blue" : status === "blocked" ? "orange" : "red";
}

function dateLabel(value: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}

function humanLabel(path: string): string {
  const key = path.split(".").at(-1) ?? path;
  return key
    .replace(/([a-z0-9])([A-Z])/gu, "$1 $2")
    .replaceAll("_", " ")
    .replace(/^./u, (value) => value.toUpperCase());
}

function evidenceRows(value: unknown, prefix = "", depth = 0): Array<{ key: string; label: string; value: string }> {
  if (depth > 3) return [];
  const object = record(value);
  if (!object) return [];
  const rows: Array<{ key: string; label: string; value: string }> = [];
  for (const [key, item] of Object.entries(object)) {
    const path = prefix ? `${prefix}.${key}` : key;
    const scalar = extractedValue(item);
    if (scalar !== null) {
      rows.push({ key: path, label: humanLabel(path), value: scalar });
      continue;
    }
    if (Array.isArray(item)) {
      const values = item.map(extractedValue).filter((entry): entry is string => entry !== null);
      if (values.length) rows.push({ key: path, label: humanLabel(path), value: values.join("; ") });
      continue;
    }
    rows.push(...evidenceRows(item, path, depth + 1));
  }
  return rows.slice(0, 40);
}

function EvidenceReport({ title, value, empty }: { title: string; value: unknown; empty: string }) {
  const rows = evidenceRows(value);
  return (
    <Card size="small" title={title}>
      {rows.length ? (
        <Descriptions column={{ xs: 1, md: 2 }} size="small">
          {rows.map((row) => (
            <Descriptions.Item key={row.key} label={row.label}>{row.value}</Descriptions.Item>
          ))}
        </Descriptions>
      ) : <Text type="secondary">{empty}</Text>}
    </Card>
  );
}

function diffValue(value: unknown): string {
  const scalar = extractedValue(value);
  if (scalar !== null) return scalar;
  if (value === null || value === undefined) return "Not present";
  try {
    return JSON.stringify(value);
  } catch {
    return "Unrenderable value";
  }
}

function CandidateCodexDiff({ proposal }: { proposal: ReviewProposal }) {
  const candidate = record(proposal.candidate.rawPayload) ?? {};
  const codex = record(proposal.editedPayload);
  if (!codex) {
    return (
      <Card size="small" title="Deterministic candidate / Codex diff">
        <Alert
          type="info"
          showIcon
          message="Codex proposed no field edits"
          description={`The deterministic candidate is unchanged; Codex recommended ${proposal.requestedDecision.replaceAll("_", " ")}. Compare the reviewed facts with the source evidence below before applying the Final Stamp.`}
        />
      </Card>
    );
  }

  const keys = [...new Set([...Object.keys(candidate), ...Object.keys(codex)])]
    .filter((key) => key !== "entityType");
  const changes = keys.flatMap((key) => {
    const before = diffValue(candidate[key]);
    const after = diffValue(codex[key]);
    return before === after ? [] : [{ key, before, after }];
  });

  return (
    <Card size="small" title={`Deterministic candidate / Codex diff (${changes.length})`}>
      {changes.length ? (
        <List
          size="small"
          dataSource={changes}
          renderItem={(change) => (
            <List.Item>
              <Descriptions size="small" column={1} className="full-width" title={FIELD_LABELS[change.key] ?? humanLabel(change.key)}>
                <Descriptions.Item label="Deterministic candidate">{change.before}</Descriptions.Item>
                <Descriptions.Item label="Codex proposed value">{change.after}</Descriptions.Item>
              </Descriptions>
            </List.Item>
          )}
        />
      ) : (
        <Text type="secondary">Codex supplied an edited payload, but it does not change any visible candidate fields.</Text>
      )}
    </Card>
  );
}

function proposedOutcome(proposal: ReviewProposal): { action: string; confirmation: string; danger: boolean } {
  const decision = extractedValue(record(proposal.proposedDecision)?.decision) ?? proposal.requestedDecision;
  switch (decision) {
    case "approved":
    case "approve":
      return {
        action: "Apply approved final stamp",
        confirmation: "This records the reviewed candidate as approved.",
        danger: false
      };
    case "edited":
    case "edit":
      return {
        action: "Apply reviewed edits",
        confirmation: "This records the visible edited facts as the final reviewed candidate.",
        danger: false
      };
    case "rejected":
    case "reject":
      return {
        action: "Apply rejection",
        confirmation: "This rejects the candidate using the displayed Codex recommendation.",
        danger: true
      };
    case "needs_more_context":
      return {
        action: "Return for more context",
        confirmation: "This records that the candidate needs more source context before approval.",
        danger: false
      };
    default:
      return {
        action: `Apply ${decision.replaceAll("_", " ")} decision`,
        confirmation: `This applies the displayed ${decision.replaceAll("_", " ")} recommendation exactly.`,
        danger: true
      };
  }
}

function CandidateEvidence({ proposal }: { proposal: ReviewProposal }) {
  const payload = reviewedPayload(proposal);
  const fields = ENTITY_FIELDS[proposal.candidate.entityType] ?? Object.keys(payload).filter((key) => key !== "entityType");
  const normalized = record(proposal.candidate.normalizedPayload);
  const sourcePage = proposal.candidate.sourcePage;
  const citations = proposal.candidate.sourceCitations.flatMap((value) => {
    const citation = record(value);
    return citation ? [citation] : [];
  });

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <CandidateCodexDiff proposal={proposal} />

      <Descriptions column={{ xs: 1, md: 2 }} bordered size="small" title="Reviewed facts">
        {fields.flatMap((key) => {
          const value = extractedValue(payload[key]);
          return value ? [<Descriptions.Item key={key} label={FIELD_LABELS[key] ?? key}>{value}</Descriptions.Item>] : [];
        })}
      </Descriptions>

      <Descriptions column={{ xs: 1, md: 2 }} bordered size="small" title="Source and extraction provenance">
        <Descriptions.Item label="Source document">{proposal.candidate.sourceDocument.originalFilename}</Descriptions.Item>
        <Descriptions.Item label="Source media">{proposal.candidate.sourceDocument.mediaType}</Descriptions.Item>
        <Descriptions.Item label="Page">{sourcePage?.pageNumber ?? "Document-level evidence"}</Descriptions.Item>
        <Descriptions.Item label="Candidate confidence">
          {proposal.candidate.confidence === null ? "Not reported" : `${Math.round(proposal.candidate.confidence * 100)}%`}
        </Descriptions.Item>
        <Descriptions.Item label="Extraction source">
          {extractedValue(normalized?.extractionSource) ?? "Not reported"}
        </Descriptions.Item>
        <Descriptions.Item label="Parser version">
          {extractedValue(normalized?.parserVersion) ?? "Not reported"}
        </Descriptions.Item>
        <Descriptions.Item label="Provider">
          {extractedValue(normalized?.provider) ?? "Not reported"}
        </Descriptions.Item>
        <Descriptions.Item label="Model">
          {extractedValue(normalized?.model) ?? "Not reported"}
        </Descriptions.Item>
        <Descriptions.Item label="Prompt version">
          {extractedValue(normalized?.promptVersion) ?? "Not reported"}
        </Descriptions.Item>
      </Descriptions>

      <EvidenceReport
        title="Safety review signals"
        value={proposal.safetyReport}
        empty="No safety warnings or blockers were recorded."
      />

      <EvidenceReport
        title="Page extraction artifact"
        value={sourcePage?.artifact}
        empty="No page-level extraction artifact was recorded."
      />

      {sourcePage?.textPreview ? (
        <Collapse items={[{
          key: "source-text",
          label: `Source page ${sourcePage.pageNumber} text`,
          children: <Paragraph className="source-text">{sourcePage.textPreview}</Paragraph>
        }]} />
      ) : null}

      {sourcePage?.imageUrl ? (
        <figure className="source-page-figure">
          <img
            src={sourcePage.imageUrl}
            alt={`Source page ${sourcePage.pageNumber} for ${candidateName(proposal)}`}
            loading="lazy"
          />
          <figcaption>Immutable rendered source page {sourcePage.pageNumber}</figcaption>
        </figure>
      ) : null}

      <Card size="small" title={`Citations (${citations.length})`}>
        {citations.length ? (
          <List
            size="small"
            dataSource={citations}
            renderItem={(citation, index) => (
              <List.Item>
                <Space direction="vertical" size={2}>
                  <Text strong>Page {extractedValue(citation.pageNumber) ?? "—"}</Text>
                  <Text>{extractedValue(citation.sourceText) ?? extractedValue(citation.sourceUrl) ?? "Citation recorded"}</Text>
                  <Text type="secondary" copyable={typeof citation.sourcePageId === "string" ? { text: citation.sourcePageId } : false}>
                    {typeof citation.sourcePageId === "string" ? citation.sourcePageId : `Citation ${index + 1}`}
                  </Text>
                </Space>
              </List.Item>
            )}
          />
        ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No citation rows were recorded" />}
      </Card>
    </Space>
  );
}

function MappingPanel({ proposal, onSubmitted }: {
  proposal: ReviewProposal;
  onSubmitted: (result: CatalogSubmission) => void;
}) {
  const { message } = AntApp.useApp();
  const [visibility, setVisibility] = useState<Visibility>("MEMBERS");
  const [target, setTarget] = useState<CatalogSearchResult>();
  const [parent, setParent] = useState<CatalogSearchResult>();
  const [submitting, setSubmitting] = useState(false);
  const [receipt, setReceipt] = useState<CatalogSubmission>();
  const [pendingSelection, setPendingSelection] = useState<ReturnType<typeof buildCatalogSelection>>();
  const [submissionError, setSubmissionError] = useState<string>();
  const entityType = proposal.candidate.entityType;

  if (!supportedEntityType(entityType)) {
    return (
      <Alert
        type="warning"
        showIcon
        icon={<ShieldAlert size={18} />}
        message="Catalog v1 cannot represent this candidate"
        description={`The reviewed ${entityType} remains sealed locally; a versioned Catalog contract must be added before submission.`}
      />
    );
  }

  const rule = catalogMappingRule(entityType);
  const submit = () => {
    let selection: ReturnType<typeof buildCatalogSelection>;
    try {
      selection = buildCatalogSelection(entityType, {
        visibility,
        ...(target ? { target } : {}),
        ...(parent ? { parent } : {})
      });
    } catch (error) {
      void message.error(error instanceof Error ? error.message : "Catalog mapping is incomplete.");
      return;
    }
    setSubmissionError(undefined);
    setPendingSelection(selection);
  };
  const confirmSubmission = async () => {
    if (!pendingSelection || submitting) return;
    setSubmitting(true); setSubmissionError(undefined);
    try {
      const result = await ingestApi.submit(proposal.id, pendingSelection);
      setReceipt(result); setPendingSelection(undefined); onSubmitted(result);
      void message.success(result.replayed ? "Exact Catalog proposal replay confirmed." : "Catalog proposal submitted.");
    } catch (error) {
      setSubmissionError(error instanceof Error ? error.message : "Catalog submission failed.");
    } finally { setSubmitting(false); }
  };

  return (
    <Card title="Catalog mapping and submission" className="mapping-card">
      <Space direction="vertical" size="middle" className="full-width">
        <Alert
          type="info"
          showIcon
          message={target ? `Update ${target.name} at version ${target.version}` : "Create a new Catalog entity"}
          description="Leaving the update target empty creates a new entity. Every required hierarchy choice comes from the canonical Catalog search."
        />
        <div>
          <label className="field-label" htmlFor="catalog-visibility">Visibility *</label>
          <Select
            id="catalog-visibility"
            aria-label="Catalog visibility"
            value={visibility}
            onChange={setVisibility}
            options={[
              { value: "PRIVATE", label: "Private" },
              { value: "MEMBERS", label: "Members" },
              { value: "PUBLIC", label: "Public" }
            ]}
          />
        </div>
        <CatalogEntitySelect
          id="catalog-update-target"
          label={rule.targetLabel}
          entityKind={rule.targetEntityKind}
          {...(rule.targetPlaceKind ? { placeKinds: [rule.targetPlaceKind] } : {})}
          {...(target ? { selected: target } : {})}
          onChange={setTarget}
        />
        {rule.parentLabel ? (
          <CatalogEntitySelect
            id="catalog-parent"
            label={rule.parentLabel}
            entityKind="PLACE"
            placeKinds={rule.parentPlaceKinds}
            required={rule.parentRequired}
            {...(parent ? { selected: parent } : {})}
            onChange={setParent}
          />
        ) : null}
        <Button type="primary" icon={<Send size={16} />} loading={submitting} onClick={submit}>
          Submit immutable proposal
        </Button>
        {receipt ? (
          <Alert
            type="success"
            showIcon
            message={receipt.replayed ? "Exact replay confirmed" : "Proposal submitted"}
            description={(
              <Space direction="vertical" size={2}>
                <Text>RockDB state: {receipt.centralState}</Text>
                <Text copyable={{ text: receipt.centralProposalId }}>Proposal {receipt.centralProposalId}</Text>
                <Text copyable={{ text: receipt.envelopeSha256 }}>Envelope SHA-256 {receipt.envelopeSha256}</Text>
              </Space>
            )}
          />
        ) : null}
      </Space>
      <Modal open={Boolean(pendingSelection)} title="Seal and submit this Catalog proposal?" okText="Submit proposal"
        confirmLoading={submitting} okButtonProps={{ "aria-label": "Submit proposal" }} cancelButtonProps={{ disabled: submitting }} closable={!submitting} maskClosable={!submitting}
        onCancel={() => { if (!submitting) setPendingSelection(undefined); }} onOk={() => void confirmSubmission()}>
        <Paragraph>The selected hierarchy, visibility, reviewed facts, citations, and exact source evidence become immutable for replay.</Paragraph>
        {submissionError ? <Alert type="error" showIcon message={submissionError} /> : null}
      </Modal>
    </Card>
  );
}

function PersistedSubmissionReceipt({ proposal }: { proposal: ReviewProposal }) {
  const receipt = proposal.submissionReceipt;
  if (!receipt) return null;

  return (
    <Card title="Immutable Catalog submission receipt">
      <Alert
        type="success"
        showIcon
        message={receipt.centralCreated ? "Proposal submitted" : "Exact RockDB replay receipted"}
        description={(
          <Descriptions column={{ xs: 1, md: 2 }} size="small">
            <Descriptions.Item label="RockDB state at receipt">{receipt.centralState}</Descriptions.Item>
            <Descriptions.Item label="Submitted">{dateLabel(receipt.submittedAt)}</Descriptions.Item>
            <Descriptions.Item label="RockDB proposal">
              <Text copyable={{ text: receipt.centralProposalId }}>{receipt.centralProposalId}</Text>
            </Descriptions.Item>
            <Descriptions.Item label="Local snapshot">
              <Text copyable={{ text: receipt.snapshotId }}>{receipt.snapshotId}</Text>
            </Descriptions.Item>
            <Descriptions.Item label="Envelope SHA-256" span={2}>
              <Text copyable={{ text: receipt.envelopeSha256 }}>{receipt.envelopeSha256}</Text>
            </Descriptions.Item>
            <Descriptions.Item label="Receipt payload SHA-256" span={2}>
              <Text copyable={{ text: receipt.centralPayloadSha256 }}>{receipt.centralPayloadSha256}</Text>
            </Descriptions.Item>
          </Descriptions>
        )}
      />
    </Card>
  );
}

function ProposalDetail({
  proposal,
  reload,
  onFinalized,
  canSubmit
}: {
  proposal: ReviewProposal;
  reload: () => Promise<void>;
  onFinalized: (result: FinalStampMutation) => void;
  canSubmit: boolean;
}) {
  const { message, modal } = AntApp.useApp();
  const [refusalOpen, setRefusalOpen] = useState(false);
  const [refusalAction, setRefusalAction] = useState<"abort" | "send_back_to_campaign">("send_back_to_campaign");
  const [refusalPrompt, setRefusalPrompt] = useState("");
  const [working, setWorking] = useState(false);
  const outcome = proposedOutcome(proposal);

  const finalize = async (body: {
    action: "approve" | "refuse";
    refusalAction?: "abort" | "send_back_to_campaign";
    refusalPrompt?: string;
  }) => {
    setWorking(true);
    try {
      const result = await ingestApi.finalize(proposal.id, body);
      setRefusalOpen(false);
      void message.success(body.action === "approve" ? "Final stamp recorded." : "Proposal refused.");
      onFinalized(result);
    } catch (error) {
      void message.error(error instanceof Error ? error.message : "Final stamp failed.");
    } finally {
      setWorking(false);
    }
  };

  const approve = () => modal.confirm({
    title: `${outcome.action}?`,
    content: `${outcome.confirmation} Confirm that it matches the visible source evidence and citations. This action is immutable.`,
    okText: outcome.action,
    okButtonProps: { danger: outcome.danger },
    icon: <CheckCircle2 size={20} />,
    onOk: () => finalize({ action: "approve" })
  });

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <div className="detail-heading">
        <div>
          <Space wrap>
            <Tag color={statusColor(proposal.status)}>{proposal.status.toUpperCase()}</Tag>
            <Tag>{proposal.candidate.entityType}</Tag>
            <Tag color={proposal.riskClass === "high" ? "red" : proposal.riskClass === "medium" ? "gold" : "green"}>
              {proposal.riskClass} risk
            </Tag>
          </Space>
          <Title level={2}>{candidateName(proposal)}</Title>
          <Text type="secondary" copyable={{ text: proposal.id }}>Final-stamp proposal {proposal.id}</Text>
        </div>
      </div>

      <Card size="small" title="Codex review recommendation">
        <Descriptions column={{ xs: 1, md: 2 }} size="small">
          <Descriptions.Item label="Requested decision">{proposal.requestedDecision}</Descriptions.Item>
          <Descriptions.Item label="Citations checked">{proposal.checkedCitations ? "Yes" : "No"}</Descriptions.Item>
          <Descriptions.Item label="Codex proposer">{proposal.reviewerName}</Descriptions.Item>
          <Descriptions.Item label="Created">{dateLabel(proposal.createdAt)}</Descriptions.Item>
          {proposal.finalizedAt ? <Descriptions.Item label="Final Stamp recorded">{dateLabel(proposal.finalizedAt)}</Descriptions.Item> : null}
        </Descriptions>
        <Paragraph>{proposal.rationale}</Paragraph>
      </Card>

      <CandidateEvidence proposal={proposal} />

      {proposal.status === "proposed" ? (
        <Card title="Final human stamp">
          <Space wrap>
            <Button
              type={outcome.danger ? "default" : "primary"}
              danger={outcome.danger}
              icon={<CheckCircle2 size={16} />}
              loading={working}
              onClick={approve}
            >
              {outcome.action}
            </Button>
            <Button danger icon={<X size={16} />} disabled={working} onClick={() => setRefusalOpen(true)}>
              Refuse or return
            </Button>
          </Space>
        </Card>
      ) : null}

      {proposal.status === "applied" && proposal.submissionReceipt ? (
        <PersistedSubmissionReceipt proposal={proposal} />
      ) : null}

      {proposal.status === "applied" && !proposal.submissionReceipt && canSubmit && ["approved", "edited"].includes(proposal.appliedDecision ?? "") ? (
        <MappingPanel key={proposal.id} proposal={proposal} onSubmitted={() => { void reload(); }} />
      ) : null}

      {proposal.status === "applied" && !proposal.submissionReceipt && !canSubmit && ["approved", "edited"].includes(proposal.appliedDecision ?? "") ? (
        <Alert type="info" showIcon message="Final Stamp recorded" description="A Platform submission grant is required to map and submit this sealed proposal to RockDB." />
      ) : null}

      {proposal.status === "applied" && !["approved", "edited"].includes(proposal.appliedDecision ?? "") ? (
        <Alert
          type="info"
          showIcon
          message={`Final decision: ${(proposal.appliedDecision ?? "not publishable").replaceAll("_", " ")}`}
          description="This final-stamped outcome does not create a Catalog proposal. Return to the source workflow if more evidence is required."
        />
      ) : null}

      {proposal.status === "blocked" || proposal.status === "refused" ? (
        <Alert
          type={proposal.status === "blocked" ? "warning" : "error"}
          showIcon
          message={`This proposal is ${proposal.status}`}
          description={proposal.refusalPrompt ?? "Review the source or campaign before creating another proposal."}
        />
      ) : null}

      <Modal
        open={refusalOpen}
        title="Refuse the Codex proposal"
        okText="Record refusal"
        okButtonProps={{ danger: true, loading: working }}
        onCancel={() => setRefusalOpen(false)}
        onOk={() => void finalize({
          action: "refuse",
          refusalAction,
          ...(refusalPrompt.trim() ? { refusalPrompt: refusalPrompt.trim() } : {})
        })}
      >
        <Space direction="vertical" size="middle" className="full-width">
          <div>
            <label htmlFor="refusal-action" className="field-label">Next action *</label>
            <Select
              id="refusal-action"
              aria-label="Refusal next action"
              value={refusalAction}
              onChange={setRefusalAction}
              options={[
                { value: "send_back_to_campaign", label: "Return to campaign for more context" },
                { value: "abort", label: "Reject the candidate" }
              ]}
            />
          </div>
          <div>
            <label htmlFor="refusal-prompt" className="field-label">Reviewer guidance</label>
            <TextArea
              id="refusal-prompt"
              aria-label="Reviewer guidance"
              maxLength={4000}
              rows={5}
              value={refusalPrompt}
              onChange={(event) => setRefusalPrompt(event.target.value)}
            />
          </div>
        </Space>
      </Modal>
    </Space>
  );
}

function ReviewWorkspace({ canReview, canSubmit, sourceDocumentId, sourceId, mode, proposalId, onSelect, onFinalized }: {
  canReview: boolean; canSubmit: boolean; sourceDocumentId?: string; sourceId?: string; mode?: "stamp" | "submit";
  proposalId?: string; onSelect?: (id?: string) => void; onFinalized?: (result: FinalStampMutation) => void;
}) {
  const { message } = AntApp.useApp();
  const [status, setStatus] = useState<ProposalStatus>(proposalId ? "all" : mode === "submit" ? "applied" : "proposed");
  const [queryDraft, setQueryDraft] = useState(proposalId ?? "");
  const [query, setQuery] = useState(proposalId ?? "");
  const [page, setPage] = useState(1);
  const [proposals, setProposals] = useState<ReviewProposal[]>([]);
  const [total, setTotal] = useState(0);
  const [selectedId, setSelectedId] = useState<string | undefined>(proposalId);
  const [loading, setLoading] = useState(true);
  const generation = useRef(0);
  const previousProposalId = useRef(proposalId);
  const pageSize = 20;

  useEffect(() => {
    if (proposalId) { setPage(1); setStatus("all"); setQuery(proposalId); setQueryDraft(proposalId); setSelectedId(proposalId); }
    else if (previousProposalId.current) {
      const previous = previousProposalId.current;
      setPage(1); setSelectedId(undefined);
      setStatus(mode === "submit" ? "applied" : "proposed");
      setQuery((current) => current === previous ? "" : current);
      setQueryDraft((current) => current === previous ? "" : current);
    }
    previousProposalId.current = proposalId;
  }, [proposalId, mode]);

  const reload = useCallback(async () => {
    const requestGeneration = ++generation.current;
    if (!canReview) {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const result = await ingestApi.proposals({
        status,
        query,
        ...(sourceId ? { sourceId } : {}),
        ...(sourceDocumentId && !proposalId ? { sourceDocumentId } : {}),
        limit: pageSize,
        offset: (page - 1) * pageSize
      });
      if (requestGeneration !== generation.current) return;
      setProposals(result.proposals);
      setTotal(result.pagination.total);
      setSelectedId((current) => (
        current && result.proposals.some((proposal) => proposal.id === current)
          ? current
          : result.proposals[0]?.id
      ));
    } catch (error) {
      if (requestGeneration !== generation.current) return;
      void message.error(error instanceof Error ? error.message : "Review queue failed to load.");
      setProposals([]);
      setTotal(0);
      setSelectedId(undefined);
    } finally {
      if (requestGeneration === generation.current) setLoading(false);
    }
  }, [canReview, message, page, query, status, sourceDocumentId, sourceId, proposalId]);

  useEffect(() => { void reload(); return () => { generation.current += 1; }; }, [reload]);
  const selected = useMemo(
    () => proposals.find((proposal) => proposal.id === selectedId),
    [proposals, selectedId]
  );
  const handleFinalized = useCallback((result: FinalStampMutation) => {
    const nextStatus: ProposalStatus = result.action === "approve" ? result.result.status : "refused";
    setPage(1);
    setStatus(nextStatus);
    // Pin the just-stamped proposal while the next-state queue loads so the
    // human can continue directly to Catalog mapping or inspect a block.
    setQueryDraft(result.proposalId);
    setQuery(result.proposalId);
    setSelectedId(result.proposalId);
    onFinalized?.(result);
  }, [onFinalized]);

  return (
    <>
      <div className="page-heading">
        <div><Text className="eyebrow">{mode === "submit" ? "CATALOG SUBMISSION" : "HUMAN DECISION"}</Text><Title level={2}>{mode === "submit" ? "Submit reviewed facts and inspect receipts" : "Review and Final Stamp"}</Title><Text type="secondary">{mode === "submit" ? "Choose the Catalog destination for approved facts. Every successful submission retains its receipt here." : "Check the Codex proposal against its citations before recording the final decision."}</Text></div>
        <Eye size={28} />
      </div>
      {!canReview ? <Alert type="warning" showIcon message="A Platform review grant is required." /> : <>
        <Card className="queue-toolbar">
          <div className="toolbar-grid">
            <SearchInput
              aria-label="Search review proposals"
              allowClear
              prefix={<Search size={16} />}
              placeholder="Search name, source, entity type, or ID"
              value={queryDraft}
              onChange={(event) => setQueryDraft(event.target.value)}
              onSearch={(value) => { setPage(1); setQuery(value.trim()); onSelect?.(); }}
            />
            <Select
              aria-label="Proposal status filter"
              value={status}
              onChange={(value: ProposalStatus) => { setPage(1); setStatus(value); }}
              options={[
                { value: "proposed", label: "Awaiting final stamp" },
                { value: "applied", label: "Final-stamped decisions and receipts" },
                { value: "blocked", label: "Blocked" },
                { value: "refused", label: "Refused" },
                { value: "all", label: "All proposals" }
              ]}
            />
            <Button aria-label="Refresh review queue" icon={<RefreshCw size={16} />} onClick={() => void reload()}>
              Refresh
            </Button>
          </div>
          {proposalId ? <Button type="link" onClick={() => { setQuery(""); setQueryDraft(""); setPage(1); onSelect?.(); }}>Show all proposals for this source</Button> : null}
        </Card>

        {selected && sourceDocumentId && selected.candidate.sourceDocumentId !== sourceDocumentId ? <Alert type="info" showIcon message="This proposal belongs to an earlier source snapshot" description="Its original citations, Final Stamp, and submission receipt remain available here." /> : null}
        <div className="workbench">
          <Card className="proposal-queue" title={`Review queue (${total})`}>
            <Spin spinning={loading}>
              {proposals.length ? (
                <List
                  dataSource={proposals}
                  renderItem={(proposal) => (
                    <List.Item>
                      <button
                        type="button"
                        className={`proposal-row${proposal.id === selectedId ? " selected" : ""}`}
                        aria-label={`Inspect ${candidateName(proposal)}`}
                        onClick={() => { setSelectedId(proposal.id); onSelect?.(proposal.id); }}
                      >
                        <Space direction="vertical" size={4} className="full-width">
                          <Space wrap>
                            <Eye size={15} />
                            <Text strong>{candidateName(proposal)}</Text>
                          </Space>
                          <Space wrap>
                            <Tag color={statusColor(proposal.status)}>{proposal.status}</Tag>
                            <Tag>{proposal.candidate.entityType}</Tag>
                          </Space>
                          <Text type="secondary" ellipsis>{proposal.candidate.sourceDocument.originalFilename}</Text>
                        </Space>
                      </button>
                    </List.Item>
                  )}
                />
              ) : <Empty description={loading ? "Loading proposals" : mode === "submit" ? "No final-stamped decisions match this filter. Complete Codex and human review first." : "No Codex proposals match this filter. Check extraction and Codex progress for this source."} />}
            </Spin>
            {total > pageSize ? (
              <Pagination
                current={page}
                pageSize={pageSize}
                total={total}
                showSizeChanger={false}
                onChange={setPage}
              />
            ) : null}
          </Card>

          <Card className="proposal-detail">
            {selected
              ? <ProposalDetail proposal={selected} reload={reload} onFinalized={handleFinalized} canSubmit={canSubmit} />
              : <Empty description="Select a proposal to inspect its evidence" />}
          </Card>
        </div>
      </>}
    </>
  );
}

type WorkspaceView = "dashboard" | "sources" | "review" | "operations" | "inbox" | "runs" | "parsers" | "submissions";

function Workspace({ session, access }: { session: Session; access: WorkspaceAccess }) {
  const { message } = AntApp.useApp();
  const legacy = new URLSearchParams(window.location.search).get("legacy") === "1";
  const [location, navigate] = useWorkspaceNavigation(legacy ? (access.operate ? "dashboard" : "review") : "inbox");
  const view = location.view;
  const setView = (next: WorkspaceView) => navigate({ view: next });
  const [codexWarning, setCodexWarning] = useState<string>();

  useEffect(() => {
    if (!access.operate) return;
    void ingestApi.codexRuntime().then((runtime) => {
      setCodexWarning(runtime.auth.status === "ready" ? undefined : runtime.auth.errorCode ?? "Codex subscription authentication is not ready.");
    }).catch(() => setCodexWarning("Codex readiness could not be checked."));
  }, [access.operate]);

  const logout = async () => {
    try {
      await ingestApi.logout();
    } catch (error) {
      void message.error(error instanceof Error ? error.message : "Logout failed.");
    }
  };

  const navigation: Array<{ key: WorkspaceView; label: string; icon: ReactNode; visible: boolean }> = legacy ? [
    { key: "dashboard", label: "Dashboard", icon: <BarChart3 size={16} />, visible: access.operate },
    { key: "sources", label: "Sources", icon: <Database size={16} />, visible: access.operate },
    { key: "review", label: "Review", icon: <Eye size={16} />, visible: access.review },
    { key: "operations", label: "Operations", icon: <Wrench size={16} />, visible: access.operate }
  ] : [
    {key:"inbox",label:"Inbox",icon:<Eye size={16}/>,visible:true},
    {key:"runs",label:"Runs",icon:<BarChart3 size={16}/>,visible:access.operate||access.configure},
    {key:"parsers",label:"Parsers",icon:<Wrench size={16}/>,visible:access.operate},
    {key:"submissions",label:"Submissions",icon:<Send size={16}/>,visible:access.submit}
  ];

  return (
    <Layout className="app-shell">
      <Header className="app-header">
        <div className="brand-lockup">
          <Text className="eyebrow">TOPOMARE</Text>
          <Title level={3}>Rockingest</Title>
        </div>
        <nav className="workspace-nav" aria-label="Rockingest workspace">
          {navigation.filter((item) => item.visible).map((item) => (
            <Button key={item.key} type={view === item.key ? "primary" : "text"} icon={item.icon} onClick={() => setView(item.key)}>{item.label}</Button>
          ))}
        </nav>
        <Space wrap className="session-actions">
          <Text className="signed-in-user">{session.user.displayName}</Text>
          <Button icon={<Home size={16} />} href="/api/v1/auth/hub">{authCopy().hub}</Button>
          <Button icon={<LogOut size={16} />} onClick={() => void logout()}>{authCopy().logout}</Button>
        </Space>
      </Header>
      {codexWarning && (view === "runs" || view === "operations") ? (
        <Alert
          banner
          type="warning"
          showIcon
          message="Codex review needs attention"
          description={`${codexWarning} An operator must restore the subscription runtime. Capture can continue; candidates need a Codex proposal before Final Stamp and submission.`}
        />
      ) : null}
      <Content className="workspace-content">
        {view === "inbox" ? <Inbox access={access} onOpen={id=>navigate({view:"source",sourceId:id,stage:"evidence"})}/> : null}
        {view === "runs" && (access.operate||access.configure) ? <Space direction="vertical" className="full-width"><CaptureBatches/><Sources onOpenSource={id=>navigate({view:"source",sourceId:id,stage:"evidence"})}/><Operations canConfigure={access.configure} area="runs"/></Space> : null}
        {view === "parsers" && access.operate ? <Operations canConfigure={access.configure} area="parsers"/> : null}
        {view === "submissions" && access.submit ? <Submissions/> : null}
        {location.view === "source" && !legacy ? <DocumentWorkspace id={location.documentId??location.sourceId} access={access}/> : null}
        {view === "dashboard" && access.operate ? <Dashboard onNavigate={setView} onOpenSource={(source) => navigate({ view: "source", sourceId: source.sourceId, stage: nextSourceStage(source.nextAction, source) })} /> : null}
        {view === "sources" && access.operate ? <Sources onOpenSource={(sourceId) => navigate({ view: "source", sourceId, stage: "intake" })} /> : null}
        {location.view === "source" && legacy && (access.operate || access.review) ? <SourceJourney key={location.sourceId} sourceId={location.sourceId} stage={location.stage} {...(location.documentId ? { documentId: location.documentId } : {})} {...(location.itemId ? { itemId: location.itemId } : {})} {...(location.subjectId ? { subjectId: location.subjectId } : {})} access={access} navigate={navigate}
          renderReview={(documentId, stage) => <ReviewWorkspace key={`${documentId}:${stage}`} canReview={access.review} canSubmit={access.submit} sourceDocumentId={documentId} sourceId={location.sourceId} mode={stage}
            {...(location.itemId ? { proposalId: location.itemId } : {})}
            onSelect={(itemId) => navigate({ view: "source", sourceId: location.sourceId, documentId, stage, ...(itemId ? { itemId } : {}) })}
            onFinalized={(result) => navigate({ view: "source", sourceId: location.sourceId, documentId,
              stage: result.action === "approve" && result.result.status === "applied" && ["approved", "edited"].includes(result.result.appliedDecision ?? "") ? "submit" : "stamp", itemId: result.proposalId })} />} /> : null}
        {view === "review" && access.review ? <Space direction="vertical" size="large" className="full-width"><SourceQueue canOperate={access.operate} onOpen={(source) => navigate({ view: "source", sourceId: source.sourceId, stage: nextSourceStage(source.nextAction, source) })} /><Collapse items={[{ key: "tools", label: "Review tools across sources", children: <Tabs items={[
          { key: "reconciliation", label: "Source reconciliation", children: <ReconciliationWorkspace canOperate={access.operate} canSubmit={access.submit} /> },
          { key: "evidence", label: "Source evidence", children: <EvidenceWorkspace canOperate={access.operate} canSubmit={access.submit} /> },
          { key: "editions", label: "Source editions and priorities", children: <SourceEditions canConfigure={access.configure} /> },
          { key: "candidates", label: "Candidate proposals", children: <ReviewWorkspace canReview={access.review} canSubmit={access.submit} /> }
        ]} /> }]} /></Space> : null}
        {location.view === "operations" && access.operate ? <>{location.sourceId ? <Button type="link" onClick={() => navigate({ view: "source", sourceId: location.sourceId!, stage: "codex" })}>Return to source workflow</Button> : null}<Operations canConfigure={access.configure} /></> : null}
        {((view === "review" && !access.review) || (["dashboard", "sources", "operations"].includes(view) && !access.operate)) ? <Alert type="warning" message="Your Platform grants do not include this workspace action." /> : null}
      </Content>
    </Layout>
  );
}

function SessionBoundary() {
  const generation = useRef(0);
  const stopped = useRef(false);
  const [session, setSession] = useState<Session>();
  const [access, setAccess] = useState<WorkspaceAccess>({ review: false, operate: false, submit: false, configure: false });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>();

  const load = useCallback(() => {
    if (stopped.current) return;
    const attempt = ++generation.current;
    void ingestApi.session()
      .then(async (value) => {
        const [review, operation, submission, configuration] = await Promise.allSettled([
          ingestApi.reviewAuthorization(),
          ingestApi.operationAuthorization(),
          ingestApi.submissionAuthorization(),
          ingestApi.configurationAuthorization()
        ]);
        const projections = [review, operation, submission, configuration];
        for (const authorization of projections) {
          if (authorization.status === "fulfilled" && authorization.value.topomareUserId !== value.user.id) {
            throw new ApiError(502, "identity_projection_mismatch", "Topomare returned inconsistent session identities.");
          }
          if (authorization.status === "rejected" && (!(authorization.reason instanceof ApiError) || authorization.reason.status !== 403)) {
            throw authorization.reason;
          }
        }
        const nextAccess: WorkspaceAccess = {
          review: review.status === "fulfilled",
          operate: operation.status === "fulfilled",
          submit: submission.status === "fulfilled",
          configure: configuration.status === "fulfilled"
        };
        if (!Object.values(nextAccess).some(Boolean)) {
          throw new ApiError(403, "application_access_denied", "This account has no Rockingest workspace grant.");
        }
        if (attempt !== generation.current) return;
        resetLoginAttempt();
        setAccess(nextAccess);
        setSession(value);
        setError(undefined);
      })
      .catch((reason: unknown) => {
        if (attempt !== generation.current) return;
        setSession(undefined);
        if (reason instanceof ApiError && reason.status === 401) {
          if (reason.code === 'session_signed_out') {
            stopped.current = true;
            setError(authCopy().signedOut);
          } else if (!autoSignIn('/api')) setError(authCopy().loop);
        } else setError(reason instanceof Error ? reason.message : authCopy().failed);
      })
      .finally(() => { if (attempt === generation.current) setLoading(false); });
  }, []);

  useEffect(() => {
    const visible = () => { if (document.visibilityState === 'visible') load(); };
    const signedOut = () => {
      stopped.current = true;
      ++generation.current;
      setSession(undefined);
      setLoading(false);
      setError(authCopy().signedOut);
    };
    load();
    window.addEventListener('focus', load);
    window.addEventListener('pageshow', load);
    document.addEventListener('visibilitychange', visible);
    window.addEventListener(AUTH_INVALID_EVENT, load);
    window.addEventListener(SIGNED_OUT_EVENT, signedOut);
    return () => {
      ++generation.current;
      window.removeEventListener('focus', load);
      window.removeEventListener('pageshow', load);
      document.removeEventListener('visibilitychange', visible);
      window.removeEventListener(AUTH_INVALID_EVENT, load);
      window.removeEventListener(SIGNED_OUT_EVENT, signedOut);
    };
  }, [load]);

  if (loading) {
    return (
      <Layout className="app-shell shell-loading">
        <Header className="app-header"><div><Text className="eyebrow">TOPOMARE</Text><Title level={3}>Rockingest</Title></div><Spin /></Header>
        <Content className="workspace-content">
<Card><Spin size="large" tip="Checking the exact Platform session and workspace grants" /><div className="loading-lines" /></Card></Content>
      </Layout>
    );
  }
  if (!session) {
    return (
      <div className="session-screen">
        <Card className="session-card">
          <Text className="eyebrow">TOPOMARE</Text>
          <Title level={2}>Rockingest workspace</Title>
          {error ? <Alert type="error" showIcon message={error} /> : <Spin />}
          {error === authCopy().signedOut || error === authCopy().loop ? <Button type="primary" size="large" icon={<LogIn size={18} />} onClick={beginLogin}>
            {authCopy().login}
          </Button> : null}
        </Card>
      </div>
    );
  }
  return <Workspace session={session} access={access} />;
}

class WorkspaceErrorBoundary extends Component<{ children: ReactNode }, { error?: Error }> {
  state: { error?: Error } = {};

  static getDerivedStateFromError(error: Error) { return { error }; }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Rockingest workspace render failure", error, info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="session-screen">
        <Card className="session-card">
          <Alert type="error" showIcon message="The workspace could not render" description={this.state.error.message} />
          <Button type="primary" onClick={() => window.location.reload()}>Reload workspace</Button>
        </Card>
      </div>
    );
  }
}

export function App() {
  return (
    <ConfigProvider theme={{
      token: {
        colorPrimary: "#156f63",
        borderRadius: 10,
        colorBgLayout: "#f4f1e9",
        fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif"
      }
    }}>
      <AntApp>
        <WorkspaceErrorBoundary><SessionBoundary /></WorkspaceErrorBoundary>
      </AntApp>
    </ConfigProvider>
  );
}
