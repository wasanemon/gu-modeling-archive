"""Run one country's daily ID archive and daily/weekly face review."""

import argparse
import fcntl
import hashlib
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import gu_catalog
import gu_models
import gu_us
from check_gu import ROOT, Fetcher, FetchError, now, read_json, thumbnail, write_json
from gu_links import ProductLinks
from gu_review import CACHE, TARGET
from gu_shortlist import save_candidates


def select_images(rows, weekly):
    # One URL can occur in multiple groups. Collect all tags before filtering.
    products = {x["product"] for x in rows if TARGET in x["models"]}
    known = {x["url"] for x in rows if TARGET in x["models"]}
    if weekly:
        return {x["url"] for x in rows} - known
    tagged = {x["url"] for x in rows if x["models"]}
    return {x["url"] for x in rows if x["product"] in products} - tagged


def scan_faces(work, urls, engine):
    import cv2
    import numpy as np

    # Only the current day's completed comparisons survive retries. Never persist vectors.
    cache = work / ("daily-decisions-" + engine.version + ".json")
    decisions = read_json(cache, {})
    pending = sorted(urls - decisions.keys())
    errors = {}
    fetch = Fetcher()
    fetch.deadline = time.monotonic() + 4 * 3600

    def preview(url):
        data = fetch(thumbnail(url).replace("width=300", "width=640"))
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("Invalid image")
        return image

    with ThreadPoolExecutor(max_workers=5) as pool:
        for i in range(0, len(pending), 20):
            batch = {u: pool.submit(preview, u) for u in pending[i : i + 20]}
            blocked = False
            for u, future in batch.items():
                try:
                    _, match = engine.matches(future.result())
                    decisions[u] = bool(match)
                except (
                    FetchError,
                    ValueError,
                    OSError,
                    subprocess.TimeoutExpired,
                    cv2.error,
                ) as exc:
                    errors[u] = str(exc)
                    blocked |= getattr(
                        exc, "kind", ""
                    ) == "access_denied" or "HTTP 429" in str(exc)
            if i % 200 == 0 or blocked or len(errors) > 20:
                write_json(cache, decisions)
                print(
                    "Face check",
                    len(urls & decisions.keys()),
                    "/",
                    len(urls),
                    "errors",
                    len(errors),
                    flush=True,
                )
            if blocked or len(errors) > 20:
                break
    write_json(cache, decisions)
    return {
        "total": len(urls),
        "checked": len(urls & decisions.keys()),
        "matches": sorted(u for u in urls if decisions.get(u)),
        "errors": errors,
    }


def verify(root, rows):
    for x in rows:
        if hashlib.sha256((root / x["file"]).read_bytes()).hexdigest() != x["sha256"]:
            raise ValueError("Photo checksum mismatch: " + x["file"])


def run(market, day, root, work):
    run_dir = root / "runs" / day
    run_dir.mkdir(exist_ok=True, parents=True)
    weekly = date.fromisoformat(day).weekday() == 6
    report = {
        "date": day,
        "market": market,
        "scope": "weekly" if weekly else "daily",
        "complete": False,
        "id_complete": False,
    }
    try:
        collect = gu_us.collect if market == "us" else gu_catalog.collect
        links = gu_us.USLinks() if market == "us" else ProductLinks()
        counts, keys, errors = collect(work)
        result = gu_models.archive(
            work, counts, keys, errors, run_dir, links, market, root
        )
        if not result["complete"]:
            raise RuntimeError("Incomplete ID archive, previous baseline retained")
        current = read_json(root / "baseline.json")["photos"]
        verify(root, current)
        report.update(
            id_complete=True,
            products=result["products"],
            photos=result["unique_photos"],
            details=result["checked_details"],
            changes=result["changes"],
        )
        write_json(run_dir / "monitor.json", report)

        from gu_match import THRESHOLD, Compare

        rows = [
            x
            for k in keys
            for x in gu_models.entries(read_json(work / "details" / (k + ".json")))
        ]
        urls = select_images(rows, weekly)
        if weekly and not urls:
            raise ValueError("Empty weekly comparison set")
        engine = Compare()
        faces = scan_faces(work, urls, engine)
        write_json(work / "daily-face-result.json", faces)
        picked = set(faces["matches"])
        report.update(
            checked=faces["checked"],
            total=faces["total"],
            threshold=THRESHOLD,
            matched=len(picked),
            errors=len(faces["errors"]),
        )
        previous = {x["sha256"] for x in read_json(root / "shortlist.json", [])}
        save_candidates(
            work, picked, "face", root=root, market=market, links=links, engine=engine
        )
        candidates = read_json(root / "shortlist.json")
        verify(root, candidates)
        report["new_candidates"] = len({x["sha256"] for x in candidates} - previous)
        gu_models.render_main(current, market, root)
        if faces["errors"] or faces["checked"] != len(urls):
            raise RuntimeError("Face comparison incomplete")
        report["complete"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        write_json(run_dir / "monitor.json", report)
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=["jp", "us"])
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    day = now()[:10]
    market = args.market
    root = args.archive or ROOT / ("model-1642" if market == "jp" else "model-1642-us")
    work = CACHE / day if market == "jp" else CACHE / "us" / day
    work.mkdir(parents=True, exist_ok=True)
    lock = ROOT / ".model.lock" if market == "jp" else CACHE / "us.lock"
    with lock.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(market, day, root, work)


if __name__ == "__main__":
    main()
