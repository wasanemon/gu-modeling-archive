import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_gu as gu


def item(key='E361123-000', rank=1):
    return dict(product_key=key, rank=rank, name='商品', canonical_url='https://example.com/' + key,
                image_url='https://image.uniqlo.com/a.jpg?width=300', image_sha256='old')


def payload():
    return dict(status='ok', result=dict(pagination=dict(total=1, offset=0, count=1), items=[dict(
        productId='E361123-000', priceGroup='00', name='商品', representativeColorDisplayCode='08',
        images=dict(main={'08': dict(image='https://image.uniqlo.com/a.jpg')}))]))


class MonitorTests(unittest.TestCase):
    def test_missing_catalog_color_resolved_from_same_product_details(self):
        p = payload()
        p['result']['items'][0]['images']['main'] = {'09': {'image': 'https://image.uniqlo.com/other.jpg'}}
        detail = dict(status='ok', result=dict(productId='E361123-000', priceGroup='00',
                     images={'main': {'08': {'image': 'https://image.uniqlo.com/exact.jpg'}}}))
        fetch = unittest.mock.Mock(return_value=json.dumps(detail).encode())
        items, _ = gu.normalize(p, fetch)
        self.assertEqual(items[0]['image_url'], 'https://image.uniqlo.com/exact.jpg?width=300')
        self.assertEqual(items[0]['image_source'], 'product_details')
        fetch.assert_called_once_with(gu.API + '/products/E361123-000/price-groups/00/details')

    def test_missing_color_does_not_use_wrong_product_or_color(self):
        p = payload()
        p['result']['items'][0]['images']['main'] = {}
        for product_id, color in [('E361123-001', '08'), ('E361123-000', '09')]:
            detail = dict(status='ok', result=dict(productId=product_id, priceGroup='00',
                         images={'main': {color: {'image': 'https://image.uniqlo.com/wrong.jpg'}}}))
            with self.assertRaises(gu.FetchError):
                gu.normalize(p, lambda url: json.dumps(detail).encode())

    def test_reordering_is_separate_from_content_changes(self):
        old = dict(items=[item(), item('E361123-001', 2)])
        current = copy.deepcopy(old['items'][::-1])
        for rank, p in enumerate(current, 1):
            p['rank'] = rank
            p['price'] = 999  # Price is deliberately not a monitored change.
        diff = gu.compare(old, current)
        self.assertEqual(diff['entered'], [])
        self.assertEqual(diff['changed'], [])
        self.assertEqual(len(diff['reordered']), 2)

    def test_same_url_image_replacement_detected(self):
        old = item()
        current = dict(old, image_sha256='new')
        self.assertEqual(gu.compare(dict(items=[old]), [current])['changed'][0]['fields'], ['image_sha256'])

    def test_window_exit_is_not_deletion_and_suffix_is_distinct(self):
        diff = gu.compare(dict(items=[item()]), [item('E361123-001')])
        self.assertEqual(diff['entered'], ['E361123-001'])
        self.assertEqual(diff['left_window'], ['E361123-000'])

    def test_incomplete_and_duplicate_catalog_rejected(self):
        p = payload()
        p['result']['pagination']['total'] = 2
        with self.assertRaises(gu.FetchError):
            gu.normalize(p)
        p['result']['pagination']['count'] = 2
        p['result']['items'] *= 2
        with self.assertRaises(gu.FetchError):
            gu.normalize(p)

    def test_thumbnail_failure_preserves_baseline_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gu.write_json(root / 'baseline.json', dict(items=[item()]))
            original = (root / 'baseline.json').read_bytes()
            def fetch(url):
                if url == gu.CATALOG:
                    return json.dumps(payload()).encode()
                raise gu.FetchError('HTTP 403', 'access_denied')
            result = gu.run_check(root, fetch)
            self.assertEqual(result['status'], 'failed')
            self.assertFalse(result['baseline_updated'])
            self.assertEqual((root / 'baseline.json').read_bytes(), original)

    def test_failed_candidate_retried_even_with_no_listing_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gu.write_json(root / 'baseline.json', dict(items=[item('E361122-000')]))
            def fetch(url):
                return json.dumps(payload()).encode() if url == gu.CATALOG else b'\xff\xd8\xffimage'
            with patch.object(gu, 'archive_candidate', side_effect=gu.FetchError('temporary failure')):
                first = gu.run_check(root, fetch)
            self.assertEqual(first['status'], 'partial')
            self.assertIn('E361123-000', gu.read_json(root / 'pending_candidates.json'))
            with patch.object(gu, 'archive_candidate', return_value={'saved': True}) as save:
                second = gu.run_check(root, fetch)
                save.assert_called_once()
            self.assertEqual(second['status'], 'success')
            self.assertEqual(second['previous_status'], 'partial')
            self.assertFalse(second['meaningful'])
            self.assertEqual(gu.read_json(root / 'pending_candidates.json'), {})


if __name__ == '__main__':
    unittest.main()
