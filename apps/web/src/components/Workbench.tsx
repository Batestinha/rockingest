import { Alert, Collapse, Descriptions, List, Space, Tag, Timeline, Typography } from "antd";
import type { ReactNode } from "react";
import type { JSX } from "react";

const { Text } = Typography;

export type WorkbenchTone = "success" | "warning" | "danger" | "info" | "neutral";

export interface WorkbenchFact {
  label: ReactNode;
  value: ReactNode;
}

export interface MetricItem {
  label: ReactNode;
  value: ReactNode;
  tone?: WorkbenchTone;
  detail?: ReactNode;
}

export function toneColor(tone: WorkbenchTone = "neutral"): string {
  switch (tone) {
    case "success":
      return "green";
    case "warning":
      return "gold";
    case "danger":
      return "red";
    case "info":
      return "blue";
    default:
      return "default";
  }
}

export function statusTone(status: string): WorkbenchTone {
  switch (status) {
    case "passed":
    case "completed":
    case "reviewed":
    case "merged":
    case "useful":
    case "implemented":
    case "deployed":
    case "approved":
    case "applied":
      return "success";
    case "failed":
    case "blocked":
    case "cancelled":
    case "rejected":
    case "ignored":
    case "refused":
      return "danger";
    case "awaiting_codex":
    case "awaiting_parser_patch":
    case "pending":
    case "patch_required":
    case "needs_more_context":
      return "warning";
    case "running":
    case "processing":
    case "queued":
    case "collecting":
    case "eligible":
    case "patching":
    case "pr_opened":
      return "info";
    default:
      return "neutral";
  }
}

export function statusColor(status: string): string {
  return toneColor(statusTone(status));
}

export function formatDateTime(value?: string | null): string {
  if (!value) {
    return "none";
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function formatPercent(value: number): string {
  return `${Math.round(value * 100)}%`;
}

export function WorkbenchSection(props: {
  title: ReactNode;
  description?: ReactNode;
  extra?: ReactNode;
  children: ReactNode;
}): JSX.Element {
  return (
    <section className="workbench-section">
      <div className="workbench-section-header">
        <div>
          <Text strong>{props.title}</Text>
          {props.description ? <div><Text type="secondary">{props.description}</Text></div> : null}
        </div>
        {props.extra ? <div className="workbench-section-extra">{props.extra}</div> : null}
      </div>
      {props.children}
    </section>
  );
}

export function StatusSummary(props: {
  title: ReactNode;
  status: string;
  description: ReactNode;
  tone?: WorkbenchTone;
  facts?: WorkbenchFact[];
  actions?: ReactNode;
}): JSX.Element {
  const tone = props.tone ?? statusTone(props.status);
  return (
    <div className={`status-summary status-summary-${tone}`}>
      <div className="status-summary-main">
        <Space wrap>
          <Text strong>{props.title}</Text>
          <Tag color={toneColor(tone)}>{props.status}</Tag>
        </Space>
        <Text>{props.description}</Text>
      </div>
      {props.facts?.length ? (
        <Descriptions size="small" column={{ xs: 1, sm: 2, md: 4 }} className="status-summary-facts">
          {props.facts.map((fact, index) => (
            <Descriptions.Item key={index} label={fact.label}>{fact.value}</Descriptions.Item>
          ))}
        </Descriptions>
      ) : null}
      {props.actions ? <div className="status-summary-actions">{props.actions}</div> : null}
    </div>
  );
}

export function MetricStrip(props: { items: MetricItem[] }): JSX.Element {
  return (
    <div className="metric-strip">
      {props.items.map((item, index) => (
        <div className={`metric-item metric-item-${item.tone ?? "neutral"}`} key={index}>
          <Text type="secondary">{item.label}</Text>
          <strong>{item.value}</strong>
          {item.detail ? <Text type="secondary">{item.detail}</Text> : null}
        </div>
      ))}
    </div>
  );
}

export function BlockerList(props: {
  blockers: string[];
  emptyText?: string;
  title?: ReactNode;
}): JSX.Element {
  const blockers = props.blockers.filter((blocker) => blocker.trim().length > 0);
  if (!blockers.length) {
    return <Alert type="success" showIcon message={props.emptyText ?? "No blockers recorded."} />;
  }

  return (
    <div className="blocker-list">
      {props.title ? <Text strong>{props.title}</Text> : null}
      <List
        size="small"
        dataSource={blockers}
        renderItem={(blocker) => (
          <List.Item>
            <Text>{blocker}</Text>
          </List.Item>
        )}
      />
    </div>
  );
}

export function DiagnosticJsonCollapse(props: {
  value: unknown;
  label?: ReactNode;
  initiallyOpen?: boolean;
}): JSX.Element | null {
  if (props.value === undefined || props.value === null) {
    return null;
  }

  return (
    <Collapse
      className="diagnostic-json-collapse"
      size="small"
      {...(props.initiallyOpen ? { defaultActiveKey: ["diagnostic"] } : {})}
      items={[
        {
          key: "diagnostic",
          label: props.label ?? "Diagnostic JSON",
          children: <pre className="review-json-block">{JSON.stringify(props.value, null, 2)}</pre>
        }
      ]}
    />
  );
}

export function FactDescriptions(props: {
  facts: WorkbenchFact[];
  columns?: number | { xs?: number; sm?: number; md?: number; lg?: number; xl?: number; xxl?: number };
}): JSX.Element {
  return (
    <Descriptions size="small" column={props.columns ?? { xs: 1, sm: 2, md: 3 }}>
      {props.facts.map((fact, index) => (
        <Descriptions.Item key={index} label={fact.label}>{fact.value}</Descriptions.Item>
      ))}
    </Descriptions>
  );
}

export function WorkbenchTimeline(props: {
  items: Array<{
    key: string;
    label: ReactNode;
    children: ReactNode;
    tone?: WorkbenchTone;
  }>;
}): JSX.Element {
  return (
    <Timeline
      className="workbench-timeline"
      items={props.items.map((item) => ({
        key: item.key,
        color: toneColor(item.tone ?? "neutral"),
        label: item.label,
        children: item.children
      }))}
    />
  );
}
