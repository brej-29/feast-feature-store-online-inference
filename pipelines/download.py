"""Download a public Kaggle dataset. No account or API key needed."""

import argparse
import shutil
import urllib.request
import zipfile
from pathlib import Path

from freshness.datasets import SPECS

URL = "https://www.kaggle.com/api/v1/datasets/download/{slug}"


def download(name: str, raw_root: Path = Path("data/raw")) -> Path:
    spec = SPECS[name]
    target = raw_root / name
    if all((target / f).exists() for f in spec.files):
        print(f"{name}: already in {target}")
        return target
    target.mkdir(parents=True, exist_ok=True)
    archive = target / "archive.zip"
    print(f"{name}: downloading kaggle.com/datasets/{spec.kaggle}")
    with urllib.request.urlopen(URL.format(slug=spec.kaggle), timeout=120) as response:
        with archive.open("wb") as out:
            shutil.copyfileobj(response, out)
    with zipfile.ZipFile(archive) as zf:
        for member in spec.files:
            zf.extract(member, target)
    archive.unlink()
    print(f"{name}: ready in {target}")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", nargs="+", choices=sorted(SPECS))
    for dataset in parser.parse_args().datasets:
        download(dataset)
