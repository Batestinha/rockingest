import { Alert, Button, Card, Collapse, Empty, Image, Input, List, Pagination, Select, Space, Tag, Typography, message } from "antd";
import { Check, RefreshCw, Search, ShieldAlert, ThumbsUp, Wrench, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  acceptRuntimeReviewFinding,
  apiUrl,
  fetchRuntimeReview,
  fetchRuntimeReviewsPage,
  rejectRuntimeReviewFinding,
  updateDeterministicFeedbackStatus,
  type RuntimeReviewCodexAction,
  type RuntimeReviewDetail,
  type RuntimeReviewFinding,
  type RuntimeReviewListItem,
  type RuntimeReviewPageCandidate
} from "../api/client";
import { AutoRefreshControl, useAutoRefresh } from "./AutoRefreshControl";
import { DiagnosticJsonCollapse, FactDescriptions, WorkbenchSection } from "./Workbench";

const { Text } = Typography;
const runtimeReviewAutoRefreshSeconds = 10;
const runtimeReviewPageSize = 25;

interface RefreshOptions {
  silent?: boolean;
}

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

const statusOptions = [
  { label: "Pending", value: "pending" },
  { label: "Reviewed", value: "reviewed" },
  { label: "Failed", value: "failed" },
  { label: "All", value: "all" }
];

function severityColor(severity: string): string {
  switch (severity) {
    case "high":
      return "red";
    case "medium":
      return "gold";
    default:
      return "blue";
  }
}

function statusColor(status: string): string {
  switch (status) {
    case "accepted":
    case "implemented":
    case "useful":
    case "reviewed":
      return "green";
    case "rejected":
    case "ignored":
    case "failed":
      return "red";
    default:
      return "default";
  }
}

function summaryItems(value: string[] | undefined): JSX.Element | null {
  if (!value?.length) {
    return null;
  }
  return (
    <Space wrap>
      {value.map((item) => (
        <Tag key={item}>{item}</Tag>
      ))}
    </Space>
  );
}

function reviewSearchText(review: RuntimeReviewListItem): string {
  return [
    review.id,
    review.status,
    review.provider,
    review.model,
    review.promptVersion,
    review.deterministicParserVersion,
    review.sourceDocument.originalFilename,
    review.sourceDocument.id,
    review.sourcePage?.pageNumber,
    review.summary.overallAssessment,
    ...(review.summary.didWell ?? []),
    ...(review.summary.likelyWrong ?? [])
  ]
    .filter((value) => value !== undefined && value !== null)
    .join(" ")
    .toLowerCase();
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
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).slice(0, 5);
    return entries.map(([key, item]) => `${key}: ${displayValue(item)}`).join("; ");
  }
  return String(value);
}

function safetySensitiveEntity(entityType: string): boolean {
  return entityType === "access_note" || entityType === "hazard_note";
}

function citationCount(value: unknown[]): number {
  return Array.isArray(value) ? value.length : 0;
}

function candidateLabel(candidate: RuntimeReviewPageCandidate): string {
  return candidate.displayName?.trim() || `${candidate.entityType} parser claim`;
}

function confidenceText(value: number | null | undefined): string {
  return typeof value === "number" ? `${Math.round(value * 100)}%` : "none";
}

function groupRuntimeReviews(reviews: RuntimeReviewListItem[]): Array<{
  document: RuntimeReviewListItem["sourceDocument"];
  reviews: RuntimeReviewListItem[];
}> {
  const groups = new Map<string, { document: RuntimeReviewListItem["sourceDocument"]; reviews: RuntimeReviewListItem[] }>();
  for (const review of reviews) {
    const group = groups.get(review.sourceDocument.id);
    if (group) {
      group.reviews.push(review);
    } else {
      groups.set(review.sourceDocument.id, { document: review.sourceDocument, reviews: [review] });
    }
  }
  return [...groups.values()];
}

