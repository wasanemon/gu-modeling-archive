import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
import gu_models as g
from gu_catalog import catalog, FetchError
import json

url='https://image.uniqlo.com/GU/test.jpg'
d=dict(productId='E123456-000',priceGroup='00',name='test',images={
    'chip':{'image':url},'main':{'08':{'image':url,'model':[{'modelId':1642}]}},
    'sub':[{'imageUrl':url+'?2','model':[{'modelId':'16421'}]},{'image':url+'?3'}]})

class Tests(unittest.TestCase):
    def test_parse(self):
        rows=list(g.entries(d))
        self.assertEqual([r['models'] for r in rows],[['1642'],['16421'],[]])
        self.assertEqual([r['slot'] for r in rows],['main/08','sub/0','sub/1'])
        self.assertTrue(rows[0]['page'].endswith('colorDisplayCode=08'))

    def test_replacement(self):
        row=dict(next(g.entries(d)),sha256='a')
        update=dict(row,sha256='b')
        self.assertEqual(g.diff([row],[update]),dict(added=[],changed=[update],absent=[]))

    def test_partial(self):
        with TemporaryDirectory() as tmp,patch.object(g,'DEST',Path(tmp)),patch.object(g,'save_image') as save:
            path=Path(tmp)
            g.write_json(path/'details/a.json',d)
            def fake(fetch,u,p):
                p.write_bytes(b'photo')
                return g.hashlib.sha256(b'photo').hexdigest()
            save.side_effect=fake
            old=dict(photos=[dict(next(g.entries(d)),sha256='a',url=url+'old')])
            g.write_json(path/'baseline.json',old)
            result=g.archive(path,{},['a','b'],{'b':'unavailable'},path/'runs')
            self.assertFalse(result['complete'])
            self.assertEqual(result['changes']['absent'],0)
            self.assertEqual(g.read_json(path/'baseline.json'),old)
            self.assertEqual(save.call_count,1)
            with self.assertRaises(ValueError):g.review(path,path/'runs')

    def test_duplicate_listing(self):
        bad=json.dumps(dict(status='ok',result=dict(pagination=dict(offset=0,count=2,total=2),items=[d,d])))
        with TemporaryDirectory() as tmp,self.assertRaises(FetchError):
            catalog(lambda u:bad,Path(tmp))
