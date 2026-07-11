import { Alert, Button, Card, Empty, Image, Input, List, Select, Space, Tag, Typography, message } from "antd";
import { Check, HelpCircle, RefreshCw, Save, WandSparkles, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import {
  apiUrl,
  type CandidateEntity,
  type StructuredExtractionResult,
  fetchCandidates,
  repairCandidate,
  reviewCandidate
} from "../api/client";

const { Text } = Typography;
const { TextArea } = Input;

const stateOptions = [
  { label: "Pending", value: "pending" },
  { label: "Needs context", value: "needs_more_context" },
  { label: "Approved", value: "approved" },
  { label: "Edited", value: "edited" },
  { label: "Rejected", value: "rejected" },
  { label: "All", value: "all" }
];

const typeOptions = [
  { label: "All types", value: "all" },
  { label: "Sport routes", value: "sport_route" },
  { label: "Boulders", value: "boulder_problem" },
  { label: "Multipitch", value: "multipitch_route" },
  { label: "Approaches", value: "approach" },
  { label: "Parking", value: "parking" },
  { label: "Access", value: "access_note" },
  { label: "Hazards", value: "hazard_note" }
];

type ReviewDecision = "approved" | "edited" | "rejected" | "needs_more_context";

function confidenceColor(confidence?: number | null): string {
  if (confidence == null) {
    return "default";
  }
  if (confidence >= 0.8) {
    return "green";
  }
  if (confidence >= 0.5) {
    return "gold";
  }
  return "red";
}

function citationPreview(citation: unknown, index: number): JSX.Element | null {
  if (!citation || typeof citation !== "object") {
    return null;
  }
  const record = citation as Record<string, unknown>;
  const text = typeof record.sourceText === "string" ? record.sourceText : null;
  const page = typeof record.pageNumber === "number" ? `p.${record.pageNumber}` : "source";
  const confidence = typeof record.confidence === "number" ? ` ${Math.round(record.confidence * 100)}%` : "";
  return (
    <Tag key={`${page}-${index}`} className="citation-tag">
      {page}
      {confidence}
      {text ? `: ${text.slice(0, 90)}` : ""}
    </Tag>
  );
}

function CandidateCard(props: {
  candidate: CandidateEntity;
  reviewerName: string;
  reviewerEmail: string;
  onReviewed: () => Promise<void>;
}): JSX.Element {
  const { candidate, reviewerName, reviewerEmail, onReviewed } = props;
  const [notes, setNotes] = useState("");
  const [editedPayloadText, setEditedPayloadText] = useState(JSON.stringify(candidate.rawPayload, null, 2));
  const [busyDecision, setBusyDecision] = useState<ReviewDecision | "repair" | null>(null);
  const [repairResult, setRepairResult] = useState<StructuredExtractionResult | null>(null);

  const decide = async (decision: ReviewDecision) => {
    setBusyDecision(decision);
    try {
      const editedPayload = decision === "edited" ? JSON.parse(editedPayloadText) : undefined;
      await reviewCandidate({
        candidateId: candidate.id,
        reviewerName,
        decision,
        ...(reviewerEmail ? { reviewerEmail } : {}),
        ...(editedPayload !== undefined ? { editedPayload } : {}),
        ...(notes ? { notes } : {})
      });
      await onReviewed();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not save review decision");
    } finally {
      setBusyDecision(null);
    }
  };

  const repair = async () => {
    setBusyDecision("repair");
    try {
      const result = await repairCandidate({ candidateId: candidate.id });
      setRepairResult(result);
      if (result.candidates[0]) {
        setEditedPayloadText(JSON.stringify(result.candidates[0], null, 2));
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not run repair extraction");
    } finally {
      setBusyDecision(null);
    }
  };

  const latestDecision = candidate.reviewDecisions[0];

  return (
    <Card className="candidate-card" size="small">
      <Space direction="vertical" size="small" className="full-width">
        <div className="candidate-heading">
          <Space wrap>
            <Tag>{candidate.entityType}</Tag>
            <Tag color={confidenceColor(candidate.confidence)}>
              {candidate.confidence == null ? "confidence unknown" : `${Math.round(candidate.confidence * 100)}%`}
            </Tag>
            <Text strong>{candidate.displayName ?? "Unnamed candidate"}</Text>
          </Space>
          <Text type="secondary" copyable>
            {candidate.id}
          </Text>
        </div>

        <Space wrap>
          <Text type="secondary">{candidate.sourceDocument.originalFilename}</Text>
          {candidate.sourcePage ? <Tag>Page {candidate.sourcePage.pageNumber}</Tag> : null}
          <Tag>{candidate.reviewState}</Tag>
          {latestDecision ? <Tag>{latestDecision.decision}</Tag> : null}
        </Space>

        {candidate.sourcePage ? (
          <div className="candidate-source-grid">
            {candidate.sourcePage.imageUrl ? (
              <Image
                src={apiUrl(candidate.sourcePage.imageUrl)}
                alt={`Page ${candidate.sourcePage.pageNumber}`}
                className="candidate-page-image"
              />
            ) : null}
            <pre className="source-preview">{candidate.sourcePage.textPreview || "No text extracted"}</pre>
          </div>
        ) : null}

        {candidate.sourceCitations.length ? (
          <Space wrap>{candidate.sourceCitations.map((citation, index) => citationPreview(citation, index))}</Space>
        ) : null}

        <TextArea
          value={editedPayloadText}
          onChange={(event) => setEditedPayloadText(event.target.value)}
          autoSize={{ minRows: 7, maxRows: 14 }}
          className="payload-editor"
        />
        <TextArea
          value={notes}
          onChange={(event) => setNotes(event.target.value)}
          placeholder="Review notes"
          autoSize={{ minRows: 2, maxRows: 5 }}
        />

        {repairResult ? (
          <Alert
            type={repairResult.candidates.length ? "success" : "warning"}
            showIcon
            message={`${repairResult.provider}${repairResult.model ? ` / ${repairResult.model}` : ""}`}
            description={
              repairResult.warnings.length
                ? repairResult.warnings.join(" ")
                : `${repairResult.candidates.length} candidate suggestion(s)`
            }
          />
        ) : null}

        <Space wrap>
          <Button
            type="primary"
            icon={<Check size={16} />}
            onClick={() => void decide("approved")}
            loading={busyDecision === "approved"}
          >
            Approve
          </Button>
          <Button icon={<Save size={16} />} onClick={() => void decide("edited")} loading={busyDecision === "edited"}>
            Save edit
          </Button>
          <Button icon={<HelpCircle size={16} />} onClick={() => void decide("needs_more_context")} loading={busyDecision === "needs_more_context"}>
            Needs context
          </Button>
          <Button danger icon={<X size={16} />} onClick={() => void decide("rejected")} loading={busyDecision === "rejected"}>
            Reject
          </Button>
          <Button icon={<WandSparkles size={16} />} onClick={() => void repair()} loading={busyDecision === "repair"}>
            LLM repair
          </Button>
        </Space>
      </Space>
    </Card>
  );
}

export function CandidateReview(): JSX.Element {
  const [reviewerName, setReviewerName] = useState("Local reviewer");
  const [reviewerEmail, setReviewerEmail] = useState("");
  const [reviewState, setReviewState] = useState("pending");
  const [entityType, setEntityType] = useState("all");
  const [candidates, setCandidates] = useState<CandidateEntity[]>([]);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setCandidates(
        await fetchCandidates({
          state: reviewState,
          ...(entityType === "all" ? {} : { type: entityType })
        })
      );
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load candidates");
    } finally {
      setLoading(false);
    }
  }, [entityType, reviewState]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card size="small">
        <Space wrap>
          <Input
            aria-label="Reviewer name"
            value={reviewerName}
            onChange={(event) => setReviewerName(event.target.value)}
            className="reviewer-input"
          />
          <Input
            aria-label="Reviewer email"
            value={reviewerEmail}
            onChange={(event) => setReviewerEmail(event.target.value)}
            placeholder="Reviewer email"
            className="reviewer-input"
          />
          <Select value={reviewState} options={stateOptions} onChange={setReviewState} className="filter-select" />
          <Select value={entityType} options={typeOptions} onChange={setEntityType} className="filter-select" />
          <Button icon={<RefreshCw size={16} />} onClick={refresh} loading={loading}>
            Refresh
          </Button>
        </Space>
      </Card>

      {candidates.length === 0 ? (
        <Empty description="No candidates match the current filters" />
      ) : (
        <List
          loading={loading}
          dataSource={candidates}
          renderItem={(candidate) => (
            <List.Item>
              <CandidateCard
                candidate={candidate}
                reviewerName={reviewerName}
                reviewerEmail={reviewerEmail}
                onReviewed={refresh}
              />
            </List.Item>
          )}
        />
      )}
    </Space>
  );
}
