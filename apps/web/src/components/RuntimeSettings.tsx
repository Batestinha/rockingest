import { Button, Card, Descriptions, Form, Input, InputNumber, Select, Space, Switch, Tag, message } from "antd";
import { Network, RefreshCw, Save } from "lucide-react";
import type { JSX } from "react";
import { useEffect, useState } from "react";
import {
  fetchLlmUsageSummary,
  fetchRuntimeSettings,
  updateRuntimeSetting,
  type LlmUsageSummaryResponse,
  type RuntimeSettingsResponse
} from "../api/client";

type SettingsFormValues = {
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

export function RuntimeSettings(): JSX.Element {
  const [form] = Form.useForm<SettingsFormValues>();
  const [settings, setSettings] = useState<RuntimeSettingsResponse | null>(null);
  const [usage, setUsage] = useState<LlmUsageSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [usageLoading, setUsageLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const data = await fetchRuntimeSettings();
      setSettings(data);
      form.setFieldsValue({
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
        llmEstimatedImageTaskCostEur: data.effective.worker.llmEstimatedImageTaskCostEur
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

  useEffect(() => {
    void load();
    void loadUsage();
  }, []);

  const save = async (values: SettingsFormValues) => {
    setSaving(true);
    try {
      await updateRuntimeSetting({ key: "llm.provider", value: values.provider });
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
      if (values.openAiApiKey?.trim()) {
        await updateRuntimeSetting({
          key: "llm.openai.apiKey",
          value: values.openAiApiKey.trim(),
          sensitivity: "secret"
        });
      }
      await updateRuntimeSetting({ key: "worker.llmAssistMode", value: values.llmAssistMode });
      await updateRuntimeSetting({ key: "worker.llmMaxPagesPerRun", value: values.llmMaxPagesPerRun });
      await updateRuntimeSetting({ key: "worker.llmMaxTasksPerRun", value: values.llmMaxTasksPerRun });
      await updateRuntimeSetting({
        key: "worker.llmMinDeterministicConfidence",
        value: values.llmMinDeterministicConfidence
      });
      await updateRuntimeSetting({ key: "worker.llmRequestTimeoutSeconds", value: values.llmRequestTimeoutSeconds });
      await updateRuntimeSetting({ key: "worker.llmIncludeImages", value: values.llmIncludeImages });
      await updateRuntimeSetting({ key: "worker.llmReviewMode", value: values.llmReviewMode });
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
      message.success("Settings saved");
      form.setFieldValue("openAiApiKey", undefined);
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
        <Form form={form} layout="vertical" onFinish={(values) => void save(values)}>
          <div className="settings-grid">
            <Form.Item name="provider" label="Provider" rules={[{ required: true }]}>
              <Select
                options={[
                  { label: "Disabled", value: "disabled" },
                  { label: "OpenAI", value: "openai" },
                  { label: "Gemini", value: "gemini" },
                  { label: "Anthropic", value: "anthropic" }
                ]}
              />
            </Form.Item>
            <Form.Item name="openAiModel" label="OpenAI model">
              <Input />
            </Form.Item>
            <Form.Item name="openAiApiKey" label="OpenAI API key">
              <Input.Password placeholder={hasSecret(settings, "llm.openai.apiKey") ? "Configured" : ""} />
            </Form.Item>
            <Form.Item name="openAiCostCurrency" label="Cost currency" rules={[{ required: true }]}>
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
            <Form.Item name="llmAssistMode" label="Worker assist" rules={[{ required: true }]}>
              <Select
                options={[
                  { label: "Disabled", value: "disabled" },
                  { label: "Selective", value: "selective" },
                  { label: "All pages", value: "all_pages" }
                ]}
              />
            </Form.Item>
            <Form.Item name="llmMaxPagesPerRun" label="Max pages" rules={[{ required: true }]}>
              <InputNumber min={0} max={500} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMaxTasksPerRun" label="Max tasks" rules={[{ required: true }]}>
              <InputNumber min={0} max={500} className="full-width" />
            </Form.Item>
            <Form.Item name="llmMinDeterministicConfidence" label="Min confidence" rules={[{ required: true }]}>
              <InputNumber min={0} max={1} step={0.01} className="full-width" />
            </Form.Item>
            <Form.Item name="llmRequestTimeoutSeconds" label="Timeout seconds" rules={[{ required: true }]}>
              <InputNumber min={1} max={900} className="full-width" />
            </Form.Item>
            <Form.Item name="llmIncludeImages" label="Include images" valuePropName="checked">
              <Switch />
            </Form.Item>
            <Form.Item name="llmReviewMode" label="Runtime review" rules={[{ required: true }]}>
              <Select
                options={[
                  { label: "Disabled", value: "disabled" },
                  { label: "Selective", value: "selective" },
                  { label: "All pages", value: "all_pages" }
                ]}
              />
            </Form.Item>
            <Form.Item name="llmReviewMaxPagesPerRun" label="Review max pages" rules={[{ required: true }]}>
              <InputNumber min={0} max={500} className="full-width" />
            </Form.Item>
            <Form.Item name="llmReviewMinCandidateConfidence" label="Review min confidence" rules={[{ required: true }]}>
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
      <Card className="document-card" title="Tailscale" extra={<Tag>Compose</Tag>}>
        <Descriptions size="small" column={1}>
          <Descriptions.Item label="Service"><Space><Network size={15} /> tailscale</Space></Descriptions.Item>
          <Descriptions.Item label="Profile">tailscale</Descriptions.Item>
          <Descriptions.Item label="Target">console:8080</Descriptions.Item>
        </Descriptions>
      </Card>
    </Space>
  );
}
