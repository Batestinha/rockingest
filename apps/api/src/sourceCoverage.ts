/** Independent source-row inventory. Candidate decisions cannot waive these gaps. */
export interface SourceCoverageIssue {
  pageId: string;
  tableKey: string;
  rowIndex: number;
  sourceText: string;
  sourceName: string;
  code: "missing_route_row" | "duplicate_route_row" | "wrong_route_name" | "wrong_route_grade"
    | "wrong_route_kind" | "missing_route_context" | "missing_route_columns";
  candidateIds: string[];
}

type RecordValue = Record<string, unknown>;
type Page = { id: string; artifact: unknown };
type Candidate = { id: string; source_page_id: string; entity_type: string;
  display_name?: string | null; raw_payload?: unknown; normalized_payload?: unknown; source_citations?: unknown };

function object(value: unknown): RecordValue {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
}

function items(value: unknown): unknown[] { return Array.isArray(value) ? value : []; }

function normalized(value: unknown): string {
  return String(value ?? "").normalize("NFD").replace(/[\u0300-\u036f]/gu, "")
    .toLowerCase().replace(/\s+(?:copy|copiar)(?:\s+(?:link|url|ligacao))?$/u, "")
    .replace(/[^a-z0-9]+/gu, " ").trim().replace(/\s+/gu, " ");
}

function cellText(row: RecordValue, index: number): string {
  const cell=items(row.cells).map(object).find(value=>Number(value.columnIndex)===index);
  return typeof cell?.text==="string"?cell.text.trim():"";
}

function candidateName(candidate: Candidate): string {
  const payload=object(candidate.raw_payload);
  const name=object(payload.name).value;
  return typeof name==="string"?name:String(candidate.display_name??"");
}

function candidateGrade(candidate: Candidate): string {
  const payload=object(candidate.raw_payload);
  return String(object(payload.grade).value??"");
}

function anchors(candidate: Candidate, tableKey: string, rowIndex: number): boolean {
  const normalizedPayload=object(candidate.normalized_payload);
  if(normalizedPayload.tableKey===tableKey&&normalizedPayload.renderedTableRowIndex===rowIndex)return true;
  return items(candidate.source_citations).map(object).some(citation=>{
    const locator=object(citation.sourceLocator);
    const key=citation.tableKey??locator.tableKey;
    const index=citation.renderedTableRowIndex??locator.rowIndex;
    return key===tableKey&&Number(index)===rowIndex;
  });
}

export function webRouteTableCoverageIssues(pages: readonly Page[], candidates: readonly Candidate[]): SourceCoverageIssue[] {
  const issues: SourceCoverageIssue[]=[];
  const routes=new Set(["sport_route","boulder_problem","multipitch_route"]);
  for(const page of pages){
    const artifact=object(page.artifact);
    if(object(artifact.source).kind!=="web_snapshot")continue;
    for(const tableValue of items(artifact.tables)){
      const table=object(tableValue);
      const headers=items(table.headers).map(value=>normalized(object(value).text??value));
      const nameIndex=headers.findIndex(value=>["name","route name","nome","nome da via","via"].includes(value));
      const gradeIndex=headers.findIndex(value=>["grade","grau","difficulty","dificuldade","cotacao"].includes(value));
      if(nameIndex<0||gradeIndex<0)continue;
      const tableKey=String(table.tableKey??table.renderedTableKey??"");
      if(!tableKey)continue;
      for(const rowValue of items(table.rows)){
        const row=object(rowValue);
        const rowIndex=Number(row.rowIndex);
        if(!Number.isSafeInteger(rowIndex)||rowIndex<0)continue;
        if(items(row.cells).map(object).some(cell=>cell.header===true||cell.columnHeader===true))continue;
        const sourceName=cellText(row,nameIndex);
        if(!sourceName)continue;
        const matching=candidates.filter(candidate=>candidate.source_page_id===page.id&&routes.has(candidate.entity_type)
          &&anchors(candidate,tableKey,rowIndex));
        const sourceText=typeof row.text==="string"?row.text:sourceName;
        const base={pageId:page.id,tableKey,rowIndex,sourceText,sourceName,
          candidateIds:matching.map(candidate=>candidate.id)};
        if(matching.length===0)issues.push({...base,code:"missing_route_row"});
        else if(matching.length>1)issues.push({...base,code:"duplicate_route_row"});
        else {
          const candidate=matching[0]!;
          if(normalized(sourceName)!==normalized(candidateName(candidate))
            &&!(normalized(sourceName)===""&&normalized(candidateName(candidate)).startsWith("unnamed ")))
            issues.push({...base,code:"wrong_route_name"});
          const sourceGrade=cellText(row,gradeIndex);
          const payload=object(candidate.raw_payload);
          const context=object(payload.tableContext);
          const columns=items(context.sourceColumns).map(object);
          if(headers.some((header,columnIndex)=>{
            const column=columns.find(value=>value.columnIndex===columnIndex);
            return !column || normalized(column.header)!==header ||
              String(column.rawValue??"").trim()!==cellText(row,columnIndex);
          }))issues.push({...base,code:"missing_route_columns"});
          const variants=items(context.gradeVariants).map(object).map(value=>String(value.rawValue??""));
          const sourceGradeKey=sourceGrade.toLocaleLowerCase().replace(/\s+/gu," ").trim();
          const candidateGradeKey=candidateGrade(candidate).toLocaleLowerCase().replace(/\s+/gu," ").trim();
          if(sourceGrade && sourceGradeKey!==candidateGradeKey
            && !(candidateGradeKey && sourceGradeKey.startsWith(`${candidateGradeKey} (`))
            && !variants.some(value=>value.toLocaleLowerCase().replace(/\s+/gu," ").trim()===sourceGradeKey))
            issues.push({...base,code:"wrong_route_grade"});
          for(const [key,aliases] of [
            ["subsector",["sub sector","subsector","sub setor","subsetor","sector","setor"]],
            ["style",["style","estilo","climbing style"]],
            ["type",["type","tipo","route type"]]
          ] as const){
            const index=headers.findIndex(value=>(aliases as readonly string[]).includes(value));
            const value=index<0?"":cellText(row,index);
            if(value && normalized(value)!==normalized(context[key]))issues.push({...base,code:"missing_route_context"});
          }
          const kind=headers.flatMap((header,index)=>
            ["style","estilo","climbing style","type","tipo","route type",
              "single multipitch","single multipitch boulder"].includes(header)?[cellText(row,index)]:[]).join(" ");
          const sourceUrl=String(object(artifact.source).sourceUrl??"");
          const expectedKind=/\b(?:boulder|bloco)\b/iu.test(kind)?"boulder_problem":
            /\bmultipitch\b/iu.test(kind)?"multipitch_route":
            /\b(?:single|sport|traditional|trad|adventure)\b/iu.test(kind)?"sport_route":
            /^https?:\/\/[^/]+\/(?:en\/)?boulder\/?(?:[?#]|$)/iu.test(sourceUrl)?"boulder_problem":null;
          if(expectedKind&&candidate.entity_type!==expectedKind)
            issues.push({...base,code:"wrong_route_kind"});
        }
      }
    }
  }
  return issues;
}
