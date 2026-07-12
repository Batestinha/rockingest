import { Button, Card, Descriptions, Form, Input, InputNumber, Select, Space, Switch, Tag, message } from "antd";
import { Network, Save } from "lucide-react";
import type { JSX } from "react";
import { useEffect, useState } from "react";
import { fetchRuntimeSettings, updateRuntimeSetting, type RuntimeSettingsResponse } from "../api/client";

type SettingsFormValues = {
  provider: string;
  openAiModel: string;
  openAiApiKey?: string;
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
};

function hasSecret(settings: RuntimeSettingsResponse | null, key: string): boolean {
  const entry = settings?.settings.find((item) => item.key === key);
  return Boolean(entry?.sensitivity === "secret" && entry.valueJson && typeof entry.valueJson === "object");
}

export function RuntimeSettings(): JSX.Element {
  const [form] = Form.useForm<SettingsFormValues>();
  const [settings, setSettings] = useState<RuntimeSettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const data = await fetchRuntimeSettings();
      setSettings(data);
      form.setFieldsValue({
        provider: data.effective.llm.provider,
        openAiModel: data.effective.llm.openAiModel,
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
        llmReviewMinFindingSeverity: data.effective.worker.llmReviewMinFindingSeverity
      });
    } catch (error) {
      message.error(error instanceof Error ? error.message : "Could not load settings");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const save = async (values: SettingsFormValues) => {
    setSaving(true);
    try {
      await updateRuntimeSetting({ key: "llm.provider", value: values.provider });
      await updateRuntimeSetting({ key: "llm.openai.model", value: values.openAiModel || "gpt-5.6" });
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
      message.success("Settings saved");
      form.setFieldValue("openAiApiKey", undefined);
      await load();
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
          </div>
          <Button type="primary" htmlType="submit" icon={<Save size={15} />} loading={saving}>Save</Button>
        </Form>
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
