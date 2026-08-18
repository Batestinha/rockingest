import { OfflineManager, type OfflinePackStatus } from "@maplibre/maplibre-react-native";
import { DEMO_MAP_STYLE, PILOT_SITE } from "./site";

export type MapPackState = {
  id: string | null;
  state: "missing" | "inactive" | "active" | "complete" | "error";
  percentage: number;
  message?: string;
};

function isPilotPack(metadata: Record<string, unknown>): boolean {
  return metadata.siteId === PILOT_SITE.id;
}

function fromStatus(status: OfflinePackStatus): MapPackState {
  return {
    id: status.id,
    state: status.state,
    percentage: Math.round(status.percentage)
  };
}

export async function pilotMapPackState(): Promise<MapPackState> {
  const packs = await OfflineManager.getPacks();
  const pack = packs.find((candidate) => isPilotPack(candidate.metadata));
  if (!pack) {
    return { id: null, state: "missing", percentage: 0 };
  }
  return fromStatus(await pack.status());
}

export async function downloadPilotMapPack(onProgress: (state: MapPackState) => void): Promise<void> {
  const packs = await OfflineManager.getPacks();
  const existing = packs.find((candidate) => isPilotPack(candidate.metadata));
  if (existing) {
    const status = await existing.status();
    onProgress(fromStatus(status));
    if (status.state !== "complete") {
      await existing.resume();
    }
    return;
  }

  await OfflineManager.createPack(
    {
      mapStyle: DEMO_MAP_STYLE,
      bounds: PILOT_SITE.offlineBounds,
      minZoom: 11,
      maxZoom: 16,
      metadata: {
        siteId: PILOT_SITE.id,
        siteName: PILOT_SITE.name,
        purpose: "m0-technical-proof"
      }
    },
    (_pack, status) => onProgress(fromStatus(status)),
    (_pack, error) => onProgress({ id: error.id, state: "error", percentage: 0, message: error.message })
  );
}
