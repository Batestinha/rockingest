import { Alert, App, Button, InputNumber, Select, Space, Typography } from "antd";
import { Scissors } from "lucide-react";
import { useEffect, useState } from "react";
import { EvidenceImageEditor, type ImagePoint } from "./EvidenceImageEditor.js";
import { evidenceApi, EVIDENCE_API } from "./evidenceApi.js";

export function SourceCropEditor({ sourceDocumentId, onCreated }: { sourceDocumentId: string; onCreated: (assetId: string) => Promise<void> }) {
  const { message } = App.useApp();
  const [pages, setPages] = useState<Awaited<ReturnType<typeof evidenceApi.sourcePages>>["pages"]>([]);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [pageId, setPageId] = useState<string>();
  const [size, setSize] = useState<ImagePoint>();
  const [corners, setCorners] = useState<ImagePoint[]>([]);
  const [rectangle, setRectangle] = useState({ x: 0, y: 0, width: 0, height: 0 });
  const [orientation, setOrientation] = useState(0);
  const [busy, setBusy] = useState(false);
  const run = async (action: () => Promise<void>) => { setBusy(true); try { await action(); } catch (error) { void message.error(error instanceof Error ? error.message : "Could not create the source crop."); } finally { setBusy(false); } };
  const load = async (nextOffset: number) => {
    const result = await evidenceApi.sourcePages(sourceDocumentId, nextOffset); setPages((current) => nextOffset ? [...current, ...result.pages] : result.pages); setMore(result.pages.length === 50); setOffset(nextOffset);
  };
  useEffect(() => { setPageId(undefined); setSize(undefined); void run(() => load(0)); }, [sourceDocumentId]);
  useEffect(() => {
    setSize(undefined); setCorners([]); setRectangle({ x: 0, y: 0, width: 0, height: 0 });
    if (!pageId) return;
    const image = new Image(); let active = true;
    image.onload = () => { if (active) setSize([image.naturalWidth, image.naturalHeight]); };
    image.onerror = () => { if (active) void message.error("The source page image is unavailable."); };
    image.src = `${EVIDENCE_API}/source-pages/${pageId}/image`;
    return () => { active = false; };
  }, [pageId]);
  const pick = (point: ImagePoint) => {
    if (!size) return;
    const next = corners.length === 1 ? [corners[0]!, point] : [point]; setCorners(next);
    if (next.length === 2) {
      const x = Math.floor(Math.min(next[0]![0], next[1]![0]) * size[0]);
      const y = Math.floor(Math.min(next[0]![1], next[1]![1]) * size[1]);
      setRectangle({ x, y, width: Math.ceil(Math.max(next[0]![0], next[1]![0]) * size[0]) - x, height: Math.ceil(Math.max(next[0]![1], next[1]![1]) * size[1]) - y });
    }
  };
  const valid = size && rectangle.width > 0 && rectangle.height > 0 && rectangle.x + rectangle.width <= size[0] && rectangle.y + rectangle.height <= size[1];
  const points: ImagePoint[] = size ? [[rectangle.x / size[0], rectangle.y / size[1]], [(rectangle.x + rectangle.width) / size[0], rectangle.y / size[1]], [(rectangle.x + rectangle.width) / size[0], (rectangle.y + rectangle.height) / size[1]], [rectangle.x / size[0], (rectangle.y + rectangle.height) / size[1]], [rectangle.x / size[0], rectangle.y / size[1]]] : [];
  return <Space direction="vertical" className="full-width" size="middle">
    <Alert type="info" showIcon message="Create an immutable source crop" description="Select opposite corners around the source topo, map, or legend. The original page and exact crop transform remain recorded. A separate Asset Stamp reviews the result and its permitted use." />
    <Select className="full-width" aria-label="Source page to crop" value={pageId} onChange={setPageId} options={pages.map((page) => ({ value: page.id, label: `Page ${page.pageNumber}` }))} placeholder="Choose a rendered source page" />
    {more ? <Button loading={busy} onClick={() => void run(() => load(offset + 50))}>Load more source pages</Button> : null}
    {size && pageId ? <EvidenceImageEditor imageUrl={`${EVIDENCE_API}/source-pages/${pageId}/image`} width={size[0]} height={size[1]} overlays={valid ? [{ id: "crop", label: "Source crop", paths: [points], closed: true }] : []} onPick={pick} markers={corners.length === 1 ? [{ id: "start", point: corners[0]!, label: "First corner" }] : []} /> : null}
    <Space wrap>{(["x", "y", "width", "height"] as const).map((key) => <Space direction="vertical" key={key}><Typography.Text>{key} (pixels)</Typography.Text><InputNumber aria-label={`Crop ${key}`} min={0} precision={0} value={rectangle[key]} onChange={(value) => setRectangle((current) => ({ ...current, [key]: value ?? 0 }))} /></Space>)}
      <Space direction="vertical"><Typography.Text>Clockwise rotation</Typography.Text><Select aria-label="Crop rotation" value={orientation} onChange={setOrientation} options={[0, 90, 180, 270].map((value) => ({ value, label: `${value}°` }))} /></Space></Space>
    <Button type="primary" icon={<Scissors size={16} />} disabled={!valid || !pageId} loading={busy} onClick={() => void run(async () => {
      const result = await evidenceApi.crop(pageId!, { requestId: crypto.randomUUID(), rectangle, orientationDegrees: orientation }); await onCreated(String(result.assetId)); void message.success("Source crop recorded. Review its exact pixels and permitted use next.");
    })}>Create source crop</Button>
  </Space>;
}
