import { Alert, Button, InputNumber, Space, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import * as maplibregl from "maplibre-gl";
import type { Map as ReferenceMap } from "maplibre-gl";
import type { FeatureCollection, Geometry } from "geojson";
import "maplibre-gl/dist/maplibre-gl.css";

/** Public reference tiles receive no source evidence or browser credentials. */
export function MapReferencePicker({ value, onChange, markers = [], geographicFeatures }: {
  value?: [number, number] | undefined;
  onChange: (coordinates: [number, number]) => void;
  markers?: Array<{ id: string; coordinates: [number, number]; role: string }>;
  geographicFeatures?: FeatureCollection<Geometry> | undefined;
}) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<ReferenceMap | null>(null);
  const callback = useRef(onChange);
  callback.current = onChange;
  const [error, setError] = useState<string>();
  const [longitude, setLongitude] = useState<number | null>(value?.[0] ?? null);
  const [latitude, setLatitude] = useState<number | null>(value?.[1] ?? null);
  useEffect(() => { setLongitude(value?.[0] ?? null); setLatitude(value?.[1] ?? null); }, [value?.[0], value?.[1]]);
  useEffect(() => {
    if (!container.current) return;
    let observer: ResizeObserver | undefined;
    try {
      const instance = new maplibregl.Map({ container: container.current, center: value ?? markers[0]?.coordinates ?? [-8.1, 39.7], zoom: value || markers.length ? 15 : 6,
        style: { version: 8, sources: { reference: { type: "raster", tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"], tileSize: 256, maxzoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>' } }, layers: [{ id: "reference", type: "raster", source: "reference" }] },
        maxZoom: 19, attributionControl: { compact: false },
        transformRequest: (url) => ({ url, credentials: "same-origin" })
      });
      map.current = instance;
      instance.addControl(new maplibregl.NavigationControl({ showCompass: false }));
      instance.on("click", (event) => callback.current([event.lngLat.lng, event.lngLat.lat]));
      instance.on("error", () => setError("The reference map could not load. Coordinates can still be entered from an independently verified reference."));
      observer = new ResizeObserver(() => instance.resize()); observer.observe(container.current);
    } catch { setError("This browser cannot display the reference map. Enter verified coordinates below."); }
    return () => { observer?.disconnect(); map.current?.remove(); map.current = null; };
  }, []);
  useEffect(() => {
    if (!map.current) return;
    const pins = markers.map((marker) => new maplibregl.Marker({ color: marker.role === "check" ? "#d97706" : "#2563eb" }).setLngLat(marker.coordinates).addTo(map.current!));
    if (value) pins.push(new maplibregl.Marker({ color: "#007f72" }).setLngLat(value).addTo(map.current));
    return () => pins.forEach((pin) => pin.remove());
  }, [markers, value]);
  useEffect(() => {
    const instance = map.current; if (!instance) return;
    const apply = () => {
      const data = geographicFeatures ?? { type: "FeatureCollection" as const, features: [] };
      const source = instance.getSource("computed-geography") as maplibregl.GeoJSONSource | undefined;
      if (source) source.setData(data);
      else {
        instance.addSource("computed-geography", { type: "geojson", data });
        instance.addLayer({ id: "computed-areas", type: "fill", source: "computed-geography", filter: ["==", "$type", "Polygon"], paint: { "fill-color": "#007f72", "fill-opacity": 0.2 } });
        instance.addLayer({ id: "computed-lines", type: "line", source: "computed-geography", filter: ["!=", "$type", "Point"], paint: { "line-color": "#007f72", "line-width": 3 } });
        instance.addLayer({ id: "computed-points", type: "circle", source: "computed-geography", filter: ["==", "$type", "Point"], paint: { "circle-color": "#007f72", "circle-radius": 6, "circle-stroke-color": "#ffffff", "circle-stroke-width": 2 } });
      }
    };
    if (instance.isStyleLoaded()) apply(); else instance.once("load", apply);
    return () => { instance.off("load", apply); };
  }, [geographicFeatures]);
  return <Space direction="vertical" className="full-width">
    {error ? <Alert type="warning" showIcon message={error} /> : null}
    <div ref={container} className="reference-map" aria-label="Independent geographic reference map" />
    <Typography.Text type="secondary">Click the matching reference point, then record the reference and its uncertainty. Coordinates use WGS84, longitude first.</Typography.Text>
    <Space wrap>
      <InputNumber aria-label="Reference longitude" placeholder="Longitude" min={-180} max={180} step={0.000001} value={longitude} onChange={setLongitude} />
      <InputNumber aria-label="Reference latitude" placeholder="Latitude" min={-90} max={90} step={0.000001} value={latitude} onChange={setLatitude} />
      <Button disabled={longitude === null || latitude === null} onClick={() => { if (longitude !== null && latitude !== null) { const point: [number, number] = [longitude, latitude]; onChange(point); map.current?.flyTo({ center: point, zoom: Math.max(15, map.current.getZoom()) }); } }}>Use coordinates</Button>
    </Space>
  </Space>;
}
