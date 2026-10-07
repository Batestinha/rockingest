export interface ProposedFact {
  id: string;
  payload: unknown;
}
export interface FactGroup {
  id: string;
  memberIds: string[];
}

function sourceReferences(value: unknown, depth = 0): string[] {
  if (depth > 8 || value === null || typeof value !== "object") return [];
  if (Array.isArray(value)) return value.flatMap(item => sourceReferences(item, depth + 1));
  const record = value as Record<string, unknown>;
  if (record.kind === "SOURCE" && typeof record.localRef === "string") return [record.localRef];
  return Object.values(record).flatMap(item => sourceReferences(item, depth + 1));
}

/** A proposal group is complete only when it owns every fact and its local dependencies. */
export function validateFactGroups(facts: readonly ProposedFact[], groups: readonly FactGroup[]): string[] {
  const errors: string[] = [];
  const known = new Set(facts.map(fact => fact.id));
  if (known.size !== facts.length) errors.push("duplicate_proposed_fact");
  const assigned = new Map<string, string>();
  const groupIds = new Set<string>();
  for (const group of groups) {
    if (groupIds.has(group.id)) errors.push("duplicate_group");
    groupIds.add(group.id);
    for (const id of group.memberIds) {
      if (assigned.has(id)) errors.push("duplicate_fact");
      if (!known.has(id)) errors.push("unknown_fact");
      else assigned.set(id, group.id);
    }
  }
  if (assigned.size !== known.size) errors.push("incomplete_facts");
  const dependencies=new Map(facts.map(fact=>[fact.id,sourceReferences(fact.payload)]));
  for (const fact of facts) {
    for (const dependency of dependencies.get(fact.id)??[]) {
      if (!known.has(dependency)) errors.push("unresolved_parent_reference");
      else if (assigned.get(dependency) !== assigned.get(fact.id)) errors.push("split_parent_reference");
    }
  }
  const visiting=new Set<string>(),visited=new Set<string>();
  const visit=(id:string):void=>{
    if(visiting.has(id)){errors.push("cyclic_parent_reference");return;}
    if(visited.has(id))return;
    visiting.add(id);
    for(const dependency of dependencies.get(id)??[])if(known.has(dependency))visit(dependency);
    visiting.delete(id);visited.add(id);
  };
  for(const fact of facts)visit(fact.id);
  return [...new Set(errors)];
}
