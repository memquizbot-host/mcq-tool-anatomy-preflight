"""Create a checksum manifest from a trusted offline pack inventory."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.domain import file_hash
from mcqdesk.local_models import ModelPack


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("inventory", type=Path, help="JSON role/inventory description outside the offline pack")
    parser.add_argument("pack_folder", type=Path)
    args = parser.parse_args()
    folder = args.pack_folder.resolve()
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    data = {"format": 1, "context": inventory.get("context", 8192), "roles": inventory["roles"], "files": []}
    manifest = folder / "pack.json"
    if manifest.exists():
        parser.error("Use a fresh staging directory to seal a new pack.")
    seen = set()
    for entry in inventory["files"]:
        name = entry["path"]
        path = (folder / name).resolve()
        if not path.is_relative_to(folder) or path == folder or path in seen or not path.is_file():
            parser.error(f"Invalid or duplicate offline pack path: {name}")
        if not all(isinstance(entry.get(key), str) and entry[key] for key in ("version", "license", "licenseFile", "source")):
            parser.error(f"Pinned version, license, notice and source required: {name}")
        seen.add(path)
        data["files"].append({**entry, "sha256": file_hash(path)})
    if seen != {path.resolve() for path in folder.rglob("*") if path.is_file()}:
        parser.error("Include every file in the pack inventory, including libraries and notices.")
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        model = ModelPack.load(manifest)
    except BaseException:
        manifest.unlink(missing_ok=True)
        raise
    print(model.identity)


if __name__ == "__main__":
    main()
