"""Incrementally screen supplemental GU images and prepare separate haircut sheets."""

import hashlib
import re
import sqlite3
import subprocess
import sys
import time
from datetime import date
from urllib.parse import urlsplit

from check_gu import now, thumbnail
from gu_site import BLOCK, DAY, WORK, read_json, write_json
from gu_site_photos import TARGET, placements

DB = WORK.parent / "screen.sqlite3"
PREV = WORK.parent / "previews"


def inventory():
    source = {}
    seen = set()
    for typ, x in placements():
        u = x["url"]
        if typ == "catalog" or TARGET in x["models"]:
            seen.add(u)
            continue
        source.setdefault(u, x)
    return {u: x for u, x in source.items() if u not in seen}


def database():
    db = sqlite3.connect(DB, timeout=30)
    db.execute(
        "CREATE TABLE IF NOT EXISTS checked(url TEXT PRIMARY KEY, day TEXT, digest TEXT, face INTEGER, similar INTEGER, reviewed INTEGER, hair INTEGER)"
    )
    return db


def fetch(batch, folder):
    args = [
        "curl",
        "--silent",
        "--show-error",
        "--parallel",
        "--parallel-max",
        "8",
        "--proto",
        "=https",
        "--globoff",
        "--connect-timeout",
        "10",
        "--max-time",
        "25",
        "--max-filesize",
        "8000000",
        "-w",
        "%{urlnum} %{http_code} %{exitcode}\\n",
    ]
    files = []
    for u in batch:
        if urlsplit(u).netloc not in (
            "image.uniqlo.com",
            "im.uniqlo.com",
            "www.gu-global.com",
        ) or not u.startswith("https://"):
            raise ValueError("Invalid image host")
        dest = folder / (hashlib.sha256(u.encode()).hexdigest() + ".tmp")
        files.append(dest)
        src = (
            thumbnail(u).replace("width=300", "width=192")
            if u.startswith("https://image.uniqlo.com/GU/")
            else u
        )
        args += ["-o", str(dest), src]
    p = subprocess.run(args, check=False, capture_output=True, text=True)
    codes = {
        int(i): int(c) if e == "0" else 0
        for i, c, e in re.findall(r"^(\d+) (\d+) (\d+)$", p.stdout, re.MULTILINE)
    }
    return [(u, codes.get(i, 0), files[i]) for i, u in enumerate(batch)]


def reusable(data, db, stamps, day):
    # New URLs and newly dated products are always checked. Spread repeat checks
    # of older stable assets across 30 days, including those without lastmod.
    result = set()
    for u, checked in db.execute("SELECT url,day FROM checked"):
        if u not in data:
            continue
        if checked == day:
            result.add(u)
            continue
        row = data[u]
        if row["slot"].startswith("page"):
            continue
        updated = stamps.get(row["page"].split("?")[0], "")[:10]
        if updated > checked:
            continue
        start = date.fromisoformat(checked).toordinal()
        end = date.fromisoformat(day).toordinal()
        slot = int(hashlib.sha256(u.encode()).hexdigest()[:8], 16) % 30
        if (start - slot) // 30 == (end - slot) // 30:
            result.add(u)
    return result


def scan(watch=False):
    import cv2 as cv

    from gu_match import Compare

    PREV.mkdir(parents=True, exist_ok=True)
    db = database()
    model = Compare()
    status = WORK / "visual-status.json"
    errors = read_json(WORK / "visual-errors.json", {})
    if any(c in BLOCK for c in errors.values()):
        raise RuntimeError("Access denied; no further requests")
    stamps = read_json(WORK / "maps.json")["urls"]
    attempted = set()
    last = 0
    since_save = 0
    from gu_site_candidates import archive

    while True:
        data = inventory()
        today = reusable(data, db, stamps, DAY)
        reused = len(today)
        write_json(
            status,
            {
                "checked": reused,
                "known": len(data),
                "reused": reused,
                "errors": len(errors),
                "time": now(),
            },
        )
        pending = [
            u
            for u in data
            if u not in today and u not in attempted and errors.get(u) not in (404, 410)
        ]
        pending.sort(
            key=lambda u: (
                not data[u]["slot"].startswith("page"),
                "/jp/" not in u,
                not bool(data[u]["models"]),
                not re.search("_sub(18|19)_", u),
            )
        )
        if not pending:
            if watch and not (WORK / "additional.json").exists():
                time.sleep(20)
                continue
            break
        for offset in range(0, len(pending), 100):
            group = pending[offset : offset + 100]
            attempted.update(group)
            for u, code, tmp in fetch(group, WORK):
                if code != 200 or not tmp.exists():
                    errors[u] = code
                    tmp.unlink(missing_ok=True)
                    continue
                img = cv.imread(str(tmp))
                if img is None:
                    errors[u] = "invalid"
                    tmp.unlink()
                    continue
                digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
                errors.pop(u, None)
                if img.shape[1] > 720:
                    img = cv.resize(
                        img,
                        (720, round(img.shape[0] * 720 / img.shape[1])),
                        interpolation=cv.INTER_AREA,
                    )
                face, match = model.matches(img)
                keep = (
                    face
                    or bool(data[u]["models"])
                    or bool(re.search("_sub(18|19)_", u))
                    or data[u]["slot"].startswith("page")
                )
                if keep:
                    tmp.replace(PREV / (digest + ".jpg"))
                else:
                    tmp.unlink()
                db.execute(
                    "INSERT INTO checked VALUES(?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET day=excluded.day,digest=excluded.digest,face=excluded.face,similar=excluded.similar,reviewed=CASE WHEN checked.digest=excluded.digest THEN checked.reviewed ELSE excluded.reviewed END,hair=CASE WHEN checked.digest=excluded.digest THEN checked.hair ELSE 0 END",
                    (u, DAY, digest, int(face), int(match), int(not keep), 0),
                )
                today.add(u)
            db.commit()
            report = {
                "checked": len(today & data.keys()),
                "known": len(data),
                "reused": reused,
                "errors": len(errors),
                "time": now(),
            }
            write_json(status, report)
            write_json(WORK / "visual-errors.json", errors)
            if len(attempted) - last >= 500 or offset == 0:
                print(report, flush=True)
                last = len(attempted)
            if (
                any(c in BLOCK for c in errors.values())
                or sum(errors.get(u) == 0 for u in group) > 20
            ):
                raise RuntimeError(
                    "Image host unavailable; resume temporary failures only"
                )
            since_save += len(group)
            if since_save >= 5000:
                archive(data, db)
                since_save = 0
        if not watch:
            break
    if since_save:
        archive(data, db)
    db.close()
    if errors:
        raise SystemExit(2)


if __name__ == "__main__":
    scan("--watch" in sys.argv)
