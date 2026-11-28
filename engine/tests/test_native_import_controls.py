import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import UUID

from fastapi import HTTPException
from rockingest_engine import api

SOURCE = UUID('00000000-0000-4000-8000-000000000001')
VERSION = UUID('00000000-0000-4000-8000-000000000002')
PAGE = UUID('00000000-0000-4000-8000-000000000003')


def request(body):
    return Mock(json=AsyncMock(return_value=body), headers={'x-engine-actor': str(SOURCE)})


class NativeControls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = MagicMock()
        conn = MagicMock()
        conn.__enter__.return_value = self.db
        self.enterContext(patch.object(api, 'connect', return_value=conn))

    async def test_budget_changes_require_current_revision_and_api_account(self):
        account={'id':str(SOURCE),'access_type':'api'}
        self.db.execute.return_value.fetchone.return_value={'revision':4,'configuration':{'connections':[account]}}
        with patch('rockingest_engine.provider_spend.bootstrap') as bootstrap, patch.object(api,'audit') as audit:
            with self.assertRaises(HTTPException) as stale:
                await api.save_provider_budget(request({'expectedRevision':3,'connectionId':str(SOURCE),'monthlyLimit':75}))
            self.assertEqual(stale.exception.status_code,409)
            bootstrap.assert_not_called()
            account['access_type']='subscription'
            with self.assertRaises(HTTPException):
                await api.save_provider_budget(request({'expectedRevision':4,'connectionId':str(SOURCE),'monthlyLimit':75}))
            bootstrap.assert_not_called();audit.assert_not_called()

    async def test_budget_rejects_invalid_money_and_preserves_revision_on_noop(self):
        for amount in (True,-1,'NaN',0.0000001,1000001):
            with self.assertRaises(HTTPException):
                await api.save_provider_budget(request({'expectedRevision':4,'connectionId':str(SOURCE),'monthlyLimit':amount}))
        account={'id':str(SOURCE),'access_type':'api'}
        self.db.execute.side_effect=[Mock(fetchone=lambda:{'revision':4,'configuration':{'connections':[account]}}),Mock(fetchone=lambda:None)]
        with patch('rockingest_engine.provider_spend.bootstrap',return_value={'account_key':'fixture'}), patch.object(api,'audit') as audit:
            self.assertEqual(await api.save_provider_budget(request({'expectedRevision':4,'connectionId':str(SOURCE),'monthlyLimit':75})),{'revision':4})
            audit.assert_not_called()

    def test_capture_search_binds_version_language_and_literal_query(self):
        self.db.execute.side_effect = [
            Mock(fetchone=lambda: {'id':VERSION,'web_recipe':'web'}),
            Mock(fetchall=lambda: [{'id':PAGE,'number':4,'title':'Guide','url':None,'sha256':'a'*64,'image_blob':None,'captured_at':None,'text':'25%'}]),
            Mock(fetchone=lambda: {'n':1}), Mock(fetchall=lambda: [{'language':'pt'}])]
        result = api.captured(SOURCE,q='25%',documentId=VERSION,language='pt',editions=True)
        self.assertEqual((result['total'],result['versionId'],result['languages'],result['items'][0]['text']), (1,str(VERSION),['pt'],'25%'))
        calls = self.db.execute.call_args_list
        self.assertEqual(calls[0].args[1],(SOURCE,VERSION))
        for call in calls[1:3]:
            self.assertEqual(call.args[1]['language'],'pt')
            self.assertEqual(call.args[1]['q'],'25%')
            self.assertIn('strpos',call.args[0])
        self.assertIn('LIMIT 30',calls[1].args[0])

    def test_foreign_edition_is_rejected_before_pages_are_read(self):
        self.db.execute.return_value.fetchone.return_value = None
        with self.assertRaises(HTTPException) as error:
            api.captured(SOURCE, documentId=VERSION)
        self.assertEqual(error.exception.status_code,404)
        self.assertEqual(self.db.execute.call_count,1)
        with self.assertRaises(HTTPException) as error:
            api.source_original(SOURCE,VERSION)
        self.assertEqual(error.exception.status_code,404)
        self.assertEqual(self.db.execute.call_args.args[1],(SOURCE,VERSION))

    async def test_metadata_noop_and_stale_version_do_not_change_precedence(self):
        self.db.execute.return_value.fetchone.return_value = {'display_name':'Guide','edition':'2','version_id':VERSION,'publication_date':'2001'}
        expected = {'displayName':'Guide','edition':'2','versionId':str(VERSION),'publicationDate':'2001'}
        body = {'displayName':'Guide','edition':'2','publicationDate':'2001'}
        with patch.object(api,'audit') as audit:
            self.assertEqual(await api.label(SOURCE, request({**body,'expected':expected})), {'id':str(SOURCE)})
            with self.assertRaises(HTTPException) as conflict:
                await api.label(SOURCE, request({**body,'publicationDate':'2025','expected':{**expected,'versionId':str(PAGE)}}))
            self.assertEqual(conflict.exception.status_code,409)
            audit.assert_not_called()
        self.assertTrue(all(call.args[0].lstrip().startswith('SELECT') for call in self.db.execute.call_args_list))

    async def test_resume_requires_the_observed_revision_and_retries_do_not_repeat_the_write(self):
        self.db.execute.return_value.fetchone.return_value = {'revision':9,'paused':True}
        with patch.object(api,'audit') as audit:
            with self.assertRaises(HTTPException) as conflict:
                await api.change_automation(request({'action':'continue','expectedRevision':8}))
            self.assertEqual(conflict.exception.status_code,409)
            self.assertEqual((await api.change_automation(request({'action':'continue','expectedRevision':9})))['state'],'active')
            self.db.execute.return_value.fetchone.return_value={'revision':10,'paused':False}
            self.assertEqual(await api.change_automation(request({'action':'continue','expectedRevision':9})),{'revision':10,'state':'active'})
            self.assertEqual(audit.call_count,1)
            self.assertEqual(sum(call.args[0].startswith('UPDATE') for call in self.db.execute.call_args_list),1)


    def test_notification_edits_reject_stale_competing_channels_and_skip_identical_retries(self):
        from rockingest_engine.notifications import notice_changed, notice_update
        current={'email':True,'whatsapp':False}
        with self.assertRaises(HTTPException) as conflict:
            notice_changed(current,{'email':False,'whatsapp':True},{'email':False,'whatsapp':False})
        self.assertEqual(conflict.exception.status_code,409)
        self.assertFalse(notice_changed(current,current,{'email':False,'whatsapp':False}))
        with self.assertRaises(HTTPException):
            notice_update({'email':True,'whatsapp':False,'expected':{'whatsapp':False}})
        self.assertTrue(notice_changed(current,{'email':True,'whatsapp':True},current))

    async def test_duplicate_account_and_model_check_requests_do_not_enqueue_again(self):
        from rockingest_engine import accounts
        body={'requestId':str(PAGE),'expectedRevision':1,'provider':'openai','accessType':'subscription','name':'Fixture'}
        config={'connections':[]}
        self.db.execute.return_value.fetchone.return_value={'revision':1,'configuration':config}
        conn=MagicMock()
        conn.__enter__.return_value=self.db
        with patch.object(accounts,'connect',return_value=conn), patch.object(accounts,'save') as save, patch.object(accounts,'audit') as audit:
            created=await accounts.create(request(body.copy()))
            self.db.execute.return_value.fetchone.return_value={'revision':2,'configuration':config}
            self.assertEqual(await accounts.create(request(body.copy())),created)
            self.assertEqual(len(config['connections']),1)
            save.assert_called_once()
            audit.assert_called_once()
        with patch.object(accounts,'enqueue') as enqueue:
            self.db.execute.return_value.fetchone.side_effect=[{'id':PAGE},None]
            for _ in range(2):
                accounts.task(self.db,SOURCE,'test',{'model':'fixture'},identifier=str(PAGE))
            enqueue.assert_called_once()
