import { Button, Checkbox, Form, Input, InputNumber, Select, Space, Typography } from "antd";
import { Plus, Trash2 } from "lucide-react";

function emptyValue(example: unknown): unknown {
  if (typeof example === "number") return 0;
  if (typeof example === "boolean") return false;
  if (Array.isArray(example)) return [];
  if (example && typeof example === "object") return Object.fromEntries(
    Object.entries(example).map(([key, value]) => [key, emptyValue(value)]));
  return "";
}

/** Keep the source value's structure and types visible during a cited correction. */
export function EvidenceValueEditor({ label, value, onChange }: {
  label: string; value: unknown; onChange: (value: unknown) => void;
}) {
  if (value === null || value === undefined) return <Select aria-label={label} value="unknown" className="full-width"
    options={[{ value: "unknown", label: "Unknown" }, { value: "text", label: "Enter text" },
      { value: "number", label: "Enter a number" }, { value: "boolean", label: "Choose yes or no" }]}
    onChange={(kind) => onChange(kind === "text" ? "" : kind === "number" ? 0 : kind === "boolean" ? false : null)} />;
  if (Array.isArray(value)) return <Space direction="vertical" className="full-width">
    {value.map((item, index) => <Space key={index} align="start" className="full-width">
      <Form.Item label={`Item ${index + 1}`} className="full-width">
        <EvidenceValueEditor label={`${label}, item ${index + 1}`} value={item}
          onChange={(next) => onChange(value.map((prior, at) => at === index ? next : prior))} />
      </Form.Item>
      <Button aria-label={`Remove ${label}, item ${index + 1}`} icon={<Trash2 size={15} />}
        onClick={() => onChange(value.filter((_, at) => at !== index))} />
    </Space>)}
    <Button icon={<Plus size={15} />} onClick={() => onChange([...value, emptyValue(value[0])])}>Add item</Button>
  </Space>;
  if (typeof value === "object") return <Space direction="vertical" className="full-width">
    {Object.entries(value).map(([key, item]) => <Form.Item key={key} label={key.replaceAll("_", " ")}>
      <EvidenceValueEditor label={`${label}, ${key}`} value={item} onChange={(next) => onChange({ ...value, [key]: next })} />
    </Form.Item>)}
  </Space>;
  return <Space direction="vertical" className="full-width">
    {typeof value === "boolean" ? <Select aria-label={label} className="full-width" value={value ? "yes" : "no"}
      options={[{ value: "yes", label: "Yes" }, { value: "no", label: "No" }]} onChange={(next) => onChange(next === "yes")} /> :
      typeof value === "number" ? <InputNumber aria-label={label} className="full-width" value={value}
        onChange={(next) => onChange(next)} /> :
        <Input.TextArea aria-label={label} autoSize={{ minRows: 1, maxRows: 6 }} value={String(value)}
          onChange={(event) => onChange(event.target.value)} />}
    <Checkbox checked={false} onChange={() => onChange(null)}><Typography.Text type="secondary">This value is unknown</Typography.Text></Checkbox>
  </Space>;
}
