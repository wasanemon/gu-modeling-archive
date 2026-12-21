"""Resolve display links independently of the product detail that supplied a photo."""

import re
from collections import defaultdict

from check_gu import read_json, write_json

BASE = "https://www.gu-global.com/jp/ja/products/"
KEY = re.compile(r"(E[0-9]{6}-[0-9]{3})/([0-9]{2})")


def page_key(page):
    if page and page.startswith((BASE, "https://www.gu-global.com/us/en/products/")):
        match = KEY.fullmatch(page.split("/products/", 1)[1].split("?")[0])
        if match:
            return match.groups()


def product_url(product, group, color=None):
    url = f"{BASE}{product}/{group}"
    if color:
        url += f"?colorDisplayCode={color}"
    return url


class ProductLinks:
    """Use only displayed color options. Image sets can span several price groups."""

    def __init__(self):
        self.options = {}
        self.by_number = defaultdict(set)

    def add(self, detail):
        pid, group = detail["productId"], detail["priceGroup"]
        if not KEY.fullmatch(f"{pid}/{group}"):
            return
        colors = {
            c["displayCode"]
            for c in detail.get("colors", [])
            if c.get("display", {}).get("showFlag", True)
            and re.fullmatch(r"[0-9]{2}", c.get("displayCode", ""))
        }
        self.options[pid, group] = (detail["name"], colors)
        self.by_number[pid[:7]].add((pid, group))

    @classmethod
    def load(cls, work):
        links = cls()
        for folder in (work, work / "link-check"):
            for path in sorted((folder / "details").glob("*.json")):
                links.add(read_json(path))
        return links

    def resolve(self, row):
        pid, group, color = row["product"], row["group"], row["color"]
        if not KEY.fullmatch(f"{pid}/{group}"):
            return row.get("page")  # Non-product archive entries
        choices = []
        for target in self.by_number.get(pid[:7], ()):
            name, colors = self.options[target]
            if not colors or (color and color not in colors):
                continue
            if target == (pid, group):
                return product_url(*target, color)
            # Some designs under the same six-digit article have distinct suffixes.
            if target[0] == pid or (color and name == row["name"]):
                choices.append(target)
        same = [t for t in choices if t[0] == pid]
        if same:
            return product_url(*min(same), color)
        if len(choices) == 1:
            return product_url(*choices[0], color)
        return None

    def apply(self, rows):
        for row in rows:
            row["page"] = self.resolve(row)

    def check_previous(self, work, rows):
        """Recheck known missing destinations only. Never expand the photo scan."""
        from gu_catalog import collect

        extra = work / "link-check"
        keys = {}
        for row in rows:
            if self.resolve(row):
                continue
            for key in ((row["product"], row["group"]), page_key(row.get("page"))):
                if not key or key in self.options or key[0][:7] != row["product"][:7]:
                    continue
                if KEY.fullmatch("/".join(key)):
                    keys["_".join(key)] = []
        if not keys or read_json(extra / "errors.json", {}):
            return
        existing = read_json(extra / "catalog.json", {"keys": {}})
        keys.update(existing["keys"])
        write_json(extra / "catalog.json", {"counts": {}, "keys": keys})
        _, _, errors = collect(extra)
        for key in keys.keys() - errors.keys():
            self.add(read_json(extra / "details" / (key + ".json")))
