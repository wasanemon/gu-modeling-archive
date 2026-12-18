import unittest
from unittest.mock import patch
import gu_shortlist as s

class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.item=dict(url='a',page='b',slot='main/00',sha256='abc')

    def test_face_without_hair(self):
        self.assertEqual(s.merge([], [self.item], 'face')[0]['reasons'],['face'])

    def test_hair_without_face(self):
        self.assertEqual(s.merge([], [self.item], 'hair')[0]['reasons'],['hair'])

    def test_both_orders_and_retry(self):
        for reasons in [('face','hair','face'),('hair','face','hair')]:
            rows=[]
            for reason in reasons: rows=s.merge(rows,[self.item],reason)
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['reasons'],['face','hair'])

    def test_neither(self):
        self.assertEqual(s.merge([],[],'face'),[])

    def test_legacy_and_replaced(self):
        rows=s.merge([self.item],[self.item,dict(self.item,sha256='def')],'face')
        self.assertEqual([x['reasons'] for x in rows],[['face','hair'],['face']])

    def test_face_queue_independent_of_review(self):
        day=s.CACHE/'2026-12-18'
        with patch.object(s,'save_candidates') as save:
            s.save_face_candidates(day,dict(date=day.name,matches=['a','a']))
            save.assert_called_once_with(day,{'a'},'face')
            with self.assertRaises(ValueError):
                s.save_face_candidates(day,dict(date='2026-12-17',matches=['a']))
