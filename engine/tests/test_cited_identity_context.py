"""Dense catalogues must not crowd an explicitly cited source identity out."""
import copy,unittest
from unittest.mock import Mock

from rockingest_engine.db import canonical
from rockingest_engine.interpretation import identities


class CitedIdentityContextTests(unittest.TestCase):
    def row(self,key,anchor,*,page='catalogue',parent=None):
        return {'key':key,'kind':'problem','name':'Catalogue '+key+' A'*90,
                'label':'4','parent_key':parent,'path':[key],
                'citation':{'pageId':page,'pageNumber':1,'locator':{'anchorId':anchor}}}

    def retrieve(self,rows,packet,priority=(),unsupported=()):
        db=Mock();db.execute.side_effect=[Mock(fetchall=lambda:rows),
            Mock(fetchall=lambda:[{'key':r['key']} for r in rows if r['key'] not in unsupported])]
        return identities(db,'synthetic-version',packet,priority_anchors=priority)

    def test_exact_cited_entry_survives_a_crowded_catalogue_without_expanding_the_budget(self):
        rows=[self.row(str(i).zfill(4),'broad-'+str(i)) for i in range(300)]
        packet={'targets':['photo'],'anchors':[{'id':'photo','pageId':'photo-page','kind':'image'},
            {'id':'cited-row','pageId':'catalogue','kind':'text','text':'4. ?'}]}
        rows[-1]['citation']['locator']['anchorId']='cited-row';before=copy.deepcopy(rows)
        ordinary=self.retrieve(rows,packet)
        focused=self.retrieve(rows,packet,['cited-row'])
        self.assertNotIn(rows[-1]['key'],{r['key'] for r in ordinary})
        self.assertIn(rows[-1]['key'],{r['key'] for r in focused})
        self.assertLessEqual(sum(len(canonical(r)) for r in focused),64000)
        self.assertEqual(len(focused),len(ordinary))
        self.assertEqual(rows,before)

    def test_cited_foreign_original_retains_its_ancestry_but_cannot_revive_an_orphan_key(self):
        parent=self.row('parent','parent-source',page='other-article')
        child=self.row('child','native-finding-source',page='other-article',parent='parent')
        orphan=self.row('orphan','native-finding-source',page='other-article')
        packet={'targets':['photo'],'anchors':[{'id':'photo','pageId':'photo-page','kind':'image'}]}
        self.assertFalse(self.retrieve([parent,child,orphan],packet,unsupported=['orphan']))
        selected=self.retrieve([parent,child,orphan],packet,['native-finding-source'],unsupported=['orphan'])
        self.assertEqual([r['key'] for r in selected],['parent','child'])
        self.assertEqual(selected[-1]['citation']['anchorId'],'native-finding-source')
        self.assertEqual(selected[-1]['parent_key'],'parent')
