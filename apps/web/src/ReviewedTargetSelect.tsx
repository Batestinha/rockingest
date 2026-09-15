import { Alert, Button, Select, Space } from "antd";
import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { evidenceApi, evidenceLabel, type ReviewSubjectDto } from "./evidenceApi.js";

export interface ReviewedTarget { clusterId: string; clusterRevision: number; clusterStampId: string }
export function ReviewedTargetSelect({ value, onChange, routeOnly = false, placeOnly = false }: {
  value?: ReviewedTarget | undefined; onChange: (target: ReviewedTarget | undefined) => void; routeOnly?: boolean; placeOnly?: boolean;
}) {
  const [options, setOptions] = useState<Array<{ value: string; label: string }>>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const load = async (nextOffset: number) => {
    setLoading(true); setError(undefined);
    try {
      const result = await evidenceApi.clusters({ limit: 100, offset: nextOffset });
      const choices = result.clusters.filter((cluster) => cluster.state === "active" && cluster.stampId && (!routeOnly || ["sport_route", "multipitch_route", "boulder_problem", "pitch"].includes(cluster.entityType)) && (!placeOnly || ["area", "crag", "sector", "wall", "boulder"].includes(cluster.entityType)))
        .map((cluster) => ({ value: cluster.subjectId, label: `${evidenceLabel(cluster)} · ${cluster.entityType} · ${cluster.subjectId.slice(0, 8)}` }));
      setOptions((current) => nextOffset ? [...current, ...choices] : choices); setOffset(nextOffset); setMore(result.clusters.length === 100);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not load reviewed targets."); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(0); }, [routeOnly, placeOnly]);
  const choose = async (id?: string) => {
    if (!id) { onChange(undefined); return; }
    setLoading(true); setError(undefined);
    try {
      const subject: ReviewSubjectDto = await evidenceApi.cluster(id);
      if (!subject.stamp || subject.stamp.decision !== "approve" || subject.stamp.revision !== subject.revision || subject.stale || subject.stamp.dependencySha256 !== subject.dependencySha256) throw new Error("This target needs a current human Final Stamp. Reload its review before selecting it.");
      onChange({ clusterId: id, clusterRevision: subject.revision, clusterStampId: subject.stamp.id });
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not verify this target."); }
    finally { setLoading(false); }
  };
  return <Space direction="vertical" className="full-width">
    <Space.Compact className="full-width"><Select allowClear showSearch optionFilterProp="label" className="full-width" aria-label="Reviewed target identity" value={value?.clusterId} onChange={(id) => void choose(id)} loading={loading} options={options} placeholder="Choose a target with a current Final Stamp" /><Button aria-label="Refresh target choices" icon={<RefreshCw size={16} />} onClick={() => void load(0)} /></Space.Compact>
    {more ? <Button size="small" loading={loading} onClick={() => void load(offset + 100)}>Load more targets</Button> : null}
    {error ? <Alert type="warning" showIcon message={error} /> : null}
  </Space>;
}
