import {useCallback,useEffect,useState} from 'react';
import {Alert,App,Button,Drawer,Empty,Input,InputNumber,List,Select,Space,Spin,Switch,Tag,Typography} from 'antd';
import {Pencil,Plus,Tags} from 'lucide-react';
import type {SourceCategory,SourceCategoryInput} from '@topomare/rockingest-core';
import {ingestApi} from './api.js';
import {t} from './i18n.js';

const {Text,Paragraph}=Typography;
const errorText=(error:unknown)=>error instanceof Error?error.message:t('Categories could not be loaded.');
const categoryLabel=(category:SourceCategory)=>category.archived?t('{0} (archived)',category.name):category.name;
export const sameCategories=(left:string[],right:string[])=>left.length===right.length&&left.every(id=>right.includes(id));
export const categoryFilterKey=(section:string)=>`rockingest.sources.${section}.category`;
export function savedCategoryFilter(section:string):string {
  try{const saved=localStorage.getItem(categoryFilterKey(section));return saved==='uncategorised'||/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu.test(saved??'')?saved!:'all';}catch{return 'all';}
}

export function CategoryBadges({ids,categories}:{ids:string[];categories:SourceCategory[]}){
  return <Space size={[0,4]} wrap className="source-category-badges" aria-label={t('Source categories')}>
    {ids.length?ids.map(id=>{const category=categories.find(item=>item.id===id);return <Tag key={id}>{category?categoryLabel(category):t('Unknown category')}</Tag>;}):<Text type="secondary">{t('Uncategorised')}</Text>}
  </Space>;
}

export function CategoryPicker({categories,value,onChange,disabled=false}:{categories:SourceCategory[];value:string[];onChange:(ids:string[])=>void;disabled?:boolean}){
  return <Select className="full-width" mode="multiple" allowClear maxCount={50} showSearch optionFilterProp="label"
    aria-label={t('Source categories')} placeholder={t('Choose categories (optional)')} value={value} disabled={disabled}
    onChange={onChange} options={categories.filter(item=>!item.archived||value.includes(item.id)).map(item=>({value:item.id,label:categoryLabel(item)}))}/>;
}

export function SourceCategoryEditor({sourceId,canEdit,onChanged}:{sourceId:string;canEdit:boolean;onChanged?:()=>void}){
  const [categories,setCategories]=useState<SourceCategory[]>([]),[saved,setSaved]=useState<string[]>(),[draft,setDraft]=useState<string[]>([]);
  const [busy,setBusy]=useState(false),[error,setError]=useState<string>();
  const load=useCallback(async()=>{
    try{const [list,assignment]=await Promise.all([ingestApi.sourceCategories(),ingestApi.sourceCategoryAssignments(sourceId)]);
      setCategories(list.items);setSaved(assignment.categoryIds);setDraft(assignment.categoryIds);setError(undefined);
    }catch(reason){setError(errorText(reason));}
  },[sourceId]);
  useEffect(()=>{setSaved(undefined);void load();},[load]);
  const save=async()=>{
    if(!saved)return;setBusy(true);
    try{const result=await ingestApi.assignSourceCategories(sourceId,draft,saved);setSaved(result.categoryIds);setDraft(result.categoryIds);setError(undefined);onChanged?.();}
    catch(reason){setError(errorText(reason));}finally{setBusy(false);}
  };
  return <section className="source-category-editor" aria-label={t('Source categories')}>
    <Text strong>{t('Categories')}</Text>
    {error?<Alert type="error" message={error} action={<Button disabled={busy} onClick={()=>void load()}>{t('Reload categories')}</Button>}/>:null}
    {saved===undefined?!error?<Spin/>:null:canEdit?<>
      <Text type="secondary">{t('Sources are categorised automatically. Saving here keeps your selection, including no categories.')}</Text>
      <CategoryPicker categories={categories} value={draft} onChange={setDraft} disabled={busy}/>
      <Button loading={busy} onClick={()=>void save()}>{t('Save categories')}</Button>
    </>:<CategoryBadges ids={saved} categories={categories}/>}
  </section>;
}