function CandidateExtractionCard(props: { candidate: RuntimeReviewPageCandidate }): JSX.Element {
  const { candidate } = props;
  const safetySensitive = safetySensitiveEntity(candidate.entityType);
  return (
    <div className="review-finding">
      <Space direction="vertical" size="small" className="full-width">
        <Space wrap>
          {safetySensitive ? <Tag color="red" icon={<ShieldAlert size={13} />}>safety review</Tag> : null}
          <Tag>{candidate.entityType}</Tag>
          <Tag>{candidate.extractionSource}</Tag>
          <Tag color={statusColor(candidate.reviewState)}>{candidate.reviewState}</Tag>
          <Tag>{confidenceText(candidate.confidence)} confidence</Tag>
        </Space>
        <Text strong>{candidateLabel(candidate)}</Text>
        <FactDescriptions
          columns={{ xs: 1, sm: 2 }}
          facts={[
            { label: "Parser", value: candidate.parserVersion ?? "unknown" },
            { label: "Citations", value: citationCount(candidate.sourceCitations) },
            { label: "Candidate", value: candidate.id }
          ]}
        />
        <DiagnosticJsonCollapse
          value={{
            normalizedPayload: candidate.normalizedPayload,
            sourceCitations: candidate.sourceCitations
          }}
          label="Parser candidate diagnostics"
        />
      </Space>
    </div>
  );
}

function CodexActionCard(props: { action: RuntimeReviewCodexAction }): JSX.Element {
  const { action } = props;
  return (
    <div className="review-finding">
      <Space direction="vertical" size="small" className="full-width">
        <Space wrap>
          <Tag color={statusColor(action.status)}>{action.status}</Tag>
          <Tag>{action.requestedDecision} requested</Tag>
          <Tag color={statusColor(action.appliedDecision)}>{action.appliedDecision}</Tag>
          <Tag color={action.riskClass === "low" ? "green" : "red"}>{action.riskClass} risk</Tag>
          <Tag>{action.checkedCitations ? "citations checked" : "citations not checked"}</Tag>
          {action.requiresHuman ? <Tag color="red">human required</Tag> : null}
        </Space>
        <Text strong>{action.candidateDisplayName?.trim() || `${action.entityType} candidate`}</Text>
        <Text>{action.rationale}</Text>
        {action.refusalAction ? <Text type="secondary">Refusal: {action.refusalAction}</Text> : null}
        {action.refusalPrompt ? <Text type="secondary">{action.refusalPrompt}</Text> : null}
        <FactDescriptions
          columns={{ xs: 1, sm: 2 }}
          facts={[
            { label: "Reviewer", value: action.reviewerName },
            { label: "Confidence", value: confidenceText(action.confidence) },
            { label: "Finalized", value: action.finalizedAt ? new Date(action.finalizedAt).toLocaleString() : "not finalized" },
            { label: "Candidate", value: action.candidateId }
          ]}
        />
        <DiagnosticJsonCollapse
          value={{
            proposedDecision: action.proposedDecision,
            editedPayload: action.editedPayload,
            safetyReport: action.safetyReport,
            finalDecision: action.finalDecision
          }}
          label="Codex action diagnostics"
        />
      </Space>
    </div>
  );
}

