"""Daily public JP sitemap and internal link traversal, independent of the live catalog."""

import gzip
import posixpath
import re
import subprocess
import time
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from check_gu import API, ROOT, now, read_json, write_json
from gu_review import CACHE

ORIGIN = "https://www.gu-global.com"
HOME = ORIGIN + "/jp/ja/"
PRODUCT = re.compile(r"^/jp/ja/products/(E\d{6}-\d{3})/(\d{2})/?$")
ARCHIVE = ROOT / "model-1642" / "site"
DAY = now()[:10]
WORK = CACHE / "website" / DAY
CURRENT = CACHE / DAY
BLOCK = {401, 403, 429}


def request(url, limit=16000000):
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc != "www.gu-global.com":
        raise ValueError("outside GU")
    c = subprocess.run(
        [
            "curl",
            "-sS",
            "--proto",
            "=https",
            "--compressed",
            "--max-time",
            "30",
            "--max-filesize",
            str(limit),
            "--connect-timeout",
            "10",
            "--globoff",
            "-w",
            "\n%{http_code}\n%{redirect_url}",
            url,
        ],
        check=False,
        capture_output=True,
    )
    body, code, location = c.stdout.rsplit(b"\n", 2)
    return (
        int(code) if not c.returncode else 0,
        body,
        location.decode(errors="replace"),
    )


def rules(text):
    active = False
    deny = []
    maps = []
    for line in text.splitlines():
        key, _, val = line.partition("#")[0].partition(":")
        key = key.strip().lower()
        val = val.strip()
        if key == "user-agent":
            active = val == "*"
        if key == "sitemap" and val.startswith(HOME):
            maps.append(val)
        if active and key == "disallow" and val:
            deny.append(
                re.compile(
                    "^"
                    + re.escape(val.rstrip("$")).replace(r"\*", ".*")
                    + ("$" if val.endswith("$") else "")
                )
            )
    return deny, maps


def clean(base, link, deny):
    try:
        p = urlsplit(urljoin(base, link.strip()))
        if p.scheme not in ("http", "https") or p.netloc != "www.gu-global.com":
            return
        path = unquote(p.path)
        if any(c in path for c in ("\\", "?", "#", "%")) or any(
            ord(c) < 32 for c in path
        ):
            return
        path = posixpath.normpath(path) + ("/" if path.endswith("/") else "")
        if path == "/jp/ja":
            path += "/"
        if re.fullmatch(r"/jp/ja/products/E[0-9]{6}-[0-9]{3}/?", path):
            path = path.rstrip("/") + "/00"
        if PRODUCT.fullmatch(path):
            path = path.rstrip("/")
        if not path.startswith("/jp/ja/") and path != "/jp/ja":
            return
        if re.search(
            r"(?i)/(cart|checkout|login|logout|account|mypage|member|register|orders?|wishlist|favorites?|payment|oauth|password|auth|subscribe|unsubscribe)(/|$)",
            path,
        ):
            return
        if re.search(
            r"(?i)\.(?:jpe?g|webp|avif|pdf|mp4|gif|svg|js|css|zip|png|woff2?)$", path
        ):
            return
        if any(r.match(path + "?" + p.query) for r in deny):
            return
        q = [
            (k, v)
            for k, v in parse_qsl(p.query)
            if not k.lower().startswith(("utm_", "gclid", "fbclid"))
            and k not in ("from", "ref", "sizeDisplayCode", "colorDisplayCode", "sort")
            and not re.search(r"(?i)token|session|email|password", k)
        ]
        if PRODUCT.fullmatch(path):
            q = []
        query = urlencode(sorted(q))
        if any(r.match(path + ("?" + query if query else "")) for r in deny):
            return
        from urllib.parse import quote

        return urlunsplit(
            ("https", p.netloc, quote(path, safe="/~:@!$&()*+,=-"), query, "")
        )
    except ValueError:
        return


def sitemap():
    WORK.mkdir(parents=True, exist_ok=True)
    code, body, _ = request(ORIGIN + "/robots.txt")
    if code != 200:
        raise RuntimeError("robots.txt " + str(code))
    text = body.decode()
    deny, queue = rules(text)
    (WORK / "robots.txt").write_text(text)
    if not queue:
        raise RuntimeError("No Japanese sitemaps")
    done = set()
    urls = {}
    errors = {}
    counts = {}
    while queue:
        u = queue.pop(0)
        if u in done or any(r.match(urlsplit(u).path) for r in deny):
            continue
        done.add(u)
        code, data, _ = request(u)
        if code != 200:
            errors[u] = code
            if code in BLOCK:
                break
            continue
        if data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)
        root = ET.fromstring(data)
        counts[u] = len(root)
        for tag in root:
            loc = tag.findtext("{*}loc", "").strip()
            if tag.tag.endswith("sitemap"):
                if loc.startswith(HOME):
                    queue.append(loc)
            elif loc.startswith(HOME):
                urls[loc] = tag.findtext("{*}lastmod", "")
    write_json(WORK / "maps.json", {"counts": counts, "urls": urls, "errors": errors})
    print("Sitemaps", len(counts), "URLs", len(urls), "errors", errors, flush=True)
    return urls, deny


