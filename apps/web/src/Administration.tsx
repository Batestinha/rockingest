import {
  Alert,
  Button,
  Card,
  Descriptions,
  Input,
  List,
  Modal,
  Progress,
  Space,
  Spin,
  Tag,
  Typography
} from "antd";
import { Bot, Gauge, KeyRound, RefreshCw, RotateCw, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ingestApi,
  type ModelBudget,
  type ModelCredentialState
} from "./api.js";

const { Paragraph, Text, Title } = Typography;

function euros(microEur: number): string {
  return new Intl.NumberFormat(undefined, { style: "currency", currency: "EUR" })
    .format(microEur / 1_000_000);
}

function BudgetCard({ title, value }: {
  title: string;
  value: ModelBudget["daily"] | ModelBudget["monthly"];
}) {
  const consumed = value.spentMicroEur + value.reservedMicroEur;
  const percentage = Math.min(100, Math.round(consumed / value.ceilingMicroEur * 100));
  return (
    <Card size="small" title={title}>
      <Progress
        percent={percentage}
        status={percentage >= 100 ? "exception" : "normal"}
        strokeColor={percentage >= 85 ? "#b42318" : percentage >= 75 ? "#b7791f" : "#156f63"}
      />
      <Descriptions size="small" column={1}>
        <Descriptions.Item label="Spent">{euros(value.spentMicroEur)}</Descriptions.Item>
        <Descriptions.Item label="Reserved">{euros(value.reservedMicroEur)}</Descriptions.Item>
        <Descriptions.Item label="Remaining">{euros(value.remainingMicroEur)}</Descriptions.Item>
        <Descriptions.Item label="Period starts">{value.periodStart}</Descriptions.Item>
      </Descriptions>
    </Card>
  );
}

