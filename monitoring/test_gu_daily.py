import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from check_gu import read_json, write_json
from gu_daily import run, select_images
from gu_links import page_key
from gu_us import PRODUCTS, SITEMAP, USLinks, collect, key, sitemap

PID = "E123456-000"
URL = PRODUCTS + PID + "/00"
ALT = PRODUCTS + PID + "/01"
IMAGE = "https://image.uniqlo.com/GU/demo.jpg"
PRODUCT = {
    "productId": PID,
    "priceGroup": "00",
    "name": "shirt",
    "colors": [{"displayCode": "69"}],
    "images": {
        "main": {"69": {"image": IMAGE, "model": [{"modelId": 1642}]}},
        "sub": [
            {"image": IMAGE + "?2"},
            {"image": IMAGE + "?3", "model": [{"modelId": 123}]},
        ],
    },
}
HTML = (
    '<script>{"pdpEntity":'
    + json.dumps({PID + "-00": {"product": PRODUCT}})
    + "}</script>"
).encode()
XML = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{ALT}</loc></url></urlset>'.encode()


class DailyTests(unittest.TestCase):
    def test_across_groups_and_duplicate_tags(self):
        rows = [
            {"product": p, "url": u, "models": m}
            for p, u, m in [
                ("a", "plain", []),
                ("b", "outside", []),
                ("a", "tagged", ["5"]),
                ("a", "tagged", []),
                ("a", "main", []),
                ("a", "main", ["1642"]),
                ("b", "non_target", ["16421"]),
            ]
        ]
        self.assertEqual(select_images(rows, False), {"plain"})
        self.assertEqual(
            select_images(rows, True), {"plain", "outside", "tagged", "non_target"}
        )

    def test_redirect_and_same_day_resume(self):
        responses = {
            SITEMAP: (200, gzip.compress(XML), ""),
            ALT: (301, b"", URL),
            URL: (200, HTML, ""),
        }
        with (
            TemporaryDirectory() as t,
            patch("gu_us.request", side_effect=responses.get) as fetch,
        ):
            p = Path(t)
            self.assertEqual(
                collect(p), ({"sitemap": 1, "redirects": 1}, {key(URL): ["US"]}, {})
            )
            self.assertEqual(read_json(p / "details" / (key(URL) + ".json")), PRODUCT)
            collect(p)
            self.assertEqual(fetch.call_count, 3)

    def test_reject_bad_map_and_redirect(self):
        for data in (b"<urlset/>", XML.replace(b"/us/en/", b"/jp/ja/")):
            with self.assertRaises(ValueError):
                sitemap(data)
        for result in [
            (301, b"", ALT),
            (301, b"", "https://example.org/"),
            (403, b"", ""),
            (200, b"empty", ""),
        ]:
            with (
                TemporaryDirectory() as t,
                patch("gu_us.request", side_effect=[(200, XML, ""), result]) as fetch,
            ):
                with self.assertRaises(RuntimeError):
                    collect(Path(t))
                self.assertEqual(fetch.call_count, 2)

    def test_us_selected_color(self):
        for color in ("09", "69"):
            with patch(
                "gu_us.get", return_value=(200, f">Color: {color} NAVY<".encode(), "")
            ) as fetch:
                links = USLinks()
                links.add(PRODUCT)
                row = {"product": PID, "group": "01", "color": "69", "name": "shirt"}
                page = links.resolve(row)
                self.assertEqual(page_key(page), (PID, "00") if color == "69" else None)
                fetch.assert_called_once_with(URL + "?colorDisplayCode=69")

    def test_daily_weekly_and_partial(self):
        for day, count in [("2026-12-20", 2), ("2026-12-21", 1)]:
            with TemporaryDirectory() as t:
                root = Path(t) / "archive"
                work = Path(t) / "work"
                write_json(work / "details" / (key(URL) + ".json"), PRODUCT)

                def scan(work, urls, engine, count=count):
                    self.assertEqual(len(urls), count)
                    return {
                        "total": count,
                        "checked": count,
                        "matches": [],
                        "errors": {},
                    }

                with (
                    patch(
                        "gu_daily.gu_catalog.collect", return_value=({}, [key(URL)], {})
                    ),
                    patch(
                        "gu_models.Fetcher", return_value=lambda u: b"\xff\xd8\xffdemo"
                    ),
                    patch.dict(
                        "sys.modules", {"gu_match": unittest.mock.Mock(THRESHOLD=0.363)}
                    ),
                    patch("gu_daily.scan_faces", side_effect=scan) as faces,
                ):
                    report = run("jp", day, root, work)
                    self.assertTrue(report["complete"])
                    self.assertEqual(
                        report["scope"], "weekly" if count == 2 else "daily"
                    )
                    faces.side_effect = ValueError("unavailable")
                    with self.assertRaises(ValueError):
                        run("jp", day, root, work)
                    status = read_json(root / "runs" / day / "monitor.json")
                    self.assertFalse(status["complete"])
                    self.assertTrue(status["id_complete"])
                    self.assertEqual(
                        len(read_json(root / "baseline.json")["photos"]), 1
                    )
