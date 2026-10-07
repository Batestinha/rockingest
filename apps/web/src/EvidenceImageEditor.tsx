import { Alert, Button, Segmented, Space, Typography } from "antd";
import { Maximize, Minus, Plus, Undo2 } from "lucide-react";
import { useRef, useState, type PointerEvent } from "react";

export type ImagePoint = [number, number];
export interface ImageOverlay {
  id: string;
  label: string;
  paths: ImagePoint[][];
  anchor?: ImagePoint | undefined;
  point?: ImagePoint | undefined;
  closed?: boolean | undefined;
  rejected?: boolean | undefined;
  dashed?: boolean | undefined;
  observedLabelBox?: { x: number; y: number; width: number; height: number } | undefined;
  arrows?: ImagePoint[] | undefined;
}
type Tool = "inspect" | "line" | "polygon" | "point" | "label" | "pick" | "box" | "arrow";
interface Props {
  imageUrl: string;
  width: number;
  height: number;
  overlays: ImageOverlay[];
  selectedId?: string | undefined;
  onSelect?: ((id: string) => void) | undefined;
  onGeometry?: ((id: string, paths: ImagePoint[][], point?: ImagePoint) => void) | undefined;
  onAnchor?: ((id: string, point: ImagePoint) => void) | undefined;
  onLabelBox?: ((id: string, box: NonNullable<ImageOverlay["observedLabelBox"]>) => void) | undefined;
  onArrow?: ((id: string, point: ImagePoint) => void) | undefined;
  onDraw?: ((kind: "line" | "polygon" | "point", points: ImagePoint[]) => void) | undefined;
  onPick?: ((point: ImagePoint) => void) | undefined;
  allowPolygon?: boolean | undefined;
  allowPoint?: boolean | undefined;
  markers?: Array<{ id: string; point: ImagePoint; label: string }> | undefined;
}
export const clampImagePoint = (point: ImagePoint): ImagePoint => point.map((value) => Math.max(0, Math.min(1, value))) as ImagePoint;
export function replaceImageVertex(paths: ImagePoint[][], pathIndex: number, vertexIndex: number, point: ImagePoint, closed: boolean): ImagePoint[][] {
  return paths.map((path, index) => {
    if (index !== pathIndex) return path;
    const next = path.map((vertex, offset) => offset === vertexIndex ? clampImagePoint(point) : vertex);
    if (closed && next.length > 1) {
      if (vertexIndex === 0) next[next.length - 1] = next[0]!;
      else if (vertexIndex === next.length - 1) next[0] = next[next.length - 1]!;
    }
    return next;
  });
}

