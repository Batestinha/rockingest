import { Alert, Button, Card, Empty, Input, List, Space, Tag, Typography, message } from "antd";
import { Check, HelpCircle, RefreshCw, X } from "lucide-react";
import type { JSX } from "react";
import { useCallback, useEffect, useState } from "react";
import { type CandidateEntity, fetchCandidates, reviewCandidate } from "../api/client";

const { Text } = Typography;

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

export function CandidateReview(): JSX.Element {
  const [reviewerName, setReviewerName] = useState("Local reviewer");
  const [candidates, setCandidates] = useState<CandidateEntity[]>([]);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setCandidates(await fetchCandidates());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load candidates");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const decide = async (candidateId: string, decision: "approved" | "rejected" | "needs_more_context") => {
    try {
      await reviewCandidate({ candidateId, reviewerName, decision });
      await refresh();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not save review decision");
    }
  };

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
          <Button icon={<RefreshCw size={16} />} onClick={refresh} loading={loading}>
            Refresh
          </Button>
        </Space>
      </Card>

      {candidates.length === 0 ? (
        <Empty description="No pending candidates yet" />
      ) : (
        <List
          loading={loading}
          dataSource={candidates}
          renderItem={(candidate) => (
            <List.Item>
              <Card className="candidate-card" size="small">
                <Space direction="vertical" size="small" className="full-width">
                  <Space wrap>
                    <Tag>{candidate.entityType}</Tag>
                    <Tag color={confidenceColor(candidate.confidence)}>
                      {candidate.confidence == null ? "confidence unknown" : `${Math.round(candidate.confidence * 100)}%`}
                    </Tag>
                    <Text strong>{candidate.displayName ?? "Unnamed candidate"}</Text>
                    <Text type="secondary" copyable>
                      {candidate.id}
                    </Text>
                  </Space>
                  <Alert
                    type="info"
                    showIcon
                    message="Candidate data is extracted, not canonical. Approve only after source review."
                  />
                  <pre className="payload-preview">{JSON.stringify(candidate.rawPayload, null, 2)}</pre>
                  <Space wrap>
                    <Button
                      type="primary"
                      icon={<Check size={16} />}
                      onClick={() => void decide(candidate.id, "approved")}
                    >
                      Approve
                    </Button>
                    <Button icon={<HelpCircle size={16} />} onClick={() => void decide(candidate.id, "needs_more_context")}>
                      Needs context
                    </Button>
                    <Button danger icon={<X size={16} />} onClick={() => void decide(candidate.id, "rejected")}>
                      Reject
                    </Button>
                  </Space>
                </Space>
              </Card>
            </List.Item>
          )}
        />
      )}
    </Space>
  );
}
