"""Public US product sitemap only. Follow product redirects, never crawl links."""

import gzip
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from xml.etree import ElementTree

from check_gu import read_json, write_json
from gu_links import BASE, ProductLinks
from gu_site import BLOCK, request

US = "https://www.gu-global.com/us/en/"
PRODUCTS = US + "products/"
SITEMAP = US + "sitemap_us-en_products.xml.gz"


def key(url):
    if not re.fullmatch(re.escape(PRODUCTS) + r"E[0-9]{6}-[0-9]{3}/[0-9]{2}", url):
        raise ValueError(f"Unexpected US product URL: {url}")
    return url[len(PRODUCTS) :].replace("/", "_")


def sitemap(raw):
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    root = ElementTree.fromstring(raw)
    urls = [node.findtext("{*}loc") or "" for node in root.findall("{*}url")]
    if not urls:
        raise ValueError("Empty US product sitemap")
    return {key(u): u for u in urls}


def detail(body, k):
    marker = '"pdpEntity":'
    start = body.rindex(marker) + len(marker)
    entity, _ = json.JSONDecoder().raw_decode(body[start:].lstrip())
    product = entity[k.replace("_", "-")]["product"]
    if product["productId"] + "_" + product["priceGroup"] != k or not product["images"]:
        raise ValueError(f"US product mismatch: {k}")
    return {
        field: product[field]
        for field in ("productId", "priceGroup", "name", "images", "colors")
    }


def get(url):
    for delay in (0, 2, 6):
        if delay:
            time.sleep(delay)
        code, body, redirect = request(url)
        if code not in (0, 500, 502, 503, 504):
            break
    return code, body, redirect


def collect(work):
    folder = work / "details"
    folder.mkdir(exist_ok=True, parents=True)
    listing = work / "listing.json"
    if not listing.exists():
        code, body, _ = get(SITEMAP)
        if code != 200:
            raise RuntimeError(f"US sitemap HTTP {code}")
        write_json(listing, sitemap(body))
    urls = read_json(listing)
    redirects = read_json(work / "redirects.json", {})
    stop = threading.Event()
    keys, errors = {}, {}

    def visit(k):
        path = folder / (k + ".json")
        if path.is_file() or k in redirects:
            return None
        if stop.is_set():
            return "paused after access error"
        try:
            code, body, target = get(urls[k])
            if code == 200:
                write_json(path, detail(body.decode(), k))
            elif code in (301, 302, 307, 308):
                key(target)
                redirects[k] = target
            else:
                if code in BLOCK:
                    stop.set()
                return f"HTTP {code}"
        except (KeyError, TypeError, ValueError) as exc:
            return str(exc)

    pending = list(urls)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in range(6):
            if not pending:
                break
            for i, (k, err) in enumerate(zip(pending, pool.map(visit, pending)), 1):
                if err:
                    errors[k] = err
                elif k not in redirects:
                    keys[k] = ["US"]
                if i % 200 == 0:
                    print("US", i, "/", len(pending), "errors", len(errors), flush=True)
            write_json(work / "redirects.json", redirects)
            pending = []
            for target in redirects.values():
                k = key(target)
                if k not in urls:
                    urls[k] = target
                    pending.append(k)
    for src in redirects:
        k = src
        for _ in range(6):
            if k not in redirects:
                break
            k = key(redirects[k])
        if k not in keys:
            errors[src] = "Unresolved redirect"
    counts = {"sitemap": len(read_json(listing)), "redirects": len(redirects)}
    write_json(work / "catalog.json", {"counts": counts, "keys": keys})
    write_json(work / "errors.json", errors)
    if errors or not keys:
        raise RuntimeError(
            f"US incomplete: {len(keys)} details, {len(errors)} errors: {list(errors.items())[:3]}"
        )
    return counts, keys, errors


class USLinks(ProductLinks):
    def __init__(self):
        super().__init__()
        self.checked = {}
        self.blocked = False

    def check_previous(self, work, rows):
        # US groups are already covered by the sitemap. Never query the JP API.
        pass

    def resolve(self, row):
        page = super().resolve(row)
        if not page:
            return None
        page = page.replace(BASE, PRODUCTS, 1)
        if page not in self.checked and not self.blocked:
            code, raw, _ = get(page)
            self.blocked = code in BLOCK
            match = re.search(rb">Color:\s*([0-9]{2})\s", raw)
            color = row["color"]
            self.checked[page] = code == 200 and (
                not color or bool(match and match[1].decode() == color)
            )
        return page if self.checked.get(page) else None