/** Geometry stays in the source image's normalized coordinates at every zoom. */
export function EvidenceImageEditor(props: Props) {
  const { width, height, overlays, selectedId } = props;
  const svg = useRef<SVGSVGElement>(null);
  const [tool, setTool] = useState<Tool>(props.onPick ? "pick" : "inspect");
  const [draft, setDraft] = useState<ImagePoint[]>([]);
  const [zoom, setZoom] = useState(1);
  const [origin, setOrigin] = useState<ImagePoint>([0, 0]);
  const [failed, setFailed] = useState(false);
  const drag = useRef<{ id: string; path: number; vertex: number; point?: boolean } | null>(null);
  const pan = useRef<{ client: ImagePoint; origin: ImagePoint } | null>(null);
  const selected = overlays.find((item) => item.id === selectedId);
  const toPoint = (event: PointerEvent<SVGElement>): ImagePoint => {
    const matrix = svg.current?.getScreenCTM();
    if (!matrix) return [0, 0];
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    return clampImagePoint([point.x / width, point.y / height]);
  };
  const changeZoom = (next: number) => {
    const bounded = Math.max(1, Math.min(12, next));
    setOrigin(([x, y]) => [Math.max(0, Math.min(1 - 1 / bounded, x + (1 / zoom - 1 / bounded) / 2)), Math.max(0, Math.min(1 - 1 / bounded, y + (1 / zoom - 1 / bounded) / 2))]);
    setZoom(bounded);
  };
  const finish = () => {
    const minimum = tool === "polygon" ? 3 : 2;
    if ((tool !== "line" && tool !== "polygon") || draft.length < minimum) return;
    props.onDraw?.(tool, tool === "polygon" ? [...draft, draft[0]!] : draft);
    setDraft([]); setTool("inspect");
  };
  const pointerDown = (event: PointerEvent<SVGSVGElement>) => {
    if (event.button !== 0) return;
    if (event.shiftKey) {
      event.currentTarget.setPointerCapture(event.pointerId);
      pan.current = { client: [event.clientX, event.clientY], origin }; return;
    }
    const point = toPoint(event);
    if (tool === "pick") props.onPick?.(point);
    else if (tool === "label" && selectedId) { props.onAnchor?.(selectedId, point); setTool("inspect"); }
    else if (tool === "arrow" && selectedId) { props.onArrow?.(selectedId, point); setTool("inspect"); }
    else if (tool === "box" && selectedId) {
      if (!draft[0]) setDraft([point]);
      else { const first = draft[0]; props.onLabelBox?.(selectedId, { x: Math.min(first[0], point[0]), y: Math.min(first[1], point[1]), width: Math.abs(first[0] - point[0]), height: Math.abs(first[1] - point[1]) }); setDraft([]); setTool("inspect"); }
    }
    else if (tool === "point") { props.onDraw?.("point", [point]); setTool("inspect"); }
    else if ((tool === "line" || tool === "polygon") && draft.length < (tool === "polygon" ? 511 : 512)) setDraft((current) => [...current, point]);
  };
  const move = (event: PointerEvent<SVGSVGElement>) => {
    if (pan.current && svg.current) {
      const rect = svg.current.getBoundingClientRect(); const start = pan.current;
      setOrigin([Math.max(0, Math.min(1 - 1 / zoom, start.origin[0] - (event.clientX - start.client[0]) / (rect.width * zoom))), Math.max(0, Math.min(1 - 1 / zoom, start.origin[1] - (event.clientY - start.client[1]) / (rect.height * zoom)))]);
    } else if (drag.current) {
      const current = drag.current; const overlay = overlays.find((item) => item.id === current.id);
      if (overlay) props.onGeometry?.(current.id, current.point ? overlay.paths : replaceImageVertex(overlay.paths, current.path, current.vertex, toPoint(event), overlay.closed === true), current.point ? toPoint(event) : overlay.point);
    }
  };
  const startVertex = (event: PointerEvent<SVGCircleElement>, overlay: ImageOverlay, path: number, vertex: number, point = false) => {
    if (tool !== "inspect" || !props.onGeometry) return;
    event.stopPropagation(); svg.current?.setPointerCapture(event.pointerId);
    drag.current = { id: overlay.id, path, vertex, point }; props.onSelect?.(overlay.id);
  };
  const stop = () => { drag.current = null; pan.current = null; };
  const radius = Math.max(width, height) / (130 * zoom);
  const points = (path: ImagePoint[]) => path.map(([x, y]) => `${x * width},${y * height}`).join(" ");
  return <Space direction="vertical" className="full-width">
    <Space wrap>
      <Segmented<Tool> aria-label="Image editing tool" value={tool} onChange={(value) => { setTool(value); setDraft([]); }} options={[
        { value: "inspect", label: props.onGeometry ? "Inspect / move points" : "Inspect" },
        ...(props.onDraw ? [{ value: "line" as const, label: "Draw line" }, ...(props.allowPolygon ? [{ value: "polygon" as const, label: "Draw boundary" }] : []), ...(props.allowPoint ? [{ value: "point" as const, label: "Add point" }] : [])] : []),
        ...(props.onAnchor ? [{ value: "label" as const, label: "Place label", disabled: !selected }] : []),
        ...(props.onLabelBox ? [{ value: "box" as const, label: "Label box", disabled: !selected }] : []),
        ...(props.onArrow ? [{ value: "arrow" as const, label: "Mark source arrow", disabled: !selected }] : []),
        ...(props.onPick ? [{ value: "pick" as const, label: "Pick image anchor" }] : [])
      ]} />
      <Button aria-label="Zoom in" icon={<Plus size={16} />} disabled={zoom >= 12} onClick={() => changeZoom(zoom * 1.5)} />
      <Button aria-label="Zoom out" icon={<Minus size={16} />} disabled={zoom <= 1} onClick={() => changeZoom(zoom / 1.5)} />
      <Button aria-label="Fit source image" icon={<Maximize size={16} />} onClick={() => { setZoom(1); setOrigin([0, 0]); }} />
      {draft.length ? <><Button icon={<Undo2 size={16} />} onClick={() => setDraft((value) => value.slice(0, -1))}>Undo point</Button><Button type="primary" disabled={draft.length < (tool === "polygon" ? 3 : 2)} onClick={finish}>Finish {tool}</Button><Button onClick={() => setDraft([])}>Discard drawing</Button></> : null}
    </Space>
    {failed ? <Alert type="error" message="Source image could not be loaded. Refresh your session and reload the evidence." /> : null}
    <svg ref={svg} className="evidence-image-editor" aria-label={props.onGeometry ? "Source image and editable evidence geometry" : "Source image and extracted evidence"} role="img"
      viewBox={`${origin[0] * width} ${origin[1] * height} ${width / zoom} ${height / zoom}`} style={{ aspectRatio: `${width}/${height}` }}
      onPointerDown={pointerDown} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop} onLostPointerCapture={stop}>
      <image href={props.imageUrl} x={0} y={0} width={width} height={height} onError={() => setFailed(true)} />
      {overlays.map((overlay) => <g key={overlay.id} opacity={overlay.rejected ? 0.35 : 1} onPointerDown={(event) => {
        if (tool === "inspect" && !event.shiftKey) { event.stopPropagation(); props.onSelect?.(overlay.id); }
      }}>
        {overlay.observedLabelBox ? <rect x={overlay.observedLabelBox.x * width} y={overlay.observedLabelBox.y * height} width={overlay.observedLabelBox.width * width} height={overlay.observedLabelBox.height * height} fill="none" stroke="#21e2ff" strokeWidth={2} strokeDasharray="4 3" vectorEffect="non-scaling-stroke" /> : null}
        {overlay.arrows?.map((point, index) => <g key={`arrow:${index}`}><circle cx={point[0] * width} cy={point[1] * height} r={radius * 1.1} fill="none" stroke="#9c55e5" strokeWidth={2} vectorEffect="non-scaling-stroke" /><text x={point[0] * width + radius * 1.5} y={point[1] * height} fontSize={radius * 1.6} fill="#fff" stroke="#111" strokeWidth={radius * 0.25} paintOrder="stroke">Arrow {index + 1}</text></g>)}
        {overlay.paths.map((path, index) => <polyline key={index} points={points(path)} fill={overlay.closed ? "#008b7d22" : "none"} stroke={overlay.id === selectedId ? "#ffcc00" : "#e54b35"} strokeWidth={overlay.id === selectedId ? 4 : 2.5} strokeDasharray={overlay.dashed ? "8 6" : undefined} vectorEffect="non-scaling-stroke" />)}
        {overlay.point ? <circle cx={overlay.point[0] * width} cy={overlay.point[1] * height} r={radius} fill={overlay.id === selectedId ? "#ffcc00" : "#e54b35"} stroke="#fff" strokeWidth={1.5} vectorEffect="non-scaling-stroke" onPointerDown={(event) => startVertex(event, overlay, 0, 0, true)} /> : null}
        {overlay.anchor ? <text x={overlay.anchor[0] * width} y={overlay.anchor[1] * height} fontSize={radius * 2.3} fill="#fff" stroke="#111" strokeWidth={radius * 0.35} paintOrder="stroke">{overlay.label}</text> : null}
        {overlay.id === selectedId && props.onGeometry ? overlay.paths.flatMap((path, pathIndex) => path.slice(0, overlay.closed ? -1 : undefined).map((point, vertexIndex) => <circle key={`${pathIndex}:${vertexIndex}`} cx={point[0] * width} cy={point[1] * height} r={radius * 0.7} fill="#ffcc00" stroke="#111" strokeWidth={1} vectorEffect="non-scaling-stroke" onPointerDown={(event) => startVertex(event, overlay, pathIndex, vertexIndex)} />)) : null}
      </g>)}
      {draft.length ? <><polyline points={points(draft)} fill="none" stroke="#21e2ff" strokeWidth={3} vectorEffect="non-scaling-stroke" />{draft.map(([x, y], index) => <circle key={index} cx={x * width} cy={y * height} r={radius * 0.65} fill="#21e2ff" />)}</> : null}
      {props.markers?.map((marker) => <g key={marker.id}><circle cx={marker.point[0] * width} cy={marker.point[1] * height} r={radius} fill="#2049df" stroke="#fff" strokeWidth={2} vectorEffect="non-scaling-stroke" /><text x={marker.point[0] * width + radius * 1.3} y={marker.point[1] * height} fontSize={radius * 2} fill="#fff" stroke="#111" strokeWidth={radius * 0.3} paintOrder="stroke">{marker.label}</text></g>)}
    </svg>
    <Typography.Text type="secondary">{tool === "box" ? "Click opposite corners around the printed label. " : tool === "arrow" ? "Click the arrow shown in the original source. The annotation marks its location; the original image retains its direction. " : tool === "line" || tool === "polygon" ? "Click each vertex, then finish the drawing. " : props.onGeometry ? "Select a feature to inspect it; drag its visible points to correct the trace. " : "Select an extracted feature to inspect it. "}Hold Shift and drag to pan. Zoom preserves the source coordinates.</Typography.Text>
  </Space>;
}
