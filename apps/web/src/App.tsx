import { Layout, Tabs, Typography } from "antd";
import { BrainCircuit, Database, FileText, GitBranch, ListChecks, Settings } from "lucide-react";
import type { JSX } from "react";
import { useState } from "react";
import { CandidateReview } from "./components/CandidateReview";
import { DocumentUpload } from "./components/DocumentUpload";
import { RuntimeSettings } from "./components/RuntimeSettings";
import { RuntimeReviewQueue } from "./components/RuntimeReviewQueue";
import { ParserGapQueue } from "./components/ParserGapQueue";
import "./styles.css";

const { Header, Content } = Layout;
const { Text, Title } = Typography;

export function App(): JSX.Element {
  const [activeTab, setActiveTab] = useState("documents");

  return (
    <Layout className="app-shell">
      <Header className="app-header">
        <div>
          <Title level={3} className="app-title">
            Climbing Guide Ingest
          </Title>
          <Text className="app-subtitle">Personal-use guide normalization and review</Text>
        </div>
      </Header>
      <Content className="app-content">
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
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
              key: "review",
              label: (
                <span className="tab-label">
                  <ListChecks size={16} />
                  Review
                </span>
              ),
              children: <CandidateReview active={activeTab === "review"} />
            },
            {
              key: "llm-review",
              label: (
                <span className="tab-label">
                  <BrainCircuit size={16} />
                  LLM Review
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
