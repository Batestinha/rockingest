import type { CatalogSearchResult, Visibility } from "./api.js";

export type SupportedEntityType = "area" | "crag" | "sector" | "boulder_problem";

export interface CatalogMappingState {
  visibility: Visibility;
  target?: CatalogSearchResult;
  parent?: CatalogSearchResult;
}

export interface CatalogMappingRule {
  targetLabel: string;
  targetEntityKind: "PLACE" | "PROBLEM";
  targetPlaceKind?: "AREA" | "CRAG" | "SECTOR";
  parentLabel?: string;
  parentRequired: boolean;
  parentPlaceKinds: readonly ("REGION" | "AREA" | "CRAG" | "BOULDER")[];
}

const RULES: Record<SupportedEntityType, CatalogMappingRule> = {
  area: {
    targetLabel: "Existing area to update",
    targetEntityKind: "PLACE",
    targetPlaceKind: "AREA",
    parentLabel: "Parent region or area",
    parentRequired: false,
    parentPlaceKinds: ["REGION", "AREA"]
  },
  crag: {
    targetLabel: "Existing crag to update",
    targetEntityKind: "PLACE",
    targetPlaceKind: "CRAG",
    parentLabel: "Parent area",
    parentRequired: true,
    parentPlaceKinds: ["AREA"]
  },
  sector: {
    targetLabel: "Existing sector to update",
    targetEntityKind: "PLACE",
    targetPlaceKind: "SECTOR",
    parentLabel: "Parent crag",
    parentRequired: true,
    parentPlaceKinds: ["CRAG"]
  },
  boulder_problem: {
    targetLabel: "Existing problem to update",
    targetEntityKind: "PROBLEM",
    parentLabel: "Catalog boulder",
    parentRequired: true,
    parentPlaceKinds: ["BOULDER"]
  }
};

export function supportedEntityType(value: string): value is SupportedEntityType {
  return Object.hasOwn(RULES, value);
}

export function catalogMappingRule(entityType: SupportedEntityType): CatalogMappingRule {
  return RULES[entityType];
}

function validTarget(result: CatalogSearchResult, rule: CatalogMappingRule): boolean {
  return result.entityKind === rule.targetEntityKind
    && (rule.targetPlaceKind === undefined || result.placeKind === rule.targetPlaceKind);
}

function validParent(result: CatalogSearchResult, rule: CatalogMappingRule): boolean {
  return result.entityKind === "PLACE"
    && result.placeKind !== undefined
    && rule.parentPlaceKinds.some((placeKind) => placeKind === result.placeKind);
}

export function buildCatalogSelection(
  entityType: SupportedEntityType,
  state: CatalogMappingState
): {
  visibility: Visibility;
  targetCatalogEntityId?: string;
  baseCatalogVersion?: number;
  parentCatalogEntityId?: string;
  boulderCatalogEntityId?: string;
} {
  const rule = catalogMappingRule(entityType);
  if (state.target && !validTarget(state.target, rule)) {
    throw new Error("The selected update target has the wrong Catalog kind.");
  }
  if (state.parent && !validParent(state.parent, rule)) {
    throw new Error("The selected parent has the wrong Catalog hierarchy kind.");
  }
  if (rule.parentRequired && !state.parent) {
    throw new Error(`${rule.parentLabel ?? "Catalog parent"} is required.`);
  }
  return {
    visibility: state.visibility,
    ...(state.target ? {
      targetCatalogEntityId: state.target.id,
      baseCatalogVersion: state.target.version
    } : {}),
    ...(state.parent && entityType === "boulder_problem"
      ? { boulderCatalogEntityId: state.parent.id }
      : state.parent
      ? { parentCatalogEntityId: state.parent.id }
      : {})
  };
}
