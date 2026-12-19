"""Archive GU sitemap discoveries, preserving the regular catalog baseline."""

import csv
import hashlib
import json
import subprocess
import sys
from collections import Counter

from check_gu import Fetcher, FetchError, now, save_image
from gu_models import DEST, entries, gallery
from gu_review import TARGET
from gu_site import (
    ARCHIVE,
    CURRENT,
    DAY,
    WORK,
    key_of,
    read_json,
    write_json,
)


def source(key):
    name = key + ".json"
    current = CURRENT / "details" / name
    return read_json(current if current.exists() else WORK / "details" / name)


def data():
    statuses = read_json(WORK / "products.json", {})
    for k, s in statuses.items():
        if s in ("ok", "catalog"):
            yield k, s, source(k)


def placements():
    for k, s, d in data():
        shown = {
            c["displayCode"]
            for c in d.get("colors", [])
            if c.get("display", {}).get("showFlag", True)
        }
        for x in entries(d):
            x["visible_color"] = x["color"] in shown if x["color"] else None
            if x["visible_color"] is False:
                x["page"] = x["page"].split("?")[0]
            yield s, x
    for u, info in read_json(WORK / "pages.json", {}).items():
        for i, img in enumerate(info.get("pictures", [])):
            yield (
                "page",
                {
                    "page": u,
                    "url": img,
                    "product": "GU",
                    "name": info.get("title") or u,
                    "slot": f"page/{i}",
                    "group": "JP",
                    "models": [],
                    "color": None,
                },
            )


def summarize():
    maps = read_json(WORK / "maps.json")
    status = read_json(WORK / "products.json", {})
    keys = (
        {key_of(u) for u in maps["urls"] if key_of(u)}
        | set(read_json(WORK / "linked-products.json", []))
        | set(read_json(CURRENT / "catalog.json", {}).get("keys", {}))
    )
    failures = {
        k: status.get(k, "pending")
        for k in sorted(keys)
        if status.get(k) not in ("catalog", "ok")
    }
    pages = read_json(WORK / "pages.json", {})
    deferred = read_json(WORK / "deferred.json", [])
    featured = []
    assets = set()
    other = set()
    known = set()
    tagged = set()
    page_assets = set()
    records = set()
    baseline = read_json(DEST / "baseline.json", {})["photos"]
    local = {x["url"]: x for x in baseline}
    for s, x in placements():
        assets.add(x["url"])
        if s == "page":
            page_assets.add(x["url"])
        else:
            records.add((x["page"].split("?")[0], x["url"]))
        if s == "catalog":
            known.add(x["url"])
        if TARGET in x["models"]:
            tagged.add(x["url"])
        if s != "catalog":
            other.add(x["url"])
        if s == "ok" and (TARGET in x["models"] or x["url"] in local):
            featured.append(x)
    for u, info in pages.items():
        for img in info["pictures"]:
            if (img in local or img in tagged) and (u, img) not in records:
                featured.append(
                    {
                        "page": u,
                        "url": img,
                        "product": "GU",
                        "name": info.get("title") or u,
                        "slot": "HTML",
                        "group": "JP",
                        "models": [],
                        "color": None,
                    }
                )
    other -= known | tagged
    folder = ARCHIVE / "photos"
    folder.mkdir(parents=True, exist_ok=True)
    fetch = Fetcher()
    photos = {}
    errors = {}
    for u in sorted({x["url"] for x in featured}):
        if u in local:
            ref = local[u]
            photos[u] = {"file": "../" + ref["file"], "sha256": ref["sha256"]}
        else:
            try:
                temp = WORK / "matched.tmp"
                digest = save_image(fetch, u, temp)
                path = folder / (digest + ".jpg")
                temp.replace(path)
                photos[u] = {"file": "photos/" + path.name, "sha256": digest}
            except (FetchError, ValueError, OSError, subprocess.SubprocessError) as e:
                errors[u] = str(e)
                if "403" in str(e) or "429" in str(e):
                    break
    rows = [dict(x, **photos[x["url"]]) for x in featured if x["url"] in photos]
    for x in rows:
        if (
            hashlib.sha256((ARCHIVE / x["file"]).read_bytes()).hexdigest()
            != x["sha256"]
        ):
            raise ValueError("Checksum mismatch")
    old = read_json(ARCHIVE / "baseline.json", [])
    existing = {x["sha256"] for x in baseline + old}
    new = {x["sha256"] for x in rows} - existing
    complete = not failures and not errors and not maps["errors"] and bool(keys)
    urls = set(maps["urls"]) | set(pages) | set(deferred)
    page_errors = {u: a["code"] for u, a in pages.items() if a["code"] != 200}
    report = {
        "discovered": len(urls),
        "linked_outside_sitemaps": len(urls - set(maps["urls"])),
        "product_html": sum(x["code"] == 200 for u, x in pages.items() if key_of(u)),
        "nonproduct_html": sum(
            x["code"] == 200 for u, x in pages.items() if not key_of(u)
        ),
        "html_image_urls": len(page_assets),
        "unique_match_photos": len({x["sha256"] for x in rows}),
        "unavailable_colors": sum(x.get("visible_color") is False for x in rows),
        "checked": now(),
        "sitemaps": len(maps["counts"]),
        "sitemap_errors": maps["errors"],
        "listed": len(maps["urls"]),
        "products": len(keys),
        "regular": sum(v == "catalog" for v in status.values()),
        "extra": sum(v == "ok" for v in status.values()),
        "product_errors": len(failures),
        "pages": dict(Counter(str(a["code"]) for a in pages.values())),
        "deferred": len(deferred),
        "image_urls": len(assets),
        "extra_for_review": len(other - known),
        "matched_records": len(rows),
        "new_photos": len(new),
        "photo_errors": errors,
        "product_scan_complete": complete,
        "html_complete": bool(pages)
        and not deferred
        and all(200 <= a["code"] < 400 for a in pages.values()),
    }
    run = ARCHIVE / "runs" / DAY
    write_json(run / "summary.json", report)
    write_json(run / "matches.json", rows)
    with (run / "coverage.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["URL", "sitemap", "HTML", "product API"])
        for u in sorted(urls):
            state = pages.get(u, {}).get(
                "code", "deferred" if u in deferred else "excluded"
            )
            writer.writerow(
                [u, int(u in maps["urls"]), state, status.get(key_of(u), "")]
            )
    write_json(
        run / "exceptions.json",
        {"products": failures, "pages": page_errors, "deferred": deferred},
    )
    write_json(WORK / "additional.json", sorted(other - known))
    if complete:
        write_json(ARCHIVE / "baseline.json", rows)
    if complete or not (ARCHIVE / "index.html").exists():
        display = [
            dict(
                x,
                name=x["name"]
                + ("（色を選択できません）" if x.get("visible_color") is False else ""),
            )
            for x in rows
        ]
        note = "通常一覧の外でモデルIDまたは写真URLが一致した記録です。画面での表示は保証されません。"
        if not complete:
            note += " 商品の確認が一部未完了です。"
        gallery(display, "サイト巡回で見つかった掲載先", note, ARCHIVE / "index.html")
        p = ARCHIVE / "index.html"
        p.write_text(
            p.read_text()
            .replace('href="index.html"', 'href="../index.html"')
            .replace('href="shortlist.html"', 'href="../shortlist.html"')
        )
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return report


if __name__ == "__main__":
    r = summarize()
    if not r["product_scan_complete"]:
        sys.exit(2)
