import {z} from 'zod';
import registry from './providerRegistry.json' with {type:'json'};

export const NativeValueSchema=z.union([z.string().min(1).max(80),z.number().int().min(-1).max(2147483647),z.boolean()]);
export const NativeSettingsSchema=z.record(z.string().regex(/^[a-zA-Z][a-zA-Z0-9_.]{0,99}$/u),NativeValueSchema)
  .refine(value=>Object.keys(value).length<=16,'Too many reasoning controls.');
export type NativeSettings=z.infer<typeof NativeSettingsSchema>;
export const NativeControlSchema=z.object({key:z.string(),label:z.string(),kind:z.enum(['enum','integer','boolean']),
  options:z.array(NativeValueSchema).optional(),min:z.number().optional(),max:z.number().optional(),
  specialValues:z.array(z.number()).optional(),requires:z.record(z.array(NativeValueSchema)).optional(),
  excludes:z.array(z.string()).optional()}).strict();
export type NativeControl=z.infer<typeof NativeControlSchema>;
export function modelProfile(provider:string,model:string){
  return registry.profiles.find(item=>item.provider===provider&&new RegExp(item.pattern,'i').test(model));
}
export function nativeControls(provider:string,model:string,accessType:string,capabilities:Record<string,any>):NativeControl[]{
  const entry=capabilities.modelCatalog?.entries?.find((value:any)=>value.model===model);
  const profile=modelProfile(provider,model) as any;
  const controls:NativeControl[]=structuredClone(profile?.controls?.[accessType]??[]);
  const effortKey=provider==='openai'?'reasoning.effort':provider==='anthropic'?(accessType==='api'?'output_config.effort':'effort'):
    provider==='google'?'thinkingConfig.thinkingLevel':'reasoning_effort';
  if(Array.isArray(entry?.reasoningEfforts)){
    const values=entry.reasoningEfforts.filter((value:unknown)=>typeof value==='string'&&/^[A-Za-z0-9_.-]{1,80}$/u.test(value));
    const index=controls.findIndex(control=>control.key===effortKey);
    if(index>=0)controls.splice(index,1);
    if(values.length)controls.unshift({key:effortKey,label:provider==='google'?'Thinking level':'Reasoning effort',kind:'enum',options:values});
  }
  return controls;
}
export function nativeSettingsError(provider:string,model:string,accessType:string,capabilities:Record<string,any>,settings:NativeSettings):string|null{
  if(!NativeSettingsSchema.safeParse(settings).success)return 'Invalid provider reasoning settings.';
  const controls=nativeControls(provider,model,accessType,capabilities);
  for(const [key,value] of Object.entries(settings)){
    const control=controls.find(item=>item.key===key);
    if(!control)return 'This access method does not support the requested reasoning setting.';
    if(control.kind==='enum'&&!control.options?.includes(value)||control.kind==='boolean'&&typeof value!=='boolean')return 'Unsupported provider reasoning value.';
    if(control.kind==='integer'&&(typeof value!=='number'||!Number.isInteger(value)||
      !control.specialValues?.includes(value)&&(value<(control.min??0)||value>(control.max??2147483647))))return 'Thinking budget is outside the provider’s supported range.';
    if(control.excludes?.some(other=>settings[other]!==undefined))return 'These provider reasoning settings cannot be combined.';
    if(Object.entries(control.requires??{}).some(([other,values])=>!values.includes(settings[other]!)))return 'A required provider reasoning setting is missing.';
  }
  const profile=modelProfile(provider,model) as any;
  for(const rule of profile?.rules?.[accessType]??[]){
    if(Object.entries(rule.when).every(([key,values])=>(values as unknown[]).includes(settings[key]))){
      if(rule.required?.some((key:string)=>settings[key]===undefined)||rule.forbidden?.some((key:string)=>settings[key]!==undefined)||rule.reject)return 'These provider reasoning settings cannot be combined.';
    }
  }
  return null;
}
export function nativeSettingsLabel(settings:NativeSettings){
  return Object.entries(settings).map(([key,value])=>`${key}: ${value}`).join(' · ')||'Provider default';
}