export function CategoryManager({open,onClose,onChanged}:{open:boolean;onClose:()=>void;onChanged:()=>void}){
  const {message}=App.useApp();
  const [items,setItems]=useState<SourceCategory[]>([]),[loaded,setLoaded]=useState(false),[error,setError]=useState<string>();
  const [editing,setEditing]=useState<{id:string;input:SourceCategoryInput}>(),[busy,setBusy]=useState(false);
  const load=useCallback(async()=>{try{setItems((await ingestApi.sourceCategories()).items);setLoaded(true);setError(undefined);}catch(reason){setError(errorText(reason));}},[]);
  useEffect(()=>{if(open)void load();else setEditing(undefined);},[open,load]);
  const change=(patch:Partial<SourceCategoryInput>)=>setEditing(current=>current?{...current,input:{...current.input,...patch}}:current);
  const save=async()=>{
    if(!editing)return;setBusy(true);
    try{await ingestApi.saveSourceCategory(editing.id,editing.input);setEditing(undefined);await load();onChanged();void message.success(t('Category saved.'));}
    catch(reason){setError(errorText(reason));}finally{setBusy(false);}
  };
  return <Drawer title={t('Manage categories')} open={open} onClose={onClose} width="min(560px,100vw)" maskClosable={!busy}>
    <Paragraph>{t('Categories organise sources within each processing state. A source can belong to more than one category.')}</Paragraph>
    <Paragraph type="secondary">{t('Category names and descriptions guide automatic categorisation of new sources.')}</Paragraph>
    {error?<Alert type="error" message={error} action={<Button disabled={busy} onClick={()=>{setEditing(undefined);void load();}}>{t('Reload categories')}</Button>}/>:null}
    {editing?<Space direction="vertical" size="middle" className="full-width category-form">
      <label><Text>{t('Category name')}</Text><Input aria-label={t('Category name')} maxLength={80} value={editing.input.name} disabled={busy} onChange={event=>change({name:event.target.value})}/></label>
      <label><Text>{t('Description')}</Text><Input.TextArea aria-label={t('Category description')} rows={3} maxLength={500} value={editing.input.description} disabled={busy} onChange={event=>change({description:event.target.value})}/></label>
      <label><Text>{t('Display order')}</Text><InputNumber aria-label={t('Category display order')} min={0} max={10000} precision={0} value={editing.input.position} disabled={busy} onChange={position=>{if(position!==null)change({position});}}/></label>
      <Space><Switch aria-label={t('Archived category')} checked={editing.input.archived} disabled={busy} onChange={archived=>change({archived})}/><Text>{t('Archived')}</Text></Space>
      <Text type="secondary">{t('Archived categories keep their existing assignments and can be restored. They cannot be added to more sources.')}</Text>
      <Space><Button type="primary" disabled={!editing.input.name.trim()} loading={busy} onClick={()=>void save()}>{t('Save category')}</Button><Button disabled={busy} onClick={()=>setEditing(undefined)}>{t('Cancel')}</Button></Space>
    </Space>:<>
      <Button icon={<Plus size={16}/>} onClick={()=>setEditing({id:crypto.randomUUID(),input:{name:'',description:'',position:Math.min(10000,Math.max(-1,...items.map(item=>item.position))+1),archived:false,expectedRevision:null}})}>{t('Add category')}</Button>
      {!loaded&&!error?<Spin/>:items.length?<List dataSource={items} renderItem={item=><List.Item actions={[<Button key="edit" aria-label={t('Edit category {0}',item.name)} icon={<Pencil size={15}/>} onClick={()=>setEditing({id:item.id,input:{name:item.name,description:item.description,position:item.position,archived:item.archived,expectedRevision:item.revision}})}>{t('Edit')}</Button>]}>
        <List.Item.Meta avatar={<Tags size={18}/>} title={categoryLabel(item)} description={item.description}/>
      </List.Item>}/>:loaded?<Empty description={t('No categories yet')}/>:null}
    </>}
  </Drawer>;
}

export function CategoryFilter({categories,counts,total,value,onChange,onManage}:{categories:SourceCategory[];counts:Record<string,number>;total:number;value:string;onChange:(id:string)=>void;onManage?:()=>void}){
  const options=[{value:'all',label:t('All categories ({0})',total)},
    ...categories.filter(item=>!item.archived||counts[item.id]||item.id===value).map(item=>({value:item.id,label:`${categoryLabel(item)} (${counts[item.id]??0})`})),
    {value:'uncategorised',label:t('Uncategorised ({0})',counts.uncategorised??0)}];
  if(!options.some(option=>option.value===value))options.push({value,label:t('Saved category')});
  return <div className="source-category-filter"><label><Text>{t('Category')}</Text><Select aria-label={t('Filter by category')} showSearch optionFilterProp="label" value={value} options={options} onChange={onChange}/></label>
    {onManage?<Button icon={<Tags size={16}/>} onClick={onManage}>{t('Manage categories')}</Button>:null}
  </div>;
}
