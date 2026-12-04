"""Read the independent sealed capture for tables and historical galleries."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from rockingest_engine import guide_capture_coverage as coverage


class IndependentCoverage(unittest.TestCase):
    def test_exact_columns_duplicate_headers_and_empty_cells(self):
        value = {'kind':'row','headers':['#','Sub Sector','Grade','Grade','Notes'],'rowIndex':21,'tablePath':'table:nth-of-type(3)',
                 'html':'<dl><dt>#</dt><dd>A</dd><dt>Sub Sector</dt><dd>Ridge</dd><dt>Grade</dt>'
                        '<dd>V4</dd><dt>Grade</dt><dd>6B</dd><dt>Notes</dt><dd></dd></dl>'}
        kind,row = coverage.contents(value)
        self.assertEqual((kind,row['number'],row['row']),('tableRow','A',21))
        self.assertEqual([(cell['column'],cell['label'],cell['text']) for cell in row['cells']],
                         [(1,'#','A'),(2,'Sub Sector','Ridge'),(3,'Grade','V4'),(4,'Grade','6B'),(5,'Notes','')])
        _,negative = coverage.contents({**value,'html':value['html'].replace('<dt>Notes</dt>','<dt>Other</dt>')})
        self.assertEqual(negative['status'],'table_cells_unverified')

    @unittest.skipUnless(os.environ.get('GUIDE_CAPTURE_RAVINA') and os.environ.get('GUIDE_CAPTURE_ESPINHACO'),
                         'requires retained original capture ZIPs')
    def test_actual_ravina_and_paginated_espinhaco(self):
        for env,suffix,wanted in (('GUIDE_CAPTURE_RAVINA','ravina-do-abrigo',32),('GUIDE_CAPTURE_ESPINHACO','espinhaco',202)):
            with self.subTest(section=suffix), patch.object(coverage.blobs,'path',return_value=Path(os.environ[env])):
                sector = 'https://www.cabodaroca.pt/sectores/'+suffix
                edition={'id':'fixture','media_type':'application/zip','original_blob':'fixture'}
                result=coverage.coverage(None,edition,sector)
                rows = [(item,refs) for item,refs in result if item['kind']=='tableRow']
                self.assertEqual(len(rows),wanted)
                self.assertTrue(all(len(item['cells'])==12 for item,_ in rows))
                self.assertGreaterEqual(len({item['locator']['stateSha256'] for item,_ in rows}),2)
                if suffix=='ravina-do-abrigo':
                    photos = [(item,refs) for item,refs in result if item['kind']=='gallery' and item['slot']==1]
                    self.assertEqual(len(photos),2)
                    for photo,refs in photos:
                        self.assertEqual(len(photo['caption'].splitlines()),16)
                        self.assertEqual(photo['originalStatus'],'bound')
                        result,mime,digest = coverage.block_evidence(edition,refs[0])
                        self.assertEqual((json.loads(result)['caption'],mime,digest),
                                         (photo['caption'],'application/json',photo['locator']['sourceSha256']))
                        with self.assertRaisesRegex(HTTPException,'coverage_source_scope_mismatch'):
                            coverage.block_evidence(edition,{**refs[0],'section':'https://other.invalid/site'})