export function Administration() {
  const [credential, setCredential] = useState<ModelCredentialState>();
  const [budget, setBudget] = useState<ModelBudget>();
  const [apiKey, setApiKey] = useState("");
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string>();

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const [credentialState, budgetState] = await Promise.all([
        ingestApi.modelCredentialState(),
        ingestApi.modelBudget()
      ]);
      setCredential(credentialState);
      setBudget(budgetState);
      setError(undefined);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Administration state is unavailable.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void reload(); }, [reload]);

  const rotate = async () => {
    if (!apiKey) return;
    setWorking(true);
    try {
      const state = await ingestApi.rotateOpenAiCredential(apiKey);
      setApiKey("");
      setCredential(state);
      setBudget(await ingestApi.modelBudget());
      setError(undefined);
    } catch (reason) {
      setApiKey("");
      setError(reason instanceof Error ? reason.message : "Credential validation failed.");
    } finally {
      setWorking(false);
    }
  };

  const revoke = () => Modal.confirm({
    title: "Revoke the active OpenAI credential?",
    content: "New model work pauses immediately. Running requests retain their existing reservation.",
    okText: "Revoke and pause",
    okButtonProps: { danger: true },
    onOk: async () => {
      setWorking(true);
      try {
        setCredential(await ingestApi.revokeOpenAiCredential());
        setError(undefined);
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : "Credential revocation failed.");
      } finally {
        setWorking(false);
      }
    }
  });

  const activeLabel = useMemo(() => {
    if (!credential?.active) return "Not configured";
    return `Version ${credential.active.version} · ${credential.active.fingerprint}`;
  }, [credential]);

  return (
    <Space direction="vertical" size="large" className="full-width admin-view">
      <div className="admin-heading">
        <div>
          <Text className="eyebrow">OWNER CONFIGURATION</Text>
          <Title level={2}>Model access and automation</Title>
          <Paragraph type="secondary">
            Keys are encrypted for the model-budget proxy before storage. The plaintext value is never returned.
          </Paragraph>
        </div>
        <Button icon={<RefreshCw size={16} />} loading={loading} onClick={() => void reload()}>Refresh</Button>
      </div>

      {error ? <Alert type="error" showIcon message="Administration action failed" description={error} /> : null}
      <Spin spinning={loading}>
        {credential ? (
          <Alert
            type={credential.automation.activationReady ? "success" : "warning"}
            showIcon
            icon={<ShieldCheck size={18} />}
            message={credential.automation.activationReady
              ? "Automation is ready for activation"
              : "Commissioning is incomplete"}
            description={credential.automation.activationReady
              ? "Credential validation and all release-owned model assignments are ready."
              : credential.automation.blockers.join(", ")}
          />
        ) : null}
      </Spin>

      <div className="admin-grid">
        <Card title={<Space><KeyRound size={18} /> OpenAI credential</Space>}>
          <Space direction="vertical" size="middle" className="full-width">
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="State">
                <Tag color={credential?.configured && !credential.paused ? "green" : "orange"}>
                  {credential?.configured && !credential.paused ? "ACTIVE" : "PAUSED"}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="Active fingerprint">{activeLabel}</Descriptions.Item>
              <Descriptions.Item label="Validated">
                {credential?.active?.validatedAt
                  ? new Date(credential.active.validatedAt).toLocaleString()
                  : "—"}
              </Descriptions.Item>
            </Descriptions>
            <div>
              <label className="field-label" htmlFor="openai-key">Replacement API key</label>
              <Input.Password
                id="openai-key"
                autoComplete="new-password"
                value={apiKey}
                disabled={working}
                placeholder="Write-only credential"
                onChange={(event) => setApiKey(event.target.value)}
              />
            </div>
            <Space wrap>
              <Button
                type="primary"
                icon={<RotateCw size={16} />}
                loading={working}
                disabled={apiKey.length < 20}
                onClick={() => void rotate()}
              >
                Validate and rotate
              </Button>
              <Button
                danger
                icon={<Trash2 size={16} />}
                disabled={working || !credential?.active}
                onClick={revoke}
              >
                Revoke
              </Button>
            </Space>
          </Space>
        </Card>

        <Card title={<Space><Bot size={18} /> Model assignments</Space>}>
          <List
            dataSource={credential?.assignments ?? []}
            locale={{ emptyText: "Assignments unavailable" }}
            renderItem={(assignment) => (
              <List.Item>
                <List.Item.Meta
                  title={assignment.workload.replaceAll("_", " ")}
                  description={`${assignment.maxOutputTokens.toLocaleString()} maximum output tokens`}
                />
                <Tag>{assignment.model}</Tag>
              </List.Item>
            )}
          />
        </Card>
      </div>

      <Card title={<Space><Gauge size={18} /> Conservative model budget</Space>}>
        <Paragraph type="secondary">
          Calendar periods use Europe/Lisbon. Reserved work counts against both ceilings until terminal usage settles.
        </Paragraph>
        <div className="budget-grid">
          {budget ? (
            <>
              <BudgetCard title="Daily ceiling · €20" value={budget.daily} />
              <BudgetCard title="Monthly ceiling · €200" value={budget.monthly} />
            </>
          ) : null}
        </div>
      </Card>

      <Card title={<Space><ShieldCheck size={18} /> Recovery commissioning gates</Space>}>
        <Descriptions size="small" column={{ xs: 1, sm: 2 }}>
          <Descriptions.Item label="Latest completed backup">
            {credential?.recovery.backupCompletedAt
              ? new Date(credential.recovery.backupCompletedAt).toLocaleString()
              : "Required before activation"}
          </Descriptions.Item>
          <Descriptions.Item label="Latest restore rehearsal">
            {credential?.recovery.restoreRehearsalCompletedAt
              ? new Date(credential.recovery.restoreRehearsalCompletedAt).toLocaleString()
              : "Required before activation"}
          </Descriptions.Item>
        </Descriptions>
      </Card>
    </Space>
  );
}
