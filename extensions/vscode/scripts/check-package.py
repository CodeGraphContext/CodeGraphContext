"""Check a built VSIX against this checkout and a separately verified CGC asset."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ASSETS = {"cgc-windows.exe", "cgc-linux-x86_64", "cgc-macos-arm64"}


def digest(stream):
    checksum = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(block)
    return checksum.hexdigest()


def check_package(archive, engine):
    if engine.name not in ASSETS or not engine.stat().st_size:
        raise ValueError("Expected a nonempty CGC release asset with its original filename")
    expected = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    binary = "extension/bin/" + engine.name
    with ZipFile(archive) as package:
        files = package.namelist()
        for name in ("extension/package.json", "extension.vsixmanifest",
                     "extension/" + expected["main"].removeprefix("./"), binary):
            if files.count(name) != 1 or not package.getinfo(name).file_size:
                raise ValueError(f"Missing, empty or duplicate entry {name}")
        manifest = json.loads(package.read("extension/package.json"))
        for field in ("publisher", "name", "version", "main"):
            if manifest.get(field) != expected[field]:
                raise ValueError(f"Packaged {field} differs from the checkout")
        with package.open(binary) as bundled, engine.open("rb") as reference:
            if digest(bundled) != digest(reference):
                raise ValueError("Bundled CGC differs from the supplied release asset")
    return f"{expected['publisher']}.{expected['name']} {expected['version']} with {engine.name}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("engine", type=Path)
    args = parser.parse_args()
    print(check_package(args.archive, args.engine))
