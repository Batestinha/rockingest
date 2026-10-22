"""One native vision/JSON canary in an isolated candidate database, no source facts."""
import argparse
import copy
import io
import json
import secrets
from datetime import datetime,timezone

from PIL import Image,ImageDraw
from psycopg.types.json import Jsonb
from rockingest_engine import blobs,provider,connection_health,inference_admission
from rockingest_engine.db import connect,migrate,uid,audit


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--connection',required=True);parser.add_argument('--model',required=True)
    parser.add_argument('--effort',default='high');args=parser.parse_args()
    migrate()
    with connect() as db:
        settings=db.execute('SELECT * FROM settings WHERE id=1').fetchone()
        if not settings['paused']:raise ValueError('canary_requires_paused_candidate')
        account=next(c for c in settings['configuration']['connections'] if c['id']==args.connection)
        probe=connection_health.snapshot(db,account)
    config=copy.deepcopy(settings['configuration'])
    reasoning={'reasoning.effort' if account['provider']=='openai' else 'reasoning_effort':args.effort}
    if account['provider']=='anthropic':reasoning={'effort':args.effort}
    choice={'provider':account['provider'],'accessType':account['access_type'],'endpoint':account.get('endpoint'),
            'model':args.model,'reasoningSettings':reasoning,'accountPreferences':[account['id']]}
    config['connections']=[account];config['routing']['tasks']['topo_verification']={'primary':choice,'fallbacks':[]}
    code=str(secrets.randbelow(900000)+100000)
    canvas=Image.new('RGB',(320,160),'white');ImageDraw.Draw(canvas).text((48,58),code,fill='black',font_size=42)
    encoded=io.BytesIO();canvas.save(encoded,format='PNG');image=blobs.put(encoded.getvalue());job=uid()
    schema={'type':'object','additionalProperties':False,'required':['code'],'properties':{'code':{'type':'string'}}}
    receipt={'model':args.model,'connectionId':args.connection,'reasoningSettings':reasoning,
             'checkedAt':datetime.now(timezone.utc).isoformat(),'jobId':job,'passed':False}
    try:
        with inference_admission.admission():
            result=provider.invoke('topo_verification','Read the six-digit code in the attached image and return it as code.',
                schema,job,0,{**settings,'configuration':config},image,health_probe=probe)
        if result['output']!={'code':code}:raise ValueError('native_vision_canary_failed')
        with connect() as db:
            current=db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
            account=next(c for c in current['configuration']['connections'] if c['id']==args.connection)
            if not connection_health.verified(db,account,probe):raise ValueError('canary_superseded')
            account['capabilities'].setdefault('verifiedConfigurations',[]).append({'model':args.model,
                'reasoningSettings':reasoning,'vision':True,'nativeContract':'2026-10-06.1','verifiedAt':receipt['checkedAt']})
            db.execute('UPDATE settings SET revision=revision+1,configuration=%s WHERE id=1',(Jsonb(current['configuration']),))
            audit(db,None,'qualification.native_canary',args.connection,{'jobId':job,'passed':True,'model':args.model})
        receipt.update(passed=True,attemptId=result['provider']['attemptId'],usage=result['provider'].get('usage'))
    except Exception as error:
        receipt['errorCode']=getattr(error,'error_code',None) or type(error).__name__
    print(json.dumps(receipt))
    if not receipt['passed']:raise SystemExit(1)


if __name__=='__main__':main()
