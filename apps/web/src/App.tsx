import { Button, Layout, Space, Tabs, Tag, Typography } from "antd";
import { Bell, BrainCircuit, Database, ExternalLink, FileText, GitBranch, ListChecks, Play, Settings, ShieldCheck } from "lucide-react";
import type { JSX } from "react";
import { useEffect, useState } from "react";
import { fetchTailscaleStatus, type TailscaleStatusResponse } from "./api/client";
import { AttentionDashboard } from "./components/AttentionDashboard";
import { CampaignConsole } from "./components/CampaignConsole";
import { CandidateReview } from "./components/CandidateReview";
import { CodexAutomation } from "./components/CodexAutomation";
import { DocumentUpload } from "./components/DocumentUpload";
import { RuntimeSettings } from "./components/RuntimeSettings";
import { RuntimeReviewQueue } from "./components/RuntimeReviewQueue";
import { ParserGapQueue } from "./components/ParserGapQueue";
import "./styles.css";

const { Header, Content } = Layout;
const { Text, Title } = Typography;

function tailscaleColor(state: TailscaleStatusResponse["state"] | undefined): string {
  switch (state) {
    case "connected":
      return "green";
    case "needs_login":
      return "gold";
    case "starting":
      return "purple";
    case "error":
      return "red";
    default:
      return "default";
  }
}

export function App(): JSX.Element {
  const [activeTab, setActiveTab] = useState("attention");
  const [tailscale, setTailscale] = useState<TailscaleStatusResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const status = await fetchTailscaleStatus();
        if (!cancelled) {
          setTailscale(status);
        }
      } catch {
        if (!cancelled) {
          setTailscale(null);
        }
      }
    };
    void load();
    const interval = window.setInterval(() => void load(), 15000);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, []);

  return (
    <Layout className="app-shell">
      <Header className="app-header">
        <div>
          <Title level={3} className="app-title">
            Climbing Guide Ingest
          </Title>
          <Text className="app-subtitle">Codex-local guide ingestion and promotion</Text>
        </div>
        <Space wrap className="header-status">
          <Tag color={tailscaleColor(tailscale?.state)}>Tailscale {tailscale?.state ?? "unknown"}</Tag>
          {tailscale?.tailscaleUrl ? (
            <Button size="small" icon={<ExternalLink size={14} />} href={tailscale.tailscaleUrl} target="_blank" rel="noreferrer">
              Open
            </Button>
          ) : null}
        </Space>
      </Header>
      <Content className="app-content">
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
            {
              key: "attention",
              label: (
                <span className="tab-label">
                  <Bell size={16} />
                  Attention
                </span>
              ),
              children: <AttentionDashboard active={activeTab === "attention"} onOpenTab={setActiveTab} />
            },
            {
              key: "documents",
              label: (
                <span className="tab-label">
                  <FileText size={16} />
                  Documents
                </span>
              ),
              children: <DocumentUpload active={activeTab === "documents"} />
            },
            {
              key: "campaigns",
              label: (
                <span className="tab-label">
                  <Play size={16} />
                  Campaigns
                </span>
              ),
              children: <CampaignConsole active={activeTab === "campaigns"} />
            },
            {
              key: "codex",
              label: (
                <span className="tab-label">
                  <ShieldCheck size={16} />
                  Codex Automation
                </span>
              ),
              children: <CodexAutomation active={activeTab === "codex"} />
            },
            {
              key: "review",
              label: (
                <span className="tab-label">
                  <ListChecks size={16} />
                  Parser Claims
                </span>
              ),
              children: <CandidateReview active={activeTab === "review"} />
            },
            {
              key: "llm-review",
              label: (
                <span className="tab-label">
                  <BrainCircuit size={16} />
                  Runtime Reviews
                </span>
              ),
              children: <RuntimeReviewQueue active={activeTab === "llm-review"} />
            },
            {
              key: "parser-gaps",
              label: (
                <span className="tab-label">
                  <GitBranch size={16} />
                  Parser Gaps
                </span>
              ),
              children: <ParserGapQueue active={activeTab === "parser-gaps"} />
            },
            {
              key: "canonical",
              label: (
                <span className="tab-label">
                  <Database size={16} />
                  Canonical DB
                </span>
              ),
              children: (
                <div className="empty-panel">
                  Canonical browsing and merge workflows land after candidate promotion is implemented.
                </div>
              )
            },
            {
              key: "settings",
              label: (
                <span className="tab-label">
                  <Settings size={16} />
                  Settings
                </span>
              ),
              children: <RuntimeSettings />
            }
          ]}
        />
      </Content>
    </Layout>
  );
}