def key_of(u):
    m = PRODUCT.fullmatch(urlsplit(u).path)
    return "_".join(m.groups()) if m else None


def api_checks(keys, deny):
    out = WORK / "details"
    out.mkdir(parents=True, exist_ok=True)
    report = WORK / "products.json"
    status = read_json(report, {})
    queue = []
    for key in sorted(keys, reverse=True):
        if not re.fullmatch("E[0-9]{6}-[0-9]{3}_[0-9]{2}", key):
            raise ValueError(key)
        if (CURRENT / "details" / (key + ".json")).exists():
            status[key] = "catalog"
        elif (out / (key + ".json")).exists():
            status[key] = "ok"
        elif status.get(key) not in BLOCK | {404, 410}:
            queue.append(key)
    print("Product keys", len(keys), "to fetch", len(queue), flush=True)
    if any(x in BLOCK for x in status.values()):
        return
    for start in range(0, len(queue), 100):
        batch = queue[start : start + 100]
        args = [
            "curl",
            "--silent",
            "--show-error",
            "--parallel",
            "--parallel-max",
            "5",
            "--compressed",
            "--proto",
            "=https",
            "--globoff",
            "--connect-timeout",
            "10",
            "--max-time",
            "30",
            "--max-filesize",
            "4000000",
            "-w",
            "%{urlnum} %{http_code} %{exitcode}\n",
        ]
        sent = []
        for key in batch:
            pid, group = key.split("_")
            url = f"{API}/products/{pid}/price-groups/{group}/details"
            if any(r.match(urlsplit(url).path) for r in deny):
                status[key] = "excluded"
                continue
            args.extend(["-o", str(out / (key + ".tmp")), url])
            sent.append(key)
        if not sent:
            continue
        p = subprocess.run(args, check=False, capture_output=True, text=True)
        codes = {
            int(i): int(c) if e == "0" else 0
            for i, c, e in re.findall(r"^(\d+) (\d+) (\d+)$", p.stdout, re.MULTILINE)
        }
        for i, key in enumerate(sent):
            tmp = out / (key + ".tmp")
            status[key] = codes.get(i, 0)
            if status[key] == 200:
                try:
                    raw = read_json(tmp)
                    d = raw["result"]
                    if (
                        raw["status"] != "ok"
                        or key != d["productId"] + "_" + d["priceGroup"]
                        or not d.get("images")
                    ):
                        raise ValueError()
                    write_json(out / (key + ".json"), d)
                    status[key] = "ok"
                except (TypeError, KeyError, ValueError):
                    status[key] = "invalid"
            tmp.unlink(missing_ok=True)
        write_json(report, status)
        if start % 500 == 0:
            print(
                "Processed",
                len(status),
                "of",
                len(keys),
                "success",
                sum(x in ("ok", "catalog") for x in status.values()),
                flush=True,
            )
        if any(x in BLOCK for x in status.values()) or all(
            status[x] == 0 for x in sent
        ):
            break
        time.sleep(0.4)
    write_json(report, status)


def products():
    if not (WORK / "maps.json").exists():
        urls, deny = sitemap()
    else:
        deny, _ = rules((WORK / "robots.txt").read_text())
        urls = read_json(WORK / "maps.json")["urls"]
    keys = {key_of(u) for u in urls if clean(HOME, u, deny) and key_of(u)}
    keys.update(read_json(WORK / "linked-products.json", []))
    keys.update(read_json(CURRENT / "catalog.json", {}).get("keys", {}))
    api_checks(keys, deny)


def expand():
    """Continue to a fixed point after the catalog and sitemap API pass."""
    from gu_pages import detail_links, pages

    deny, _ = rules((WORK / "robots.txt").read_text())
    processed = set()
    while True:
        statuses = read_json(WORK / "products.json", {})
        links = set()
        for key, state in statuses.items():
            if state not in ("catalog", "ok") or key in processed:
                continue
            processed.add(key)
            d = read_json(
                (CURRENT if state == "catalog" else WORK) / "details" / (key + ".json")
            )
            links.update(detail_links(d, deny))
        previous = set(read_json(WORK / "detail-links.json", []))
        if not links - previous:
            return
        write_json(WORK / "detail-links.json", sorted(links | previous))
        pages()
        extra = set(read_json(WORK / "linked-products.json", [])) - statuses.keys()
        if not extra:
            return
        api_checks(extra, deny)


if __name__ == "__main__":
    products()
    expand()
