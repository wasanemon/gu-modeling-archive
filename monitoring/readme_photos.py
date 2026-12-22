"""Build GU-README-photos.zip from the root gallery, in first appearance order."""

import hashlib
import re
from html import unescape
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PHOTO = re.compile(r"monitoring/model-1642(?:-us)?/(?:photos|shortlist)/[0-9a-f]{64}\.jpg")


def build():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    photos = {}
    for tag in re.findall(r"<img\b[^>]*>", readme):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', tag))
        src = attrs.get("src", "")
        if not src.startswith("monitoring/model-1642"):
            continue
        if not PHOTO.fullmatch(src):
            raise ValueError(f"Unexpected gallery path: {src}")
        path = ROOT / src
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != path.stem:
            raise ValueError(f"Photo checksum mismatch: {src}")
        label = re.sub(r'[\\/:*?"<>|]', "-", unescape(attrs["alt"]))
        photos.setdefault(path.stem, (label, data))

    if not photos:
        raise ValueError("No README photos found")
    with ZipFile("GU-README-photos.zip", "w") as archive:
        for index, (label, data) in enumerate(photos.values(), 1):
            # Fixed timestamps keep the archive identical on repeated builds.
            archive.writestr(ZipInfo(f"GU-README-photos/{index:03d} {label}.jpg"), data)
    print(f"Archived {len(photos)} photos")


if __name__ == "__main__":
    build()
