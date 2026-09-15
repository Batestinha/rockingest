import { Alert, App, Button, Checkbox, Descriptions, Input, Space, Tag, Typography } from "antd";
import { CheckCircle2, RotateCcw } from "lucide-react";
import { useState } from "react";
import { evidenceApi, type ReviewSubjectDto } from "./evidenceApi.js";

export function SubjectStampPanel({ subject, onChanged }: { subject: ReviewSubjectDto; onChanged: () => Promise<void> }) {
  const { message, modal } = App.useApp();
  const [reason, setReason] = useState("");
  const [checked, setChecked] = useState(false);
  const [safety, setSafety] = useState(false);
  const [saving, setSaving] = useState(false);
  const stamp = async (decision: "approve" | "return") => {
    setSaving(true);
    try {
      await evidenceApi.stamp(subject.subjectId, { requestId: crypto.randomUUID(), expectedRevision: subject.revision,
        expectedDependencySha256: subject.dependencySha256, decision, reason, citationIds: subject.citationIds, safetyAcknowledged: safety });
      setChecked(false);
      await onChanged();
      void message.success(decision === "approve" ? "Final Stamp recorded for this evidence revision." : "Evidence returned for correction.");
    } catch (error) { void message.error(error instanceof Error ? error.message : "Could not record the review."); }
    finally { setSaving(false); }
  };
  return <Space direction="vertical" className="full-width" size="middle">
    {subject.stale ? <Alert type="warning" showIcon message="Evidence changed since this revision" description={subject.staleReasons.join(" · ")} /> : null}
    {subject.publicationIssues.length ? <Alert type="warning" showIcon message="Submission needs further review" description={subject.publicationIssues.join(" · ")} /> : null}
    <Descriptions size="small" column={2}>
      <Descriptions.Item label="Revision">{subject.revision}</Descriptions.Item>
      <Descriptions.Item label="Final Stamp">{subject.stamp ? <Tag color={subject.stamp.decision === "approve" && subject.stamp.revision === subject.revision && subject.stamp.dependencySha256 === subject.dependencySha256 && !subject.stale ? "green" : "orange"}>{subject.stamp.decision} · revision {subject.stamp.revision}</Tag> : "Awaiting human review"}</Descriptions.Item>
      <Descriptions.Item label="Sources">{subject.sourceDocumentIds.length}</Descriptions.Item>
      <Descriptions.Item label="Citations">{subject.citationIds.length}</Descriptions.Item>
    </Descriptions>
    <Input.TextArea aria-label="Review reason" value={reason} onChange={(event) => setReason(event.target.value)} rows={2} maxLength={4000} placeholder="Review notes, or the reason for returning this evidence" />
    <Checkbox checked={checked} onChange={(event) => setChecked(event.target.checked)}>I checked this revision against its source evidence.</Checkbox>
    <Checkbox checked={safety} onChange={(event) => setSafety(event.target.checked)}>I explicitly reviewed any access, hazard, or other safety-sensitive interpretation.</Checkbox>
    <Space wrap>
      <Button type="primary" icon={<CheckCircle2 size={16} />} disabled={!checked || subject.stale || subject.publicationIssues.includes("visual_asset_stamp_required")} loading={saving} onClick={() => modal.confirm({
        title: "Record your Final Stamp?", content: "This records your review of the displayed revision and its current dependencies.",
        okText: "Record Final Stamp", onOk: () => stamp("approve")
      })}>Final Stamp</Button>
      <Button icon={<RotateCcw size={16} />} disabled={!reason.trim() || subject.stale} loading={saving} onClick={() => void stamp("return")}>Return for correction</Button>
    </Space>
    <Typography.Text type="secondary">Your Platform account is recorded as the reviewer. Changes to this evidence or its dependencies require a new review.</Typography.Text>
  </Space>;
}
