import {App,Button} from 'antd';
import {Trash2} from 'lucide-react';
import {useState} from 'react';
import {ingestApi} from './api.js';
import {t} from './i18n.js';

export function SourceRemoval({sourceId,name,onRemoved}:{sourceId:string;name:string;onRemoved:()=>void|Promise<void>}){
  const {modal,message}=App.useApp();const [busy,setBusy]=useState(false);
  const remove=()=>modal.confirm({title:t('Remove source {0}?',name),
    content:t('Processing and monitoring stop for this source. Saved evidence, review decisions and submitted receipts are kept.'),
    okText:t('Remove source'),cancelText:t('Cancel'),okButtonProps:{danger:true},onOk:async()=>{
      setBusy(true);try{
        await ingestApi.removeSource(sourceId,{requestId:crypto.randomUUID(),expectedRevision:'engine-v1',confirmSourceId:sourceId});
        await onRemoved();void message.success(t('Source removed.'));
      }catch(error){void message.error(error instanceof Error?error.message:t('The request could not be completed.'));throw error;}
      finally{setBusy(false);}
    }});
  return <Button danger icon={<Trash2 size={15}/>} loading={busy} onClick={remove}>{t('Remove source')}</Button>;
}
