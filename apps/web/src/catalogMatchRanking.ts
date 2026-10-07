export interface CatalogMatch {
  id: string; name: string; entityKind: string; placeKind?: string | undefined;
  ancestors: Array<{ name: string }>; rank: number;
  gradeSystem?: string | undefined; gradeValue?: string | undefined;
}
export interface CatalogMatchContext {
  name?: string | undefined; entityKind?: string | undefined; placeKind?: string | undefined;
  ancestors?: string[] | undefined; acceptedEntityId?: string | undefined;
  gradeSystem?: string | undefined; gradeValue?: string | undefined;
}
const normalized = (value: string) => value.normalize("NFKD").replace(/\p{M}/gu, "").toLocaleLowerCase("en").replace(/[^\p{L}\p{N}\s]/gu, "").trim().replace(/\s+/gu, " ");

/** Display ranking only. Selecting a target always requires an explicit click. */
export function rankCatalogMatches<T extends CatalogMatch>(values: T[], context: CatalogMatchContext): T[] {
  const expectedPath = context.ancestors?.map(normalized) ?? [];
  const scores = (value: T): number[] => {
    const path = value.ancestors.map(item => normalized(item.name));
    let ancestry = 0;
    while (ancestry < Math.min(path.length, expectedPath.length) && path[path.length - ancestry - 1] === expectedPath[expectedPath.length - ancestry - 1]) ancestry++;
    return [Number(value.id === context.acceptedEntityId), Number(Boolean(context.name) && normalized(value.name) === normalized(context.name!)),
      Number(value.entityKind === context.entityKind && (!context.placeKind || value.placeKind === context.placeKind)), ancestry,
      Number(Boolean(context.gradeSystem && context.gradeValue) && value.gradeSystem === context.gradeSystem && value.gradeValue === context.gradeValue)];
  };
  return [...values].sort((left, right) => {
    const a = scores(left), b = scores(right);
    for (let index = 0; index < a.length; index++) if (a[index] !== b[index]) return b[index]! - a[index]!;
    // Grade can order otherwise tied display options only. It never changes
    // the search, reconciliation identity or the user's explicit selection.
    return right.rank - left.rank || left.name.localeCompare(right.name) || left.id.localeCompare(right.id);
  });
}
