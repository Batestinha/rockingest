import {Button,Checkbox,Input,InputNumber,Space,Typography} from 'antd';
import {Plus,Trash2} from 'lucide-react';
import {t} from './i18n.js';
import {useWorkspacePreferences} from './use-workspace-preferences.js';
import {isSpatial,SpatialFactEditor} from './SpatialFact.js';
import {fieldLabel} from './factReviewPresentation.js';

const {Text}=Typography;

/** Edits a fact value in its own shape; never asks for JSON. Used by fact corrections and proposal edits. */
export function FactValueEditor({value,onChange,label}:{value:unknown;onChange:(value:unknown)=>void;label:string}){
  useWorkspacePreferences();
  if(isSpatial(value))return <SpatialFactEditor value={value} onChange={onChange}/>;
  if(typeof value==='boolean')return <Checkbox checked={value} onChange={event=>onChange(event.target.checked)}>{label}</Checkbox>;
  if(typeof value==='number')return <InputNumber aria-label={label} value={value} onChange={next=>{if(next!==null)onChange(next);}}/>;
  if(Array.isArray(value))return <Space direction="vertical" className="full-width">{value.map((item,index)=><div key={index} className="fact-edit-item">
    <FactValueEditor label={`${label} ${index+1}`} value={item} onChange={next=>onChange(value.map((current,at)=>at===index?next:current))}/>
    <Button aria-label={t("Remove {0} {1}", label, index+1)} icon={<Trash2 size={15}/>} onClick={()=>onChange(value.filter((_,at)=>at!==index))}/>
    </div>)}<Button icon={<Plus size={15}/>} onClick={()=>onChange([...value,typeof value[0]==='object'&&value[0]!==null?structuredClone(value[0]):''])}>{t("Add item")}</Button></Space>;
  if(value!==null&&typeof value==='object')return <Space direction="vertical" className="full-width">{Object.entries(value).map(([field,item])=><div key={field}>
    <Text>{fieldLabel(field)}</Text><FactValueEditor label={`${label}: ${fieldLabel(field)}`} value={item} onChange={next=>onChange({...value,[field]:next})}/></div>)}</Space>;
  return <Input.TextArea aria-label={label} autoSize={{minRows:2,maxRows:10}} value={String(value??'')} onChange={event=>onChange(event.target.value)}/>;
}
