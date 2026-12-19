"""Follow public GU Japan links without using a login or following blocked routes."""

import json
import re
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from gu_site import (
    HOME,
    ORIGIN,
    WORK,
    clean,
    key_of,
    read_json,
    request,
    rules,
    sitemap,
    write_json,
)


def asset(base, link):
    try:
        u = urlsplit(urljoin(base, link.strip()))
    except ValueError:
        return
    if u.scheme != "https" or u.netloc not in {
        "image.uniqlo.com",
        "im.uniqlo.com",
        "www.gu-global.com",
    }:
        return
    if not u.path.lower().startswith(("/gu/", "/jp/", "/guk/")):
        return
    if not re.search(r"\.(jpe?g|png|webp|avif|gif)$", u.path, re.IGNORECASE):
        return
    if "/chip/" in u.path:
        return
    query = u.query
    if u.netloc in {"image.uniqlo.com", "im.uniqlo.com"}:
        query = urlencode(
            [
                (k, v)
                for k, v in parse_qsl(query)
                if k not in ("width", "height", "quality", "format")
            ]
        )
    return urlunsplit(("https", u.netloc, u.path, query, ""))


class Links(HTMLParser):
    def __init__(self, base, deny):
        super().__init__()
        self.base = base
        self.deny = deny
        self.links = set()
        self.pics = set()
        self.title = ""
        self.context = ""

    def add_image(self, src):
        image = asset(self.base, src)
        if image and not (
            image.startswith(ORIGIN + "/")
            and any(r.match(image[len(ORIGIN) :]) for r in self.deny)
        ):
            self.pics.add(image)

    def add_link(self, src):
        link = clean(self.base, src, self.deny)
        if link:
            self.links.add(link)

    def handle_starttag(self, tag, attrs):
        self.context = tag
        d = {k: v for k, v in attrs if v}
        if tag in ("a", "area", "iframe"):
            link = d.get("href") or d.get("src")
            if link:
                if asset(self.base, link):
                    self.add_image(link)
                else:
                    self.add_link(link)
        if tag in ("img", "source", "video", "picture", "amp-img"):
            for k in [
                "src",
                "poster",
                "data-src",
                "data-original",
                "data-lazy-src",
                "data-image",
            ]:
                if k in d:
                    self.add_image(d[k])
            for k in ["srcset", "data-srcset"]:
                for src in d.get(k, "").split(","):
                    if src.strip():
                        self.add_image(src.strip().split()[0])
        if tag == "meta" and (d.get("property") or d.get("name")) in (
            "og:image",
            "twitter:image",
        ):
            self.add_image(d.get("content", ""))
        if "style" in d:
            self.css(d["style"])
        if tag == "link" and d.get("rel") in ("next", "prev", "canonical"):
            self.add_link(d.get("href", ""))

    def handle_endtag(self, tag):
        self.context = ""

    def css(self, s):
        for pic in re.findall(r"""url\(\s*['"]?([^'"\)\s]+)""", s):
            self.add_image(pic)

    def handle_data(self, data):
        if self.context == "title" and not self.title:
            self.title = data.strip()[:200]
        if self.context == "style":
            self.css(data)
        if self.context == "script":
            s = data.replace(r"\/", "/").replace(r"\u002F", "/").replace(r"\u0026", "&")
            for url in re.findall(
                r'"((?:https://[^/"]+)?/(?:jp/ja/|GU/)[^"<>\s]+)"', s
            ):
                if asset(self.base, url):
                    self.add_image(url)
                elif not re.search(r"\.(js|css|svg|json|xml|ico|woff2?)$", url):
                    self.add_link(url)


def detail_links(detail, deny):
    links = set()
    for item in detail.get("nextModelProducts") or []:
        for group in item.get("priceGroups") or []:
            url = clean(HOME, f"products/{item['id']}/{group}", deny)
            if url and key_of(url):
                links.add(url)

    def visit(obj):
        if isinstance(obj, dict):
            for val in obj.values():
                visit(val)
        elif isinstance(obj, list):
            for val in obj:
                visit(val)
        elif isinstance(obj, str) and "href=" in obj.lower():
            parser = Links(HOME, deny)
            parser.feed(obj)
            parser.close()
            links.update(parser.links)

    visit(detail)
    return links


def family(u):
    parts = urlsplit(u).path.removeprefix("/jp/ja/").split("/")
    if parts[0] == "stylingbook":
        return "/".join(parts[:2])
    return parts[0] or "home"


