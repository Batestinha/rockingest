import { Alert, Button, Empty, Input, List, Modal, Space, Tag, Typography } from "antd";
import { useRef, useState } from "react";
import { ingestApi, type CatalogSearchResult } from "./api.js";
import { catalogReferenceMatches, catalogReferenceSearchKind, type ReferencePurpose } from "./catalogReferences.js";

export function CatalogReferencePicker({label,entityType,purpose,onSelect,disabled=false}:{label:string;entityType:string;
  purpose:ReferencePurpose;onSelect:(result:CatalogSearchResult)=>void;disabled?:boolean}){
  const [open,setOpen]=useState(false),[query,setQuery]=useState("");
  const [results,setResults]=useState<CatalogSearchResult[]>(),[error,setError]=useState<string>();
  const [busy,setBusy]=useState(false);const sequence=useRef(0);
  const close=()=>{sequence.current++;setOpen(false);setBusy(false);setResults(undefined);setError(undefined);};
  const search=async()=>{
    if(query.trim().length<2)return;
    const request=++sequence.current;setBusy(true);setResults(undefined);setError(undefined);
    try{
      const response=await ingestApi.catalogSearch({query,entityKind:catalogReferenceSearchKind(entityType,purpose)});
      if(sequence.current===request)setResults(response.results.filter(result=>catalogReferenceMatches(entityType,purpose,result)));
    }catch(reason){if(sequence.current===request)setError(reason instanceof Error?reason.message:"RockDB search failed.");}
    finally{if(sequence.current===request)setBusy(false);}
  };
  return <><Button disabled={disabled} onClick={()=>{setOpen(true);setQuery("");}} aria-label={`${label} find ${purpose==="parent"?"parent":"existing fact"} in RockDB`}>
    {purpose==="parent"?"Find parent in RockDB":"Find existing fact in RockDB"}</Button>
    <Modal title={`${purpose==="parent"?"Choose Catalog parent":"Choose Catalog update target"} · ${label}`} open={open} onCancel={close} destroyOnHidden
      footer={<Button onClick={close}>Cancel</Button>}>
      <Space direction="vertical" className="full-width" size="middle">
        <Typography.Text>Select the matching published fact. Its exact Catalog identity and version are saved with this review.</Typography.Text>
        <Space.Compact className="full-width"><Input aria-label="RockDB search query" placeholder="Search by name" maxLength={240} value={query}
          onChange={event=>{sequence.current++;setQuery(event.target.value);setResults(undefined);setError(undefined);setBusy(false);}}
          onPressEnter={()=>void search()}/><Button aria-label="Search RockDB" type="primary" loading={busy} disabled={query.trim().length<2} onClick={()=>void search()}>Search RockDB</Button></Space.Compact>
        {error?<Alert type="error" message="RockDB search failed" description={error}/>:null}
        {results?<List dataSource={results} locale={{emptyText:<Empty description="No matching published Catalog facts"/>}}
          renderItem={result=><List.Item actions={[<Button key="choose" onClick={()=>{onSelect(result);close();}} aria-label={`Use ${result.name} version ${result.version}`}>Use this fact</Button>]}>
            <List.Item.Meta title={<Space wrap><Typography.Text strong>{result.name}</Typography.Text><Tag>{result.placeKind??result.entityKind}</Tag><Tag>Version {result.version}</Tag></Space>}
              description={<Space direction="vertical" size={0}><Typography.Text type="secondary">{result.ancestors.map(item=>item.name).join(" / ")||"Catalog root"}</Typography.Text>
                <Typography.Text type="secondary">{result.visibility.toLowerCase()} · {result.id}</Typography.Text></Space>}/>
          </List.Item>}/>:null}
      </Space>
    </Modal></>;
}
