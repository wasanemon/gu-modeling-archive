import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gu_models
from gu_links import ProductLinks, product_url
from gu_shortlist import merge


def detail(group, colors, product="E360420-000", name="カーゴ"):
    return {
        "name": name,
        "productId": product,
        "priceGroup": group,
        "colors": [{"displayCode": c, "display": {"showFlag": True}} for c in colors],
        "images": {
            "main": {
                "69": {
                    "image": "https://image.uniqlo.com/GU/navy.jpg",
                    "model": [{"modelId": "1642"}],
                }
            }
        },
    }


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.links = ProductLinks()
        self.source = detail("00", ["09"])
        self.target = detail("01", ["36", "69"])
        self.links.add(self.source)
        self.links.add(self.target)
        self.row = dict(
            next(gu_models.entries(self.source)), sha256="sha", file="photos/navy.jpg"
        )
        self.url = product_url("E360420-000", "01", "69")

    def test_shared_image_remains_one_link_with_two_source_records(self):
        other = dict(self.row, group="01", page=self.url)
        before = self.row.copy()
        self.links.apply([self.row, other])
        self.assertEqual(self.row["group"], "00")
        self.assertEqual(self.row["page"], self.url)
        self.assertEqual(
            gu_models.diff([before], [self.row]),
            {"added": [], "changed": [], "absent": []},
        )
        with TemporaryDirectory() as tmp:
            page = Path(tmp) / "gallery.html"
            gu_models.gallery([self.row, other], "title", "note", page)
            html = page.read_text()
            self.assertEqual(html.count(self.url), 1)
            self.assertNotIn(before["page"], html)
            self.assertIn("E360420-000 / 01 · 69", html)

    def test_original_when_both_offer_color(self):
        self.links.add(detail("00", ["69"]))
        self.assertEqual(self.links.resolve(self.row), self.row["page"])
        self.assertEqual(
            self.links.resolve(dict(self.row, color=None)),
            product_url("E360420-000", "00"),
        )

    def test_hidden_or_missing_never_links_to_default_color(self):
        self.target["colors"][1]["display"]["showFlag"] = False
        self.links.add(self.target)
        self.assertIsNone(self.links.resolve(self.row))
        self.links.apply([self.row])
        with TemporaryDirectory() as tmp:
            page = Path(tmp) / "gallery.html"
            gu_models.gallery([self.row], "", "", page)
            self.assertIn("リンク未確認", page.read_text())
            self.assertIn("photos/navy.jpg", page.read_text())
            self.assertNotIn("colorDisplayCode", page.read_text())

    def test_design_must_match_number_name_and_be_unambiguous(self):
        links = ProductLinks()
        links.add(detail("00", ["69"], "E360420-002", "別商品"))
        links.add(detail("00", ["69"], "E360421-000"))
        self.assertIsNone(links.resolve(self.row))
        links.add(detail("00", ["69"], "E360420-001"))
        self.assertEqual(
            links.resolve(self.row), product_url("E360420-001", "00", "69")
        )
        links.add(detail("00", ["69"], "E360420-003"))
        self.assertIsNone(links.resolve(self.row))

    def test_url_update_keeps_both_reasons(self):
        rows = merge(
            [dict(self.row, page=self.url, reasons=["face"])], [self.row], "hair"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reasons"], ["face", "hair"])

    def test_prior_unlisted_target_revalidated_only_if_needed(self):
        links = ProductLinks()
        links.add(self.source)
        with TemporaryDirectory() as tmp, patch("gu_catalog.collect") as collect:
            folder = Path(tmp)

            def simulate(work):
                gu_models.write_json(work / "details/E360420-000_01.json", self.target)
                return {}, ["E360420-000_01"], {}

            collect.side_effect = simulate
            prior = dict(self.row, page=self.url)
            links.check_previous(folder, [prior])
            self.assertEqual(links.resolve(self.row), self.url)
            links.check_previous(folder, [prior])
            collect.assert_called_once()
