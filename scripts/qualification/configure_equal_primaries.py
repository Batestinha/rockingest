"""Apply the owner's OpenAI/Claude primary pool to a paused isolated candidate."""
import json
from psycopg.types.json import Jsonb
from climbing_ingest_worker.task_routing import access_checked
from rockingest_engine.db import connect,audit


def main():
    with connect() as db:
        settings=db.execute('SELECT * FROM settings WHERE id=1 FOR UPDATE').fetchone()
        if not settings['paused']:raise ValueError('routing_requires_paused_candidate')
        config=settings['configuration']
        choices=[{'provider':provider,'model':model,'accessType':'subscription','endpoint':None,
                  'reasoningSettings':reasoning,'accountPreferences':[]} for provider,model,reasoning in (
            ('openai','gpt-6.1-sol',{'reasoning.effort':'high'}),('anthropic','claude-opus-5-5',{}),
            ('xai','grok-4.7',{'reasoning_effort':'high'}))]
        # Routing preference survives a temporary owner-imposed account hold.
        # A verified but disabled account stays in the pool and is never invoked.
        if not any(c['provider']=='openai' and access_checked(c,'gpt-6.1-sol',{'reasoning.effort':'high'},True)
                   for c in config['connections']):raise ValueError('openai_native_canary_required')
        for role in config['routing']['tasks']:
            config['routing']['tasks'][role]={'primary':choices[0],'fallbacks':choices[1:],'primaryCount':2}
        db.execute('UPDATE settings SET configuration=%s,revision=revision+1,updated_at=now() WHERE id=1',(Jsonb(config),))
        audit(db,None,'qualification.equal_primaries',None,{'revision':settings['revision']+1,
            'primaries':['openai:gpt-6.1-sol','anthropic:claude-opus-5-5'],'fallback':'xai:grok-4.7',
            'authority':'owner instruction 2026-10-21; isolated qualification only'})
        print(json.dumps({'revision':settings['revision']+1,'routing':config['routing']}))


if __name__=='__main__':main()
