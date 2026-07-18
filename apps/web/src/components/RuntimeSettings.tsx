import { Button, Card, Descriptions, Form, Input, InputNumber, Select, Space, Switch, Tag, message } from "antd";
import { ExternalLink, Network, RefreshCw, Save, ShieldAlert } from "lucide-react";
import type { JSX } from "react";
import { useEffect, useState } from "react";
import {
  fetchLlmUsageSummary,
  fetchRuntimeSettings,
  fetchTailscaleStatus,
  updateRuntimeSetting,
  type LlmUsageSummaryResponse,
  type RuntimeSettingsResponse,
  type TailscaleStatusResponse
} from "../api/client";
import { StatusSummary } from "./Workbench";

type SettingsFormValues = {
  automationSafeModeEnabled: boolean;
  automationSafeModeReason?: string;
  automationMaxHostLoad1m: number;
  automationMinAvailableMemoryMb: number;
  provider: string;
  openAiModel: string;
  openAiApiKey?: string;
  openAiCostCurrency: string;
  openAiInputCostPerMillionTokens?: number | null;
  openAiCachedInputCostPerMillionTokens?: number | null;
  openAiOutputCostPerMillionTokens?: number | null;
  monthlyBudgetEur: number;
  dailyBudgetEur: number;
  llmAssistMode: string;
  llmMaxPagesPerRun: number;
  llmMaxTasksPerRun: number;
  llmMinDeterministicConfidence: number;
  llmRequestTimeoutSeconds: number;
  llmIncludeImages: boolean;
  llmReviewMode: string;
  llmReviewMaxPagesPerRun: number;
  llmReviewIncludeImages: boolean;
  llmReviewMinCandidateConfidence: number;
  llmReviewMinFindingSeverity: string;
  llmMaxSpendPerRunEur: number;
  llmMaxSpendPerDocumentEur: number;
  llmMaxSpendPerTextPageEur: number;
  llmMaxSpendPerImagePageEur: number;
  llmEstimatedTextTaskCostEur: number;
  llmEstimatedImageTaskCostEur: number;
  renderedTableExtractionEnabled: boolean;
  renderedTableMaxPagesPerRun: number;
  renderedTableMaxRotationsPerPage: number;
  renderedTableSparseTextLineThreshold: number;
  autoPatchEnabled: boolean;
  autoPatchAutoQueueEligible: boolean;
  autoPatchAutoMergeEnabled: boolean;
  autoPatchLocalMergeEnabled: boolean;
  autoPatchAutoApproveLowRisk: boolean;
  autoPatchOpenPr: boolean;
  autoPatchShadowModeEnabled: boolean;
  autoPatchMaxRunsPerDay: number;
  autoPatchAllowedRiskLevel: string;
  autoPatchProvider: string;
  autoPatchModel: string;
  autoPatchBaseBranch: string;
  autoPatchPollIntervalSeconds: number;
};

function hasSecret(settings: RuntimeSettingsResponse | null, key: string): boolean {
  const entry = settings?.settings.find((item) => item.key === key);
  return Boolean(entry?.sensitivity === "secret" && entry.valueJson && typeof entry.valueJson === "object");
}

function formatNumber(value: number | null | undefined): string {
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(value ?? 0);
}

function formatMoney(value: number, currency: string): string {
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency: currency.toUpperCase(),
      maximumFractionDigits: 4
    }).format(value);
  } catch {
    return `${value.toFixed(4)} ${currency}`;
  }
}

function formatEstimatedCosts(costs: LlmUsageSummaryResponse["summary"]["estimatedCosts"]): string {
  if (!costs.length) {
    return "No estimate";
  }
  return costs.map((cost) => formatMoney(cost.amount, cost.currency)).join(" / ");
}

