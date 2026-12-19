"""Review and store supplemental image candidates without affecting the main gallery."""

import fcntl
import hashlib
import subprocess
import sys
from html import escape

from check_gu import Fetcher, FetchError, save_image
from gu_models import gallery
from gu_site import ARCHIVE
from gu_site_review import (
    PREV,
    WORK,
    database,
    inventory,
    read_json,
    write_json,
)


def prepare(data, db):
    paths = read_json(WORK / "hair.json", [])
    seen = {r["digest"] for r in paths}
    for u, digest in db.execute(
        "SELECT url,digest FROM checked WHERE reviewed=0 ORDER BY rowid"
    ):
        if u in data and digest not in seen and (PREV / (digest + ".jpg")).exists():
            paths.append({"url": u, "digest": digest})
            seen.add(digest)
    write_json(WORK / "hair.json", paths)
    out = WORK / "sheets"
    out.mkdir(exist_ok=True)
    for i in range(0, len(paths), 100):
        part = paths[i : i + 100]
        dest = out / f"sheet-{i + 1}-{i + len(part)}.jpg"
        if dest.exists():
            continue
        subprocess.run(
            [
                "magick",
                "montage",
                "-font",
                "/System/Library/Fonts/Helvetica.ttc",
                *[str(PREV / (x["digest"] + ".jpg")) for x in part],
                "-tile",
                "10x",
                "-geometry",
                "90x120+1+1",
                str(dest),
            ],
            check=True,
        )
    print(
        "Hair review",
        len(paths),
        "reviewed through",
        read_json(WORK / "through.json", 0),
        "sheets",
        out,
        flush=True,
    )


def archive(data, db, through=None, chosen=()):
    with (WORK / "candidate.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return save_locked(data, db, through, chosen)


def save_locked(data, db, through=None, chosen=()):
    folder = ARCHIVE / "candidates"
    folder.mkdir(parents=True, exist_ok=True)
    picks = {
        u for (u,) in db.execute("SELECT url FROM checked WHERE similar=1") if u in data
    }
    hair = set()
    if through is not None:
        paths = read_json(WORK / "hair.json", [])
        if not read_json(WORK / "through.json", 0) <= through <= len(paths) or not all(
            1 <= n <= through for n in chosen
        ):
            raise ValueError("Invalid position")
        hair = {paths[i - 1]["url"] for i in chosen}
    records = read_json(ARCHIVE / "candidates.json", [])
    saved = {(x["url"], x.get("digest")): x for x in records}
    lookup = dict(db.execute("SELECT url,digest FROM checked"))
    prior = {x["sha256"] for x in records}
    if through is not None and any(
        lookup.get(x["url"]) != x["digest"] for x in paths[:through]
    ):
        raise RuntimeError("Image changed during review")
    fetch = Fetcher()
    errors = {}
    for u in sorted(hair | picks):
        if u not in data or u not in lookup:
            errors[u] = "Not in current catalog"
            continue
        k = (u, lookup[u])
        if k not in saved:
            f = WORK / "original.tmp"
            try:
                if u.startswith("https://im.uniqlo.com/GU/"):
                    subprocess.run(
                        [
                            "curl",
                            "-sSf",
                            "--proto",
                            "=https",
                            "--max-time",
                            "30",
                            "--max-filesize",
                            "25000000",
                            "-o",
                            str(f),
                            u,
                        ],
                        check=True,
                    )
                    if not f.read_bytes().startswith(
                        (b"\xff\xd8\xff", b"\x89PNG", b"RIFF")
                    ):
                        raise ValueError("Invalid image")
                    digest = hashlib.sha256(f.read_bytes()).hexdigest()
                else:
                    digest = save_image(fetch, u, f)
                name = folder / (digest + ".jpg")
                f.replace(name)
                row = dict(
                    data[u],
                    sha256=digest,
                    digest=k[1],
                    file="candidates/" + name.name,
                    reasons=[],
                )
                records.append(row)
                saved[k] = row
            except (FetchError, ValueError, OSError, subprocess.SubprocessError) as exc:
                errors[u] = str(exc)
                if any(code in str(exc) for code in ["403", "401", "429"]):
                    break
                continue
        row = saved[k]
        for reason, group in [("face", picks), ("hair", hair)]:
            if u in group and reason not in row["reasons"]:
                row["reasons"].append(reason)
    for x in records:
        if (
            hashlib.sha256((ARCHIVE / x["file"]).read_bytes()).hexdigest()
            != x["sha256"]
        ):
            raise ValueError("Photo damaged")
    write_json(ARCHIVE / "candidates.json", records)
    gallery(
        [
            dict(
                x,
                name=(
                    "・".join(
                        "髪型" if r == "hair" else "顔の類似" for r in x["reasons"]
                    )
                )
                + "　"
                + x["name"],
            )
            for x in records
        ],
        "サイト巡回で見つけた候補",
        "未確認の候補です。異なるモデルも含まれます。",
        ARCHIVE / "shortlist.html",
    )
    p = ARCHIVE / "shortlist.html"
    p.write_text(
        p.read_text()
        .replace('href="index.html"', 'href="../index.html"')
        .replace('href="shortlist.html"', 'href="../shortlist.html"')
    )
    if through is not None and not errors:
        with db:
            for i, x in enumerate(paths[:through], 1):
                db.execute(
                    "UPDATE checked SET reviewed=1,hair=max(hair,?) WHERE digest=?",
                    (int(i in chosen), x["digest"]),
                )
        write_json(WORK / "through.json", through)
    write_json(WORK / "save-errors.json", errors)
    md = [
        "# サイト巡回で見つけた候補",
        "",
        "[通常一覧の掲載写真](../../../README.md) · [巡回記録](runs)",
        "",
        "顔の類似または髪型で選んだ未確認の候補です。",
        "",
    ]
    seen = set()
    for x in records:
        if x["sha256"] in seen:
            continue
        seen.add(x["sha256"])
        labels = "・".join("髪型" if r == "hair" else "顔の類似" for r in x["reasons"])
        md.append(
            f'<a href="{x["file"]}"><img width="210" src="{x["file"]}" alt="{escape(x["name"])}"></a><br>'
        )
        md.append(f'{labels}　<a href="{escape(x["page"])}">{escape(x["name"])}</a>')
        md.append("")
    (ARCHIVE / "README.md").write_text("\n".join(md).rstrip() + "\n")
    print(
        "Candidates",
        len(records),
        "new photos",
        len({x["sha256"] for x in records} - prior),
        "errors",
        len(errors),
    )
    if errors:
        raise RuntimeError("Incomplete downloads")


if __name__ == "__main__":
    data = inventory()
    db = database()
    if len(sys.argv) == 1:
        prepare(data, db)
        archive(data, db)
    else:
        archive(data, db, int(sys.argv[1]), set(map(int, sys.argv[2:])))
