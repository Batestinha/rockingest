import { Alert, Select, Space, Tag } from "antd";
import { useEffect, useRef, useState } from "react";
import { z } from "zod";
import { requestJson } from "./api.js";
import { EVIDENCE_API } from "./evidenceApi.js";

export interface AcceptedCatalogReference { kind: "CATALOG"; catalogEntityId: string; catalogVersion: number }
const Id = z.string().uuid();
const PlaceKind = z.enum(["REGION", "AREA", "CRAG", "SECTOR", "WALL", "BOULDER"]);
const Media = z.object({ assetId: Id, objectKey: z.string(), sha256: z.string(), mimeType: z.string(), byteSize: z.number(), width: z.number(), height: z.number(), canonicalPixelSha256: z.string(), pixelDecoderSha256: z.string() }).strict();
const SearchResult = z.object({ id: Id, entityKind: z.enum(["PLACE", "PROBLEM", "ROUTE", "PITCH", "TOPO", "ACCESS_FEATURE", "ACCESS_MAP", "PLACE_CONTEXT"]), placeKind: PlaceKind.optional(), routeType: z.enum(["SPORT", "MULTIPITCH"]).optional(), pitchNumber: z.number().int().positive().optional(), lengthMetres: z.number().positive().optional(), name: z.string(), parentId: Id.optional(),
  ancestors: z.array(z.object({ id: Id, entityKind: z.enum(["PLACE", "ROUTE"]), placeKind: PlaceKind.optional(), name: z.string() }).strict()), gradeSystem: z.string().optional(), gradeValue: z.string().optional(), summary: z.string().optional(), topoMedia: z.object({ checkpointId: Id, photo: Media, export: Media }).strict().optional(), sourceOrigin: z.literal("ROCKINGEST").optional(), sourceMedia: Media.optional(), sourceUncertaintyMeters: z.number().nonnegative().max(10).optional(), visibility: z.enum(["PRIVATE", "MEMBERS", "PUBLIC"]), version: z.number().int().positive(), updatedAt: z.string(), rank: z.number() }).strict();
const Page = z.object({ results: z.array(SearchResult), total: z.number().int(), limit: z.number().int(), offset: z.number().int() }).strict();
export function SubjectCatalogSelect({ label, entityKind, value, onChange }: {
  label: string; entityKind?: z.infer<typeof SearchResult>["entityKind"] | undefined; value?: AcceptedCatalogReference | undefined; onChange: (value: AcceptedCatalogReference | undefined) => void;
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<z.infer<typeof SearchResult>[]>([]);
  const [chosen, setChosen] = useState<z.infer<typeof SearchResult>>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  useEffect(() => {
    const generation = ++sequence.current;
    if (query.trim().length < 2) { setResults([]); setBusy(false); return; }
    setBusy(true);
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ q: query.trim(), sort: "RELEVANCE", direction: "DESC", limit: "20", offset: "0", ...(entityKind ? { entityKind } : {}) });
      void requestJson(`${EVIDENCE_API}/catalog/search?${params}`, Page).then((result) => { if (generation === sequence.current) { setResults(result.results); setError(undefined); } })
        .catch((cause) => { if (generation === sequence.current) setError(cause instanceof Error ? cause.message : "Catalog search failed."); })
        .finally(() => { if (generation === sequence.current) setBusy(false); });
    }, 300);
    return () => { window.clearTimeout(timer); ++sequence.current; };
  }, [query, entityKind]);
  const choices = chosen && !results.some((result) => result.id === chosen.id) ? [chosen, ...results] : results;
  return <Space direction="vertical" className="full-width">
    <label className="field-label">{label}</label>
    <Select className="full-width" aria-label={label} allowClear showSearch filterOption={false} loading={busy} value={value?.catalogEntityId} onSearch={setQuery}
      options={choices.map((item) => ({ value: item.id, label: <Space wrap>{[...item.ancestors.map((ancestor) => ancestor.name), item.name].join(" › ")}<Tag>{item.placeKind ?? item.entityKind} · v{item.version}</Tag></Space> }))}
      onChange={(id) => { const result = choices.find((item) => item.id === id); setChosen(result); onChange(result ? { kind: "CATALOG", catalogEntityId: result.id, catalogVersion: result.version } : undefined); }} placeholder="Search accepted Catalog entries" notFoundContent={query.trim().length < 2 ? "Type at least two characters" : "No accepted matches"} />
    {value ? <Tag>Accepted Catalog version {value.catalogVersion}</Tag> : null}{error ? <Alert type="error" message={error} /> : null}
  </Space>;
}