function FindingCard(props: {
  finding: RuntimeReviewFinding;
  reviewId: string;
  onChanged: () => Promise<void>;
}): JSX.Element {
  const { finding, reviewId, onChanged } = props;
  const [busy, setBusy] = useState<"accept" | "reject" | null>(null);

  const accept = async () => {
    setBusy("accept");
    try {
      const result = await acceptRuntimeReviewFinding({ reviewId, findingId: finding.id });
      message.success(result.createdCandidateId ? "Candidate created" : "Finding accepted");
      await onChanged();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not accept finding");
    } finally {
      setBusy(null);
    }
  };

  const reject = async () => {
    setBusy("reject");
    try {
      await rejectRuntimeReviewFinding({ reviewId, findingId: finding.id });
      await onChanged();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not reject finding");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="review-finding">
      <Space direction="vertical" size="small" className="full-width">
        <Space wrap>
          <Tag color={severityColor(finding.severity)}>{finding.severity}</Tag>
          <Tag>{finding.findingType}</Tag>
          {finding.entityType ? <Tag>{finding.entityType}</Tag> : null}
          <Tag color={statusColor(finding.status)}>{finding.status}</Tag>
          {finding.createdCandidateId ? <Tag color="purple">candidate {finding.createdCandidateId.slice(0, 8)}</Tag> : null}
        </Space>
        <Text>{finding.evidenceText}</Text>
        {finding.reason ? <Text type="secondary">{finding.reason}</Text> : null}
        <FactDescriptions
          columns={{ xs: 1, sm: 2 }}
          facts={[
            { label: "Current", value: displayValue(finding.currentValue) },
            { label: "Suggested", value: displayValue(finding.suggestedValue) }
          ]}
        />
        <DiagnosticJsonCollapse
          value={{
            currentValue: finding.currentValue,
            suggestedValue: finding.suggestedValue,
            citation: finding.citation
          }}
          label="Finding diagnostics"
        />
        <Space wrap>
          <Button
            type="primary"
            icon={<Check size={16} />}
            onClick={() => void accept()}
            loading={busy === "accept"}
            disabled={finding.status !== "pending"}
          >
            Accept
          </Button>
          <Button
            danger
            icon={<X size={16} />}
            onClick={() => void reject()}
            loading={busy === "reject"}
            disabled={finding.status !== "pending"}
          >
            Reject
          </Button>
        </Space>
      </Space>
    </div>
  );
}

function RuntimeReviewDetailPanel(props: {
  detail: RuntimeReviewDetail | null;
  loading: boolean;
  onChanged: () => Promise<void>;
}): JSX.Element {
  const { detail, loading, onChanged } = props;
  const [busyFeedbackId, setBusyFeedbackId] = useState<string | null>(null);

  const setFeedbackStatus = async (feedbackId: string, status: "useful" | "ignored" | "implemented") => {
    setBusyFeedbackId(feedbackId);
    try {
      await updateDeterministicFeedbackStatus({ feedbackId, status });
      await onChanged();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not update feedback");
    } finally {
      setBusyFeedbackId(null);
    }
  };

  if (!detail) {
    return <Empty description="No runtime review selected" />;
  }

  const { review, findings, feedback, pageExtraction, codexActions } = detail;
  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card className="document-card" loading={loading} title={review.sourceDocument.originalFilename}>
        <Space direction="vertical" size="small" className="full-width">
          <Space wrap>
            <Tag color={statusColor(review.status)}>{review.status}</Tag>
            <Tag>{review.provider}{review.model ? ` / ${review.model}` : ""}</Tag>
            <Tag>{review.promptVersion}</Tag>
            {review.sourcePage ? <Tag>Page {review.sourcePage.pageNumber}</Tag> : null}
            <Tag>{review.deterministicCandidateCount} deterministic</Tag>
          </Space>
          {review.summary.overallAssessment ? <Alert type="info" showIcon message={review.summary.overallAssessment} /> : null}
          {summaryItems(review.summary.didWell)}
          {summaryItems(review.summary.likelyWrong)}

          <WorkbenchSection
            title="Original Page vs Parser Extraction"
            description="Parser output remains reviewable evidence until an explicit review decision promotes it."
          >
            <div className="review-comparison-grid">
              <div className="comparison-panel">
                <Space direction="vertical" size="small" className="full-width">
                  <Text strong>{review.sourcePage ? `Original page ${review.sourcePage.pageNumber}` : "Original document"}</Text>
                  {review.sourcePage?.imageUrl ? (
                    <Image
                      src={apiUrl(review.sourcePage.imageUrl)}
                      alt={`Page ${review.sourcePage.pageNumber}`}
                      className="candidate-page-image"
                    />
                  ) : (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No page image available" />
                  )}
                  <pre className="source-preview">{review.sourcePage?.textPreview || "No text extracted"}</pre>
                </Space>
              </div>
              <div className="comparison-panel">
                <Space direction="vertical" size="small" className="full-width">
                  <Space wrap>
                    <Text strong>Parser extraction</Text>
                    <Tag>{pageExtraction.candidates.length} candidate(s)</Tag>
                  </Space>
                  {pageExtraction.candidates.length ? (
                    <List
                      size="small"
                      dataSource={pageExtraction.candidates}
                      renderItem={(candidate) => (
                        <List.Item>
                          <CandidateExtractionCard candidate={candidate} />
                        </List.Item>
                      )}
                    />
                  ) : (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No parser candidates for this page" />
                  )}
                </Space>
              </div>
            </div>
          </WorkbenchSection>
        </Space>
      </Card>

      {findings.length ? (
        <List
          dataSource={findings}
          renderItem={(finding) => (
            <List.Item>
              <FindingCard finding={finding} reviewId={review.id} onChanged={onChanged} />
            </List.Item>
          )}
        />
      ) : (
        <Empty description="No findings" />
      )}

      {feedback.length ? (
        <Card className="document-card" title="Deterministic Feedback">
          <List
            dataSource={feedback}
            renderItem={(item) => (
              <List.Item>
                <Space direction="vertical" size="small" className="full-width">
                  <Space wrap>
                    <Tag color={severityColor(item.severity)}>{item.severity}</Tag>
                    <Tag>{item.component}</Tag>
                    <Tag color={statusColor(item.status)}>{item.status}</Tag>
                    <Tag>{item.evidenceCount} evidence</Tag>
                  </Space>
                  <Text strong>{item.problem}</Text>
                  <Text>{item.suggestedRule}</Text>
                  {item.evidenceText ? <Text type="secondary">{item.evidenceText}</Text> : null}
                  <Space wrap>
                    <Button
                      icon={<ThumbsUp size={16} />}
                      onClick={() => void setFeedbackStatus(item.id, "useful")}
                      loading={busyFeedbackId === item.id}
                      disabled={item.status !== "pending"}
                    >
                      Useful
                    </Button>
                    <Button
                      icon={<Wrench size={16} />}
                      onClick={() => void setFeedbackStatus(item.id, "implemented")}
                      loading={busyFeedbackId === item.id}
                      disabled={item.status !== "pending"}
                    >
                      Implemented
                    </Button>
                    <Button
                      danger
                      icon={<X size={16} />}
                      onClick={() => void setFeedbackStatus(item.id, "ignored")}
                      loading={busyFeedbackId === item.id}
                      disabled={item.status !== "pending"}
                    >
                      Ignore
                    </Button>
                  </Space>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      ) : null}

      <Card className="document-card" title="Codex Review Actions">
        {codexActions.length ? (
          <List
            dataSource={codexActions}
            renderItem={(action) => (
              <List.Item>
                <CodexActionCard action={action} />
              </List.Item>
            )}
          />
        ) : (
          <Empty description="No Codex actions recorded for this page" />
        )}
      </Card>
    </Space>
  );
}

export function RuntimeReviewQueue(props: { active?: boolean }): JSX.Element {
  const active = props.active ?? true;
  const [status, setStatus] = useState("pending");
  const [query, setQuery] = useState("");
  const [reviews, setReviews] = useState<RuntimeReviewListItem[]>([]);
  const [reviewPage, setReviewPage] = useState<PageState>({ current: 1, pageSize: runtimeReviewPageSize, total: 0 });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<RuntimeReviewDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [autoRefreshEnabled, setAutoRefreshEnabled] = useState(true);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null);

  const refreshList = useCallback(async (options: RefreshOptions = {}) => {
    const silent = options.silent === true;
    if (!silent) {
      setLoading(true);
    }
    try {
      const result = await fetchRuntimeReviewsPage({
        status,
        ...(query.trim() ? { q: query.trim() } : {}),
        limit: reviewPage.pageSize,
        offset: (reviewPage.current - 1) * reviewPage.pageSize
      });
      const items = result.reviews;
      setReviews(items);
      setReviewPage((current) => ({ ...current, total: result.pagination.total }));
      setSelectedId((current) => current && items.some((item) => item.id === current) ? current : items[0]?.id ?? null);
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load runtime reviews");
      }
    } finally {
      if (!silent) {
        setLoading(false);
      }
    }
  }, [query, reviewPage.current, reviewPage.pageSize, status]);

  const refreshDetail = useCallback(async (options: RefreshOptions = {}) => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    const silent = options.silent === true;
    if (!silent) {
      setDetailLoading(true);
    }
    try {
      setDetail(await fetchRuntimeReview(selectedId));
      setLastUpdatedAt(new Date());
    } catch (error) {
      if (!silent) {
        message.error(error instanceof Error ? error.message : "Could not load runtime review");
      }
    } finally {
      if (!silent) {
        setDetailLoading(false);
      }
    }
  }, [selectedId]);

  const refreshAll = useCallback(async (options: RefreshOptions = {}) => {
    await refreshList(options);
    await refreshDetail(options);
  }, [refreshDetail, refreshList]);

  useEffect(() => {
    void refreshList();
  }, [refreshList]);

  useEffect(() => {
    setReviewPage((current) => current.current === 1 ? current : { ...current, current: 1 });
  }, [query, status]);

  useEffect(() => {
    void refreshDetail();
  }, [refreshDetail]);

  const autoRefreshPaused = loading || detailLoading;
  useAutoRefresh({
    enabled: active && autoRefreshEnabled,
    intervalMs: runtimeReviewAutoRefreshSeconds * 1000,
    onRefresh: () => refreshAll({ silent: true }),
    paused: autoRefreshPaused
  });

  const groupedReviews = groupRuntimeReviews(reviews);

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Select value={status} options={statusOptions} onChange={setStatus} className="filter-select" />
          <Input
            aria-label="Search runtime reviews"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search reviews"
            prefix={<Search size={16} />}
            allowClear
            className="search-input"
          />
          <Button icon={<RefreshCw size={16} />} onClick={() => void refreshAll()} loading={loading || detailLoading}>
            Refresh
          </Button>
          <AutoRefreshControl
            enabled={autoRefreshEnabled}
            intervalSeconds={runtimeReviewAutoRefreshSeconds}
            lastUpdatedAt={lastUpdatedAt}
            onEnabledChange={setAutoRefreshEnabled}
            paused={autoRefreshPaused}
            pausedReason="loading"
          />
        </Space>
      </Card>

      <div className="runtime-review-grid">
        <div>
          {reviews.length === 0 ? (
            <Empty description="No runtime reviews match the current filter" />
          ) : (
            <Space direction="vertical" size="small" className="full-width">
              <Collapse
                defaultActiveKey={groupedReviews.map((group) => group.document.id)}
                items={groupedReviews.map((group) => ({
                  key: group.document.id,
                  label: (
                    <Space wrap>
                      <Text strong>{group.document.originalFilename}</Text>
                      <Tag>{group.reviews.length} review(s)</Tag>
                      <Tag color={group.reviews.some((review) => review.pendingFindingCount > 0) ? "red" : "default"}>
                        {group.reviews.reduce((sum, review) => sum + review.pendingFindingCount, 0)} findings
                      </Tag>
                    </Space>
                  ),
                  children: (
                    <List
                      size="small"
                      dataSource={group.reviews}
                      renderItem={(review) => (
                        <List.Item>
                          <button
                            type="button"
                            className={`review-list-button runtime-page-review-button${review.id === selectedId ? " selected" : ""}`}
                            onClick={() => setSelectedId(review.id)}
                          >
                            <Space direction="vertical" size={4} className="full-width">
                              <Space wrap>
                                <Tag color={statusColor(review.status)}>{review.status}</Tag>
                                <Tag>{review.sourcePage ? `Page ${review.sourcePage.pageNumber}` : "Document"}</Tag>
                                <Tag color={review.pendingFindingCount ? "red" : "default"}>{review.pendingFindingCount} findings</Tag>
                                <Tag color={review.pendingFeedbackCount ? "gold" : "default"}>{review.pendingFeedbackCount} feedback</Tag>
                              </Space>
                              <Text strong>{review.sourcePage ? `Page ${review.sourcePage.pageNumber}` : group.document.originalFilename}</Text>
                              <Text type="secondary">{review.summary.overallAssessment ?? review.promptVersion}</Text>
                            </Space>
                          </button>
                        </List.Item>
                      )}
                    />
                  )
                }))}
              />
              <Pagination
                current={reviewPage.current}
                pageSize={reviewPage.pageSize}
                total={reviewPage.total}
                showSizeChanger
                pageSizeOptions={[10, 25, 50, 100]}
                onChange={(page, pageSize) => {
                  setReviewPage({ current: page, pageSize, total: reviewPage.total });
                }}
              />
            </Space>
          )}
        </div>
        <RuntimeReviewDetailPanel detail={detail} loading={detailLoading} onChanged={() => refreshAll()} />
      </div>
    </Space>
  );
}
