import unittest

from gu_pages import detail_links, traverse
from gu_site import HOME, clean, key_of, rules


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.deny, self.maps = rules(
            "User-agent: *\nDisallow: /jp/ja/*/size\nDisallow: /*?follow=no\nSitemap: "
            + HOME
            + "map.xml\nSitemap: https://www.gu-global.com/us/en/index.xml"
        )

    def test_scope(self):
        self.assertEqual(self.maps, [HOME + "map.xml"])
        for link in [
            "//example.org/jp/ja/",
            "javascript:alert(1)",
            "/us/en/",
            "/jp/ja/cart",
            "/jp/ja/mypage/orders",
            "men/size",
            "a?follow=no",
            "https://user@www.gu-global.com/jp/ja/foo",
        ]:
            self.assertIsNone(clean(HOME, link, self.deny), link)
        self.assertEqual(
            clean(HOME, "outfit?featureId=42&utm_source=test#top", self.deny),
            HOME + "outfit?featureId=42",
        )
        self.assertEqual(
            key_of(
                clean(HOME, "products/E361587-001/00?colorDisplayCode=69", self.deny)
            ),
            "E361587-001_00",
        )

    def test_graph(self):
        html = {
            HOME: '<a href="feature/a">A</a>',
            HOME
            + "feature/a": '<a href="../">loop</a><a href="../products/E361587-001/00">p</a><a href="b">b</a>',
            HOME
            + "feature/b": '<img data-src="https://image.uniqlo.com/GU/cover.jpg"><a href="//example.com">external</a>',
        }
        html[HOME + "products/E361587-001/00"] = '<a href="../../feature/b">related</a>'
        calls = []

        def fetch(url):
            calls.append(url)
            return 200, html[url].encode(), ""

        visited, keys, deferred = traverse({HOME}, self.deny, fetch)
        self.assertEqual(len(calls), 4)
        self.assertEqual(keys, {"E361587-001_00"})
        self.assertEqual(
            visited[HOME + "feature/b"]["pictures"],
            ["https://image.uniqlo.com/GU/cover.jpg"],
        )
        self.assertFalse(deferred)

    def test_block(self):
        visited, _keys, deferred = traverse(
            {HOME + "feature/1", HOME + "feature/2"},
            self.deny,
            lambda _: (403, b"", ""),
        )
        self.assertEqual(len(visited), 1)
        self.assertEqual(deferred, {HOME + "feature/1"})

    def test_redirect(self):
        visited, _, _ = traverse(
            {HOME}, self.deny, lambda _: (302, b"", "https://elsewhere.com/jp/ja/")
        )
        self.assertEqual(visited[HOME]["links"], [])

    def test_product_references(self):
        d = {
            "nextModelProducts": [{"id": "E123456-000", "priceGroups": ["01"]}],
            "images": [
                {"text": '<a href="/jp/ja/products/E999111-001/?from=length">see</a>'}
            ],
        }
        self.assertEqual(
            detail_links(d, self.deny),
            {HOME + "products/E123456-000/01", HOME + "products/E999111-001/00"},
        )
        self.assertIsNone(clean(HOME, HOME + "abc/%2E%2e/mypage", self.deny))

    def test_limit(self):
        seeds = {HOME, HOME + "feature/1", HOME + "products/E123456-000/00"}
        visited, keys, deferred = traverse(seeds, self.deny, lambda _: (429, b"", ""))
        self.assertEqual(len(deferred), 2)
        self.assertIn("E123456-000_00", keys)
        self.assertEqual(
            traverse(seeds, self.deny, lambda _: self.fail(), visited)[2], deferred
        )

    def test_image_reuse(self):
        import sqlite3

        from gu_site_review import reusable

        db = sqlite3.connect(":memory:")
        db.execute("create table checked(url text, day text)")
        data = {
            u: {"slot": "main", "page": HOME + u}
            for u in ["today", "updated", "page", "old", "new"]
        }
        data["page"]["slot"] = "page/1"
        db.executemany(
            "insert into checked values(?,?)",
            [
                ("today", "2026-12-19"),
                ("updated", "2026-12-18"),
                ("page", "2026-12-18"),
                ("old", "2026-10-11"),
            ],
        )
        self.assertEqual(
            reusable(data, db, {HOME + "updated": "2026-12-19"}, "2026-12-19"),
            {"today"},
        )
        db.close()
