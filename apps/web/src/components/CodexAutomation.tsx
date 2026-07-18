import { Button, Card, Descriptions, Empty, Input, InputNumber, List, Select, Space, Tag, Typography, Upload as AntUpload, message } from "antd";
import { Download, GitBranch, RefreshCw, ShieldCheck, Upload } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  fetchAutoPatchRunsPage,
  fetchCodexAcceptanceCriteriaContexts,
  fetchCodexCandidateDecisionProposalsPage,
  fetchCodexCandidateReviewContexts,
  finalizeCodexCandidateDecisionProposal,
  importCodexAcceptanceCriteriaProposals,
  importCodexCandidateDecisions,
  type AutoPatchRun,
  type CodexCandidateDecisionProposal,
  type CodexImportSummary
} from "../api/client";
import { DiagnosticJsonCollapse, FactDescriptions, StatusSummary, WorkbenchSection, statusTone } from "./Workbench";

const candidateStateOptions = [
  { label: "Pending", value: "pending" },
  { label: "Needs context", value: "needs_more_context" },
  { label: "All", value: "all" }
];

const { Text } = Typography;
const codexListPageSize = 25;

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

const candidateTypeOptions = [
  { label: "All types", value: "all" },
  { label: "Areas", value: "area" },
  { label: "Crags", value: "crag" },
  { label: "Sectors", value: "sector" },
  { label: "Walls", value: "wall" },
  { label: "Sport routes", value: "sport_route" },
  { label: "Boulders", value: "boulder_problem" },
  { label: "Multipitch", value: "multipitch_route" },
  { label: "Pitches", value: "pitch" },
  { label: "Approaches", value: "approach" },
  { label: "Parking", value: "parking" },
  { label: "Access", value: "access_note" },
  { label: "Hazards", value: "hazard_note" },
  { label: "Topo images", value: "topo_image" }
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function downloadJson(filename: string, payload: unknown): void {
  const blob = new Blob([`${JSON.stringify(payload, null, 2)}\n`], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function readJsonFile(file: File): Promise<unknown> {
  return JSON.parse(await file.text()) as unknown;
}

function resultCounts(result: CodexImportSummary | null): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const item of result?.results ?? []) {
    counts[item.status] = (counts[item.status] ?? 0) + 1;
  }
  return counts;
}

function resultSummary(result: CodexImportSummary | null): JSX.Element | null {
  if (!result) {
    return null;
  }
  const counts = resultCounts(result);
  return (
    <Space wrap>
      {Object.entries(counts).map(([status, count]) => (
        <Tag key={status} color={status === "applied" ? "green" : status === "blocked" ? "gold" : status === "failed" ? "red" : "default"}>
          {status}: {count}
        </Tag>
      ))}
    </Space>
  );
}

function codexPatchContext(run: AutoPatchRun): Record<string, unknown> | null {
  if (!isRecord(run.verificationReport)) {
    return null;
  }
  const context = run.verificationReport.codexLocalPatch;
  return isRecord(context) ? context : null;
}

function patchRunLabel(run: AutoPatchRun): string {
  return `${run.clusterId.slice(0, 8)} / ${run.branchName}`;
}

function displayValue(value: unknown): string {
  if (value === undefined || value === null || value === "") {
    return "none";
  }
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value.map((item) => displayValue(item)).join(", ");
  }
  return JSON.stringify(value);
}

function proposalPayloadFacts(proposal: CodexCandidateDecisionProposal): Array<{ label: string; value: string }> {
  const payload = isRecord(proposal.editedPayload) ? proposal.editedPayload : isRecord(proposal.candidate.rawPayload) ? proposal.candidate.rawPayload : {};
  const keys = ["entityType", "name", "displayName", "grade", "length", "status", "description", "text", "sourceLabel"];
  const facts = keys
    .filter((key) => payload[key] !== undefined && payload[key] !== null && payload[key] !== "")
    .slice(0, 8)
    .map((key) => ({ label: key, value: displayValue(payload[key]) }));
  return facts.length ? facts : [{ label: "Payload", value: proposal.candidate.displayName ?? "Unnamed candidate" }];
}

function safetyReportReasons(value: unknown): string[] {
  if (!isRecord(value)) {
    return [];
  }
  const reasons = value.blockReasons;
  return Array.isArray(reasons) ? reasons.filter((reason): reason is string => typeof reason === "string") : [];
}