function tailscaleStateColor(state: TailscaleStatusResponse["state"] | undefined): string {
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

function label(value: string | null | undefined): string {
  return value?.trim() || "Unavailable";
}

export function RuntimeSettings(): JSX.Element {
  const [form] = Form.useForm<SettingsFormValues>();
  const [settings, setSettings] = useState<RuntimeSettingsResponse | null>(null);
  const [usage, setUsage] = useState<LlmUsageSummaryResponse | null>(null);
  const [tailscale, setTailscale] = useState<TailscaleStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [usageLoading, setUsageLoading] = useState(true);
  const [tailscaleLoading, setTailscaleLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const data = await fetchRuntimeSettings();
      setSettings(data);
      form.setFieldsValue({
        automationSafeModeEnabled: data.effective.automation.safeModeEnabled,
        automationSafeModeReason: data.effective.automation.safeModeReason ?? "",
        automationMaxHostLoad1m: data.effective.automation.maxHostLoad1m,
        automationMinAvailableMemoryMb: data.effective.automation.minAvailableMemoryMb,
        provider: data.effective.llm.provider,
        openAiModel: data.effective.llm.openAiModel,
        openAiCostCurrency: data.effective.llm.openAiPricing.currency,
        openAiInputCostPerMillionTokens: data.effective.llm.openAiPricing.inputCostPerMillionTokens ?? null,
        openAiCachedInputCostPerMillionTokens: data.effective.llm.openAiPricing.cachedInputCostPerMillionTokens ?? null,
        openAiOutputCostPerMillionTokens: data.effective.llm.openAiPricing.outputCostPerMillionTokens ?? null,
        monthlyBudgetEur: data.effective.llm.monthlyBudgetEur,
        dailyBudgetEur: data.effective.llm.dailyBudgetEur,
        llmAssistMode: data.effective.worker.llmAssistMode,
        llmMaxPagesPerRun: data.effective.worker.llmMaxPagesPerRun,
        llmMaxTasksPerRun: data.effective.worker.llmMaxTasksPerRun,
        llmMinDeterministicConfidence: data.effective.worker.llmMinDeterministicConfidence,
        llmRequestTimeoutSeconds: data.effective.worker.llmRequestTimeoutSeconds,
        llmIncludeImages: data.effective.worker.llmIncludeImages,
        llmReviewMode: data.effective.worker.llmReviewMode,
        llmReviewMaxPagesPerRun: data.effective.worker.llmReviewMaxPagesPerRun,
        llmReviewIncludeImages: data.effective.worker.llmReviewIncludeImages,
        llmReviewMinCandidateConfidence: data.effective.worker.llmReviewMinCandidateConfidence,
        llmReviewMinFindingSeverity: data.effective.worker.llmReviewMinFindingSeverity,
        llmMaxSpendPerRunEur: data.effective.worker.llmMaxSpendPerRunEur,
        llmMaxSpendPerDocumentEur: data.effective.worker.llmMaxSpendPerDocumentEur,
        llmMaxSpendPerTextPageEur: data.effective.worker.llmMaxSpendPerTextPageEur,
        llmMaxSpendPerImagePageEur: data.effective.worker.llmMaxSpendPerImagePageEur,
        llmEstimatedTextTaskCostEur: data.effective.worker.llmEstimatedTextTaskCostEur,
        llmEstimatedImageTaskCostEur: data.effective.worker.llmEstimatedImageTaskCostEur,
        renderedTableExtractionEnabled: data.effective.worker.renderedTableExtractionEnabled,
        renderedTableMaxPagesPerRun: data.effective.worker.renderedTableMaxPagesPerRun,
        renderedTableMaxRotationsPerPage: data.effective.worker.renderedTableMaxRotationsPerPage,
        renderedTableSparseTextLineThreshold: data.effective.worker.renderedTableSparseTextLineThreshold,
        autoPatchEnabled: data.effective.autoPatch.enabled,
        autoPatchAutoQueueEligible: data.effective.autoPatch.autoQueueEligible,
        autoPatchAutoMergeEnabled: data.effective.autoPatch.autoMergeEnabled,
        autoPatchLocalMergeEnabled: data.effective.autoPatch.localMergeEnabled,
        autoPatchAutoApproveLowRisk: data.effective.autoPatch.autoApproveLowRisk,
        autoPatchOpenPr: data.effective.autoPatch.openPr,
        autoPatchShadowModeEnabled: data.effective.autoPatch.shadowModeEnabled,
        autoPatchMaxRunsPerDay: data.effective.autoPatch.maxRunsPerDay,
        autoPatchAllowedRiskLevel: data.effective.autoPatch.allowedRiskLevel,
        autoPatchProvider: data.effective.autoPatch.provider,
        autoPatchModel: data.effective.autoPatch.model,
        autoPatchBaseBranch: data.effective.autoPatch.baseBranch,
        autoPatchPollIntervalSeconds: data.effective.autoPatch.pollIntervalSeconds
      });
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load settings");
    } finally {
      setLoading(false);
    }
  };

  const loadUsage = async () => {
    setUsageLoading(true);
    try {
      setUsage(await fetchLlmUsageSummary());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load LLM spend");
    } finally {
      setUsageLoading(false);
    }
  };

  const loadTailscale = async () => {
    setTailscaleLoading(true);
    try {
      setTailscale(await fetchTailscaleStatus());
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load Tailscale status");
    } finally {
      setTailscaleLoading(false);
    }
  };

  useEffect(() => {
    void load();
    void loadUsage();
    void loadTailscale();
  }, []);

  const save = async (values: SettingsFormValues) => {
    setSaving(true);
    try {
      await updateRuntimeSetting({ key: "automation.safeModeEnabled", value: values.automationSafeModeEnabled });
      await updateRuntimeSetting({ key: "automation.safeModeReason", value: values.automationSafeModeReason?.trim() ?? "" });
      await updateRuntimeSetting({ key: "automation.maxHostLoad1m", value: values.automationMaxHostLoad1m });
      await updateRuntimeSetting({ key: "automation.minAvailableMemoryMb", value: values.automationMinAvailableMemoryMb });
      await updateRuntimeSetting({ key: "llm.provider", value: "disabled" });
      await updateRuntimeSetting({ key: "llm.openai.model", value: values.openAiModel || "gpt-5.6" });
      await updateRuntimeSetting({ key: "llm.openai.pricing.currency", value: values.openAiCostCurrency || "usd" });
      await updateRuntimeSetting({
        key: "llm.openai.pricing.inputCostPerMillionTokens",
        value: values.openAiInputCostPerMillionTokens ?? null
      });
      await updateRuntimeSetting({
        key: "llm.openai.pricing.cachedInputCostPerMillionTokens",
        value: values.openAiCachedInputCostPerMillionTokens ?? null
      });
      await updateRuntimeSetting({
        key: "llm.openai.pricing.outputCostPerMillionTokens",
        value: values.openAiOutputCostPerMillionTokens ?? null
      });
      await updateRuntimeSetting({ key: "llm.monthlyBudgetEur", value: values.monthlyBudgetEur });
      await updateRuntimeSetting({ key: "llm.dailyBudgetEur", value: values.dailyBudgetEur });
      await updateRuntimeSetting({ key: "worker.llmAssistMode", value: "disabled" });
      await updateRuntimeSetting({ key: "worker.llmMaxPagesPerRun", value: values.llmMaxPagesPerRun });
      await updateRuntimeSetting({ key: "worker.llmMaxTasksPerRun", value: values.llmMaxTasksPerRun });
      await updateRuntimeSetting({
        key: "worker.llmMinDeterministicConfidence",
        value: values.llmMinDeterministicConfidence
      });
      await updateRuntimeSetting({ key: "worker.llmRequestTimeoutSeconds", value: values.llmRequestTimeoutSeconds });
      await updateRuntimeSetting({ key: "worker.llmIncludeImages", value: values.llmIncludeImages });
      await updateRuntimeSetting({ key: "worker.llmReviewMode", value: "disabled" });
      await updateRuntimeSetting({ key: "worker.llmReviewMaxPagesPerRun", value: values.llmReviewMaxPagesPerRun });
      await updateRuntimeSetting({ key: "worker.llmReviewIncludeImages", value: values.llmReviewIncludeImages });
      await updateRuntimeSetting({
        key: "worker.llmReviewMinCandidateConfidence",
        value: values.llmReviewMinCandidateConfidence
      });
      await updateRuntimeSetting({
        key: "worker.llmReviewMinFindingSeverity",
        value: values.llmReviewMinFindingSeverity
      });
      await updateRuntimeSetting({ key: "worker.llmMaxSpendPerRunEur", value: values.llmMaxSpendPerRunEur });
      await updateRuntimeSetting({ key: "worker.llmMaxSpendPerDocumentEur", value: values.llmMaxSpendPerDocumentEur });
      await updateRuntimeSetting({ key: "worker.llmMaxSpendPerTextPageEur", value: values.llmMaxSpendPerTextPageEur });
      await updateRuntimeSetting({ key: "worker.llmMaxSpendPerImagePageEur", value: values.llmMaxSpendPerImagePageEur });
      await updateRuntimeSetting({ key: "worker.llmEstimatedTextTaskCostEur", value: values.llmEstimatedTextTaskCostEur });
      await updateRuntimeSetting({ key: "worker.llmEstimatedImageTaskCostEur", value: values.llmEstimatedImageTaskCostEur });
      await updateRuntimeSetting({ key: "worker.renderedTableExtractionEnabled", value: values.renderedTableExtractionEnabled });
      await updateRuntimeSetting({ key: "worker.renderedTableMaxPagesPerRun", value: values.renderedTableMaxPagesPerRun });
      await updateRuntimeSetting({ key: "worker.renderedTableMaxRotationsPerPage", value: values.renderedTableMaxRotationsPerPage });
      await updateRuntimeSetting({
        key: "worker.renderedTableSparseTextLineThreshold",
        value: values.renderedTableSparseTextLineThreshold
      });
      await updateRuntimeSetting({ key: "autoPatch.enabled", value: values.autoPatchEnabled });
      await updateRuntimeSetting({ key: "autoPatch.autoQueueEligible", value: values.autoPatchAutoQueueEligible });
      await updateRuntimeSetting({ key: "autoPatch.autoMergeEnabled", value: values.autoPatchAutoMergeEnabled });
      await updateRuntimeSetting({ key: "autoPatch.localMergeEnabled", value: values.autoPatchLocalMergeEnabled });
      await updateRuntimeSetting({ key: "autoPatch.autoApproveLowRisk", value: values.autoPatchAutoApproveLowRisk });
      await updateRuntimeSetting({ key: "autoPatch.openPr", value: values.autoPatchOpenPr });
      await updateRuntimeSetting({ key: "autoPatch.shadowModeEnabled", value: values.autoPatchShadowModeEnabled });
      await updateRuntimeSetting({ key: "autoPatch.maxRunsPerDay", value: values.autoPatchMaxRunsPerDay });
      await updateRuntimeSetting({ key: "autoPatch.allowedRiskLevel", value: values.autoPatchAllowedRiskLevel });
      await updateRuntimeSetting({ key: "autoPatch.provider", value: values.autoPatchProvider });
      await updateRuntimeSetting({ key: "autoPatch.model", value: values.autoPatchModel?.trim() ?? "" });
      await updateRuntimeSetting({ key: "autoPatch.baseBranch", value: values.autoPatchBaseBranch || "main" });
      await updateRuntimeSetting({ key: "autoPatch.pollIntervalSeconds", value: values.autoPatchPollIntervalSeconds });
      message.success("Settings saved");
      await load();
      await loadUsage();
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not save settings");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Space direction="vertical" size="middle" className="full-width">
      <Card className="document-card" title="Runtime Settings" loading={loading}>
        {settings ? (
          <StatusSummary
            title="Operational Impact"
            status={settings.effective.automation.safeModeEnabled ? "automation paused" : "automation active"}
            tone={settings.effective.automation.safeModeEnabled ? "danger" : "success"}
            description={
              settings.effective.automation.safeModeEnabled
                ? settings.effective.automation.safeModeReason || "Safe mode is enabled; autonomous campaign advancement is paused."
                : "Autonomous campaign advancement can run subject to host pressure, budgets, and queue state."
            }
            facts={[
              { label: "Max host load", value: settings.effective.automation.maxHostLoad1m },
              { label: "Min memory", value: `${settings.effective.automation.minAvailableMemoryMb} MB` },
              { label: "Auto patch", value: settings.effective.autoPatch.enabled ? "enabled" : "disabled" },
              { label: "Patch risk cap", value: settings.effective.autoPatch.allowedRiskLevel },
              { label: "Daily budget", value: `${settings.effective.llm.dailyBudgetEur} EUR` },
              { label: "Rendered tables", value: settings.effective.worker.renderedTableExtractionEnabled ? "enabled" : "disabled" }
            ]}
          />
        ) : null}
        <Form form={form} layout="vertical" onFinish={(values) => void save(values)}>
          <div className="settings-section-heading">
            <Space size="small" wrap>
              <ShieldAlert size={15} />
              <span>Automation Safety</span>
              <Tag color={settings?.effective.automation.safeModeEnabled ? "red" : "green"}>
                {settings?.effective.automation.safeModeEnabled ? "Paused" : "Active"}
              </Tag>
            </Space>
          </div>
          <div className="settings-grid">
            <Form.Item name="automationSafeModeEnabled" label="Safe mode" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="automationSafeModeReason" label="Safe mode reason">
              <Input />
            </Form.Item>
            <Form.Item name="automationMaxHostLoad1m" label="Max 1m load" rules={[{ required: true }]}>
              <InputNumber min={0} max={256} step={0.5} className="full-width" />
            </Form.Item>
            <Form.Item name="automationMinAvailableMemoryMb" label="Min available MB" rules={[{ required: true }]}>
              <InputNumber min={0} step={128} className="full-width" />
            </Form.Item>
            <Form.Item label="Provider">
              <Tag>Codex-local artifacts only</Tag>
            </Form.Item>
            <Form.Item name="openAiModel" label="Legacy usage model label">
              <Input disabled />
            </Form.Item>
            <Form.Item name="openAiCostCurrency" label="Usage currency" rules={[{ required: true }]}>
              <Input />
            </Form.Item>
            <Form.Item name="openAiInputCostPerMillionTokens" label="Input / 1M tokens">
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="openAiCachedInputCostPerMillionTokens" label="Cached input / 1M">
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="openAiOutputCostPerMillionTokens" label="Output / 1M tokens">
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="monthlyBudgetEur" label="Monthly budget EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={1} className="full-width" />
            </Form.Item>
            <Form.Item name="dailyBudgetEur" label="Daily budget EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.5} className="full-width" />
            </Form.Item>
            <Form.Item label="Worker model calls">
              <Tag>Disabled</Tag>
            </Form.Item>
            <Form.Item name="llmMaxPagesPerRun" label="Max pages" rules={[{ required: true }]}>
              <InputNumber min={0} max={500} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMaxTasksPerRun" label="Max tasks" rules={[{ required: true }]}>
              <InputNumber min={0} max={500} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMinDeterministicConfidence" label="Legacy parser score threshold" rules={[{ required: true }]}>
              <InputNumber min={0} max={1} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="llmRequestTimeoutSeconds" label="Timeout seconds" rules={[{ required: true }]}>
              <InputNumber min={1} max={900} className="full-width" />
            </Form.Item>
            <Form.Item name="llmIncludeImages" label="Include images" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item label="Runtime model review">
              <Tag>Disabled</Tag>
            </Form.Item>
            <Form.Item name="llmReviewMaxPagesPerRun" label="Review max pages" rules={[{ required: true }]}>
              <InputNumber min={0} max={500} className="full-width" />
            </Form.Item>
            <Form.Item name="llmReviewMinCandidateConfidence" label="Legacy review score threshold" rules={[{ required: true }]}>
              <InputNumber min={0} max={1} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="llmReviewMinFindingSeverity" label="Review severity" rules={[{ required: true }]}>
              <Select
                options={[
                  { label: "Low", value: "low" },
                  { label: "Medium", value: "medium" },
                  { label: "High", value: "high" }
                ]}
              />
            </Form.Item>
            <Form.Item name="llmReviewIncludeImages" label="Review images" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="llmMaxSpendPerRunEur" label="Run budget EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.25} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMaxSpendPerDocumentEur" label="Document budget EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.25} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMaxSpendPerTextPageEur" label="Text page budget EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMaxSpendPerImagePageEur" label="Image page budget EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="llmEstimatedTextTaskCostEur" label="Text task estimate EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="llmEstimatedImageTaskCostEur" label="Image task estimate EUR" rules={[{ required: true }]}>
              <InputNumber min={0} step={0.01} className="full-width" />
            </Form.Item>
          </div>
          <Card size="small" title="Rendered Tables" className="settings-subcard">
            <div className="settings-grid">
              <Form.Item name="renderedTableExtractionEnabled" label="Extractor enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="renderedTableMaxPagesPerRun" label="Max pages/run" rules={[{ required: true }]}>
                <InputNumber min={0} max={500} className="full-width" />
              </Form.Item>
              <Form.Item name="renderedTableMaxRotationsPerPage" label="Max rotations/page" rules={[{ required: true }]}>
                <InputNumber min={1} max={4} className="full-width" />
              </Form.Item>
              <Form.Item name="renderedTableSparseTextLineThreshold" label="Sparse text line threshold" rules={[{ required: true }]}>
                <InputNumber min={0} max={300} className="full-width" />
              </Form.Item>
            </div>
          </Card>
          <Card size="small" title="Auto Patch" className="settings-subcard">
            <div className="settings-grid">
              <Form.Item name="autoPatchEnabled" label="Worker enabled" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="autoPatchAutoQueueEligible" label="Auto-queue eligible" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="autoPatchProvider" label="Patch provider" rules={[{ required: true }]}>
                <Select
                  options={[
                    { label: "Disabled", value: "disabled" },
                    { label: "Codex local", value: "codex_local" }
                  ]}
                />
              </Form.Item>
              <Form.Item name="autoPatchModel" label="Patch model label">
                <Input />
              </Form.Item>
              <Form.Item name="autoPatchBaseBranch" label="Base branch" rules={[{ required: true }]}>
                <Input />
              </Form.Item>
              <Form.Item name="autoPatchAllowedRiskLevel" label="Max risk" rules={[{ required: true }]}>
                <Select
                  options={[
                    { label: "Low", value: "low" },
                    { label: "Medium", value: "medium" },
                    { label: "High", value: "high" }
                  ]}
                />
              </Form.Item>
              <Form.Item name="autoPatchMaxRunsPerDay" label="Max runs/day" rules={[{ required: true }]}>
                <InputNumber min={0} max={50} className="full-width" />
              </Form.Item>
              <Form.Item name="autoPatchPollIntervalSeconds" label="Poll seconds" rules={[{ required: true }]}>
                <InputNumber min={1} max={3600} className="full-width" />
              </Form.Item>
              <Form.Item name="autoPatchOpenPr" label="Open PRs" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="autoPatchLocalMergeEnabled" label="Local merge" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="autoPatchAutoMergeEnabled" label="Auto-merge" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="autoPatchAutoApproveLowRisk" label="Auto-approve low risk" valuePropName="checked">
                <Switch />
              </Form.Item>
              <Form.Item name="autoPatchShadowModeEnabled" label="Shadow reports" valuePropName="checked">
                <Switch />
              </Form.Item>
            </div>
          </Card>
          <Button type="primary" htmlType="submit" icon={<Save size={15} />} loading={saving}>Save</Button>
        </Form>
      </Card>
      <Card
        className="document-card"
        title="LLM Spend"
        loading={usageLoading}
        extra={<Button icon={<RefreshCw size={15} />} onClick={() => void loadUsage()}>Refresh</Button>}
      >
        <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3 }}>
          <Descriptions.Item label="Requests">{usage?.summary.requestCount ?? 0}</Descriptions.Item>
          <Descriptions.Item label="Input tokens">{formatNumber(usage?.summary.inputTokens)}</Descriptions.Item>
          <Descriptions.Item label="Cached input">{formatNumber(usage?.summary.cachedInputTokens)}</Descriptions.Item>
          <Descriptions.Item label="Output tokens">{formatNumber(usage?.summary.outputTokens)}</Descriptions.Item>
          <Descriptions.Item label="Reasoning tokens">{formatNumber(usage?.summary.reasoningTokens)}</Descriptions.Item>
          <Descriptions.Item label="Estimated spend">{formatEstimatedCosts(usage?.summary.estimatedCosts ?? [])}</Descriptions.Item>
        </Descriptions>
        <div className="usage-breakdown">
          {(usage?.byTask ?? []).slice(0, 6).map((item) => (
            <div className="usage-row" key={`${item.task}-${item.provider}-${item.model ?? "model"}-${item.currency ?? "none"}`}>
              <Space size="small" wrap>
                <Tag>{item.task}</Tag>
                <span>{item.model ?? item.provider}</span>
              </Space>
              <span>{formatNumber(item.totalTokens)} tokens</span>
              <span>{item.currency ? formatMoney(item.estimatedCostAmount, item.currency) : "No estimate"}</span>
            </div>
          ))}
        </div>
      </Card>
      <Card
        className="document-card"
        title="Tailscale"
        loading={tailscaleLoading}
        extra={(
          <Space>
            <Tag color={tailscaleStateColor(tailscale?.state)}>{tailscale?.state ?? "unknown"}</Tag>
            <Button icon={<RefreshCw size={15} />} onClick={() => void loadTailscale()}>Refresh</Button>
          </Space>
        )}
      >
        <Descriptions size="small" column={1}>
          <Descriptions.Item label="Service"><Space><Network size={15} /> tailscale</Space></Descriptions.Item>
          <Descriptions.Item label="Hostname">{label(tailscale?.hostname)}</Descriptions.Item>
          <Descriptions.Item label="Tailnet">{label(tailscale?.tailnet)}</Descriptions.Item>
          <Descriptions.Item label="Backend">{label(tailscale?.backendState)}</Descriptions.Item>
          <Descriptions.Item label="Address">{label(tailscale?.tailscaleIp)}</Descriptions.Item>
          <Descriptions.Item label="Target">{label(tailscale?.serveTarget)}</Descriptions.Item>
          <Descriptions.Item label="Updated">{label(tailscale?.lastUpdatedAt)}</Descriptions.Item>
          {tailscale?.tailscaleUrl ? (
            <Descriptions.Item label="URL"><a href={tailscale.tailscaleUrl}>{tailscale.tailscaleUrl}</a></Descriptions.Item>
          ) : null}
          {tailscale?.errorMessage ? (
            <Descriptions.Item label="Status"><span>{tailscale.errorMessage}</span></Descriptions.Item>
          ) : null}
        </Descriptions>
        {tailscale?.loginUrl ? (
          <Button
            type="primary"
            icon={<ExternalLink size={15} />}
            href={tailscale.loginUrl}
            target="_blank"
            rel="noreferrer"
          >
            Open Tailscale Login
          </Button>
        ) : null}
      </Card>
    </Space>
  );
}
