import { Alert, Select, Space, Tag, Typography } from "antd";
import { Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, ingestApi, type CatalogSearchResult } from "./api.js";

interface CatalogEntitySelectProps {
  id: string;
  label: string;
  entityKind: "PLACE" | "PROBLEM";
  placeKinds?: readonly ("REGION" | "AREA" | "CRAG" | "SECTOR" | "BOULDER")[];
  required?: boolean;
  selected?: CatalogSearchResult;
  onChange: (value: CatalogSearchResult | undefined) => void;
}

function optionLabel(result: CatalogSearchResult) {
  const path = [...result.ancestors.map((ancestor) => ancestor.name), result.name].join(" › ");
  return (
    <Space size={6} wrap>
      <span>{path}</span>
      <Tag>{result.placeKind ?? result.entityKind}</Tag>
      <Typography.Text type="secondary">v{result.version}</Typography.Text>
    </Space>
  );
}

export function CatalogEntitySelect(props: CatalogEntitySelectProps) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<CatalogSearchResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const requestSequence = useRef(0);
  const placeKindsKey = props.placeKinds?.join(",") ?? "";

  useEffect(() => {
    const trimmed = query.trim();
    if (trimmed.length < 2) {
      setResults([]);
      setError(undefined);
      setLoading(false);
      return;
    }
    const sequence = ++requestSequence.current;
    setLoading(true);
    const timer = window.setTimeout(() => {
      const placeKinds = props.placeKinds ?? [];
      const searches = placeKinds.length
        ? placeKinds.map((placeKind) => ingestApi.catalogSearch({
            query: trimmed,
            entityKind: props.entityKind,
            placeKind
          }))
        : [ingestApi.catalogSearch({ query: trimmed, entityKind: props.entityKind })];
      void Promise.all(searches)
        .then((pages) => {
          if (sequence !== requestSequence.current) return;
          const unique = new Map<string, CatalogSearchResult>();
          for (const result of pages.flatMap((page) => page.results)) {
            unique.set(result.id, result);
          }
          setResults([...unique.values()]);
          setError(undefined);
        })
        .catch((reason: unknown) => {
          if (sequence !== requestSequence.current) return;
          setResults([]);
          setError(reason instanceof ApiError ? reason.message : "Catalog search failed.");
        })
        .finally(() => {
          if (sequence === requestSequence.current) setLoading(false);
        });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [placeKindsKey, props.entityKind, query]);

  const options = useMemo(() => {
    const all = props.selected && !results.some((result) => result.id === props.selected?.id)
      ? [props.selected, ...results]
      : results;
    return all.map((result) => ({ value: result.id, label: optionLabel(result), result }));
  }, [props.selected, results]);

  return (
    <div className="catalog-select">
      <label htmlFor={props.id} className="field-label">
        {props.label}{props.required ? " *" : ""}
      </label>
      <Select
        id={props.id}
        aria-label={props.label}
        allowClear
        showSearch
        filterOption={false}
        notFoundContent={query.trim().length < 2 ? "Type at least two characters" : undefined}
        loading={loading}
        onSearch={setQuery}
        onClear={() => props.onChange(undefined)}
        onChange={(value) => props.onChange(options.find((option) => option.value === value)?.result)}
        options={options}
        placeholder={<Space size={6}><Search size={15} />Search the canonical Catalog</Space>}
        value={props.selected?.id}
      />
      {error ? <Alert type="error" showIcon message={error} /> : null}
    </div>
  );
}