def parse_response(u, response, deny):
    code, body, loc = response
    info = {"code": code, "links": [], "pictures": []}
    if code in (301, 302, 303, 307, 308) and loc:
        url = clean(u, loc, deny)
        if url:
            info["links"] = [url]
    if code == 200:
        parser = Links(u, deny)
        parser.feed(body.decode("utf8", "replace"))
        parser.close()
        info.update(
            links=sorted(parser.links), pictures=sorted(parser.pics), title=parser.title
        )
    return info


def traverse(seeds, deny, fetch, prior=None, workers=1, record=None):
    visited = dict(prior or {})
    blocked = {family(u) for u, v in visited.items() if v["code"] in (401, 403)}
    halted = any(v["code"] == 429 for v in visited.values())
    accessible = {family(u) for u, v in visited.items() if v["code"] == 200}
    added = set(seeds)
    for row in visited.values():
        added.update(row["links"])
    pending = deque(sorted(added - visited.keys(), reverse=True))
    deferred = set()
    active = {}

    def fetch_and_parse(u):
        return parse_response(u, fetch(u), deny)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or active:
            while pending and len(active) < workers:
                u = pending.popleft()
                category = family(u)
                if halted or category in blocked:
                    deferred.add(u)
                    continue
                if category not in accessible and any(
                    family(a) == category for a in active.values()
                ):
                    pending.appendleft(u)
                    break
                active[pool.submit(fetch_and_parse, u)] = u
            if not active:
                continue
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                u = active.pop(future)
                info = future.result()
                visited[u] = info
                if info["code"] == 200:
                    accessible.add(family(u))
                if info["code"] in (401, 403):
                    blocked.add(family(u))
                if info["code"] == 429:
                    halted = True
                if record:
                    record(u, info)
                for child in info["links"]:
                    if child not in added:
                        added.add(child)
                        pending.append(child)
    return visited, {key_of(u) for u in added if key_of(u)}, deferred


def pages():
    if not (WORK / "maps.json").exists():
        sitemap()
    deny, _ = rules((WORK / "robots.txt").read_text())
    urls = read_json(WORK / "maps.json")["urls"]
    seeds = {
        clean(HOME, u, deny)
        for u in [HOME, *urls, *read_json(WORK / "detail-links.json", [])]
    }
    seeds.discard(None)
    prior = read_json(WORK / "pages.json", {})
    journal = WORK / "visited.jsonl"
    if journal.exists():
        with journal.open() as file:
            for line in file:
                try:
                    u, info = json.loads(line)
                except ValueError:
                    continue
                prior[u] = info
    # Retry only transient failures. Retain denials and 404s for the day.
    for u, info in list(prior.items()):
        if info["code"] == 0 or 500 <= info["code"] < 600:
            seeds.add(u)
            del prior[u]
    # Keep a discovery tree. Shared navigation links and banners need one origin.
    links = {link for x in prior.values() for link in x["links"]}
    pics = {pic for x in prior.values() for pic in x["pictures"]}
    counts = Counter(x["code"] for x in prior.values())

    def get(u):
        time.sleep(0.35)
        return request(u)

    with journal.open("a") as log:

        def record(u, info):
            info["links"] = [child for child in info["links"] if child not in links]
            info["pictures"] = [pic for pic in info["pictures"] if pic not in pics]
            links.update(info["links"])
            pics.update(info["pictures"])
            log.write(json.dumps([u, info], ensure_ascii=False) + "\n")
            log.flush()
            counts[info["code"]] += 1
            if sum(counts.values()) % 250 == 0 or counts[info["code"]] == 1:
                print(
                    "Pages",
                    dict(counts),
                    "links",
                    len(links),
                    "assets",
                    len(pics),
                    flush=True,
                )

        visited, keys, deferred = traverse(
            seeds, deny, get, prior, workers=5, record=record
        )
    write_json(WORK / "pages.json", visited)
    write_json(WORK / "linked-products.json", sorted(keys - {key_of(u) for u in urls}))
    write_json(WORK / "deferred.json", sorted(deferred))
    print(
        "Page responses",
        dict(counts),
        "deferred",
        len(deferred),
        "linked products",
        len(keys),
        "image urls",
        len(pics),
        flush=True,
    )


if __name__ == "__main__":
    pages()