export function CodexAutomation(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [candidateState, setCandidateState] = useState("pending");
  const [candidateType, setCandidateType] = useState("all");
  const [candidateLimit, setCandidateLimit] = useState(50);
  const [candidateBusy, setCandidateBusy] = useState<"export" | "import" | null>(null);
  const [candidateResult, setCandidateResult] = useState<CodexImportSummary | null>(null);
  const [proposals, setProposals] = useState<CodexCandidateDecisionProposal[]>([]);
  const [proposalPage, setProposalPage] = useState<PageState>({ current: 1, pageSize: codexListPageSize, total: 0 });
  const [proposalLoading, setProposalLoading] = useState(false);
  const [reviewerName, setReviewerName] = useState("Local reviewer");
  const [reviewerEmail, setReviewerEmail] = useState("");
  const [refusalActions, setRefusalActions] = useState<Record<string, "abort" | "send_back_to_campaign">>({});
  const [refusalPrompts, setRefusalPrompts] = useState<Record<string, string>>({});
  const [finalizingProposalId, setFinalizingProposalId] = useState<string | null>(null);

  const [campaignId, setCampaignId] = useState("");
  const [criteriaLimit, setCriteriaLimit] = useState(25);
  const [criteriaBusy, setCriteriaBusy] = useState<"export" | "import" | null>(null);
  const [criteriaResult, setCriteriaResult] = useState<CodexImportSummary | null>(null);

  const [patchRuns, setPatchRuns] = useState<AutoPatchRun[]>([]);
  const [patchPage, setPatchPage] = useState<PageState>({ current: 1, pageSize: codexListPageSize, total: 0 });
  const [patchLoading, setPatchLoading] = useState(false);

  const refreshPatchRuns = useCallback(async () => {
    setPatchLoading(true);
    try {
      const result = await fetchAutoPatchRunsPage({
        status: "patch_required",
        limit: patchPage.pageSize,
        offset: (patchPage.current - 1) * patchPage.pageSize
      });
      setPatchRuns(result.runs);
      setPatchPage((current) => ({ ...current, total: result.pagination.total }));
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load parser patch contexts");
    } finally {
      setPatchLoading(false);
    }
  }, [patchPage.current, patchPage.pageSize]);

  const refreshProposals = useCallback(async () => {
    setProposalLoading(true);
    try {
      const result = await fetchCodexCandidateDecisionProposalsPage({
        status: "proposed",
        limit: proposalPage.pageSize,
        offset: (proposalPage.current - 1) * proposalPage.pageSize
      });
      setProposals(result.proposals);
      setProposalPage((current) => ({ ...current, total: result.pagination.total }));
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load Codex candidate proposals");
    } finally {
      setProposalLoading(false);
    }
  }, [proposalPage.current, proposalPage.pageSize]);

  useEffect(() => {
    if (active) {
      void refreshPatchRuns();
      void refreshProposals();
    }
  }, [active, refreshPatchRuns, refreshProposals]);

  const patchContextCount = useMemo(
    () => patchRuns.filter((run) => codexPatchContext(run) !== null).length,
    [patchRuns]
  );

  const exportCandidates = async () => {
    setCandidateBusy("export");
    try {
      const payload = await fetchCodexCandidateReviewContexts({
        state: candidateState,
        ...(candidateType === "all" ? {} : { type: candidateType }),
        limit: candidateLimit
      });
      downloadJson("codex-candidate-review-contexts.json", payload);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not export candidate contexts");
    } finally {
      setCandidateBusy(null);
    }
  };

  const importCandidates = async (file: File) => {
    setCandidateBusy("import");
    try {
      const result = await importCodexCandidateDecisions(await readJsonFile(file));
      setCandidateResult(result);
      message.success("Candidate decisions imported");
      await refreshProposals();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not import candidate decisions");
    } finally {
      setCandidateBusy(null);
    }
  };

  const exportCriteria = async () => {
    setCriteriaBusy("export");
    try {
      const payload = await fetchCodexAcceptanceCriteriaContexts({
        ...(campaignId.trim() ? { campaignId: campaignId.trim() } : {}),
        limit: criteriaLimit
      });
      downloadJson("codex-acceptance-criteria-contexts.json", payload);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not export acceptance criteria contexts");
    } finally {
      setCriteriaBusy(null);
    }
  };

  const importCriteria = async (file: File) => {
    setCriteriaBusy("import");
    try {
      const result = await importCodexAcceptanceCriteriaProposals(await readJsonFile(file));
      setCriteriaResult(result);
      message.success("Acceptance criteria proposals imported");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not import acceptance criteria proposals");
    } finally {
      setCriteriaBusy(null);
    }
  };

  const finalizeProposal = async (proposal: CodexCandidateDecisionProposal, action: "approve" | "refuse") => {
    setFinalizingProposalId(proposal.id);
    try {
      await finalizeCodexCandidateDecisionProposal({
        proposalId: proposal.id,
        action,
        reviewerName,
        ...(reviewerEmail ? { reviewerEmail } : {}),
        ...(action === "refuse" ? {
          refusalAction: refusalActions[proposal.id] ?? "send_back_to_campaign",
          refusalPrompt: refusalPrompts[proposal.id] ?? ""
        } : {})
      });
      message.success(action === "approve" ? "Candidate inserted by Codex" : "Codex proposal refused");
      await refreshProposals();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not finalize Codex proposal");
    } finally {
      setFinalizingProposalId(null);
    }
  };

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card
        className="document-card"
        title={<Space><ShieldCheck size={16} /> Final Stamp</Space>}
        extra={<Button icon={<RefreshCw size={16} />} onClick={() => void refreshProposals()} loading={proposalLoading}>Refresh</Button>}
      >
        <Space direction="vertical" size="middle" className="full-width">
          <Space wrap>
            <Input value={reviewerName} onChange={(event) => setReviewerName(event.target.value)} className="reviewer-input" />
            <Input value={reviewerEmail} onChange={(event) => setReviewerEmail(event.target.value)} placeholder="Reviewer email" className="reviewer-input" />
            <Tag>{proposalPage.total} pending</Tag>
          </Space>
          {proposals.length ? (
            <List
              loading={proposalLoading}
              dataSource={proposals}
              pagination={{
                current: proposalPage.current,
                pageSize: proposalPage.pageSize,
                total: proposalPage.total,
                showSizeChanger: true,
                pageSizeOptions: [10, 25, 50, 100],
                onChange: (page, pageSize) => {
                  setProposalPage({ current: page, pageSize, total: proposalPage.total });
                }
              }}
              renderItem={(proposal) => {
                const safetyReasons = safetyReportReasons(proposal.safetyReport);
                return (
                  <List.Item>
                    <Card size="small" className="candidate-card">
                      <Space direction="vertical" size="small" className="full-width">
                        <StatusSummary
                          title={proposal.candidate.displayName ?? "Unnamed candidate"}
                          status={proposal.appliedDecision}
                          tone={proposal.riskClass === "low" && !proposal.requiresHuman ? statusTone(proposal.status) : "danger"}
                          description={proposal.rationale}
                          facts={[
                            { label: "Source", value: proposal.candidate.sourceDocument.originalFilename },
                            { label: "Page", value: proposal.candidate.sourcePage?.pageNumber ?? "document" },
                            { label: "Entity", value: proposal.candidate.entityType },
                            { label: "Risk", value: <Tag color={proposal.riskClass === "low" ? "green" : "red"}>{proposal.riskClass}</Tag> },
                            { label: "Citations", value: proposal.checkedCitations ? "checked" : "not checked" },
                            { label: "Human review", value: proposal.requiresHuman ? "required" : "not required" }
                          ]}
                        />
                        {safetyReasons.length ? (
                          <Text type="danger">{safetyReasons.join("; ")}</Text>
                        ) : null}
                        <WorkbenchSection title="Candidate Preview" description="Structured fields proposed for final insertion.">
                          <FactDescriptions facts={proposalPayloadFacts(proposal)} columns={{ xs: 1, sm: 2, md: 3 }} />
                        </WorkbenchSection>
                        <DiagnosticJsonCollapse
                          value={{
                            proposalId: proposal.id,
                            proposedDecision: proposal.proposedDecision,
                            editedPayload: proposal.editedPayload,
                            rawPayload: proposal.candidate.rawPayload,
                            safetyReport: proposal.safetyReport
                          }}
                          label="Final-stamp diagnostics"
                        />
                        <Space wrap>
                          <Button
                            type="primary"
                            onClick={() => void finalizeProposal(proposal, "approve")}
                            loading={finalizingProposalId === proposal.id}
                          >
                            Approve insertion
                          </Button>
                          <Select
                            value={refusalActions[proposal.id] ?? "send_back_to_campaign"}
                            options={[
                              { label: "Send back to campaign", value: "send_back_to_campaign" },
                              { label: "Abort candidate", value: "abort" }
                            ]}
                            onChange={(value) => setRefusalActions((current) => ({ ...current, [proposal.id]: value }))}
                            className="filter-select"
                          />
                          <Input
                            value={refusalPrompts[proposal.id] ?? ""}
                            onChange={(event) => setRefusalPrompts((current) => ({ ...current, [proposal.id]: event.target.value }))}
                            placeholder="Prompt for Codex on next campaign pass"
                            className="search-input"
                          />
                          <Button danger onClick={() => void finalizeProposal(proposal, "refuse")} loading={finalizingProposalId === proposal.id}>
                            Refuse
                          </Button>
                        </Space>
                      </Space>
                    </Card>
                  </List.Item>
                );
              }}
            />
          ) : (
            <Empty description="No Codex candidate proposals awaiting final stamp" />
          )}
        </Space>
      </Card>

      <div className="codex-grid">
        <Card className="document-card" title={<Space><ShieldCheck size={16} /> Candidate Decisions</Space>}>
          <Space direction="vertical" size="middle" className="full-width">
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="State">{candidateState}</Descriptions.Item>
              <Descriptions.Item label="Type">{candidateType}</Descriptions.Item>
              <Descriptions.Item label="Limit">{candidateLimit}</Descriptions.Item>
            </Descriptions>
            <Space wrap>
              <Select value={candidateState} options={candidateStateOptions} onChange={setCandidateState} className="filter-select" />
              <Select value={candidateType} options={candidateTypeOptions} onChange={setCandidateType} className="filter-select" />
              <InputNumber value={candidateLimit} min={1} max={200} onChange={(value) => setCandidateLimit(typeof value === "number" ? value : 50)} />
              <Button icon={<Download size={16} />} onClick={() => void exportCandidates()} loading={candidateBusy === "export"}>
                Export
              </Button>
              <AntUpload
                accept="application/json,.json"
                showUploadList={false}
                beforeUpload={(file) => {
                  void importCandidates(file as File);
                  return false;
                }}
              >
                <Button icon={<Upload size={16} />} loading={candidateBusy === "import"}>
                  Import
                </Button>
              </AntUpload>
            </Space>
            {resultSummary(candidateResult)}
          </Space>
        </Card>

        <Card className="document-card" title={<Space><ShieldCheck size={16} /> Acceptance Criteria</Space>}>
          <Space direction="vertical" size="middle" className="full-width">
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="Campaign">{campaignId.trim() || "all"}</Descriptions.Item>
              <Descriptions.Item label="Limit">{criteriaLimit}</Descriptions.Item>
            </Descriptions>
            <Space wrap>
              <Input
                value={campaignId}
                onChange={(event) => setCampaignId(event.target.value)}
                placeholder="Campaign ID"
                className="search-input"
                allowClear
              />
              <InputNumber value={criteriaLimit} min={1} max={100} onChange={(value) => setCriteriaLimit(typeof value === "number" ? value : 25)} />
              <Button icon={<Download size={16} />} onClick={() => void exportCriteria()} loading={criteriaBusy === "export"}>
                Export
              </Button>
              <AntUpload
                accept="application/json,.json"
                showUploadList={false}
                beforeUpload={(file) => {
                  void importCriteria(file as File);
                  return false;
                }}
              >
                <Button icon={<Upload size={16} />} loading={criteriaBusy === "import"}>
                  Import
                </Button>
              </AntUpload>
            </Space>
            {resultSummary(criteriaResult)}
          </Space>
        </Card>
      </div>

      <Card
        className="document-card"
        title={<Space><GitBranch size={16} /> Parser Patch Contexts</Space>}
        extra={<Button icon={<RefreshCw size={16} />} onClick={() => void refreshPatchRuns()} loading={patchLoading}>Refresh</Button>}
      >
        <Descriptions size="small" column={{ xs: 1, sm: 3 }}>
          <Descriptions.Item label="Patch required">{patchPage.total}</Descriptions.Item>
          <Descriptions.Item label="Codex contexts">{patchContextCount}</Descriptions.Item>
          <Descriptions.Item label="Status">patch_required</Descriptions.Item>
        </Descriptions>
        {patchRuns.length ? (
          <List
            loading={patchLoading}
            dataSource={patchRuns}
            pagination={{
              current: patchPage.current,
              pageSize: patchPage.pageSize,
              total: patchPage.total,
              showSizeChanger: true,
              pageSizeOptions: [10, 25, 50, 100],
              onChange: (page, pageSize) => {
                setPatchPage({ current: page, pageSize, total: patchPage.total });
              }
            }}
            renderItem={(run) => {
              const context = codexPatchContext(run);
              return (
                <List.Item
                  actions={[
                    <Button
                      key="download"
                      icon={<Download size={16} />}
                      disabled={!context}
                      onClick={() => context ? downloadJson(`codex-parser-patch-${run.id}.json`, context) : undefined}
                    >
                      Export
                    </Button>
                  ]}
                >
                  <List.Item.Meta
                    title={<Space wrap><span>{patchRunLabel(run)}</span><Tag>{run.riskLevel}</Tag><Tag>{run.status}</Tag></Space>}
                    description={run.errorMessage ?? run.triggerReason}
                  />
                </List.Item>
              );
            }}
          />
        ) : (
          <Empty description="No patch-required parser runs" />
        )}
      </Card>
    </Space>
  );
}
