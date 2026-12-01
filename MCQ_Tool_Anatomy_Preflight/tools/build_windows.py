"""Build the offline install folder and installer on Windows x64."""
from __future__ import annotations

import argparse
from importlib import metadata
import json
from pathlib import Path
import platform
import struct
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check_locked():
    for filename in ("requirements.lock", "requirements-build.lock"):
        for line in (ROOT / filename).read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            name, version = line.split("==")
            if metadata.version(name) != version:
                raise ValueError(f"Install {name}=={version} from the offline wheelhouse.")


def license_files(destination):
    destination.mkdir()
    for name in ("pip", "attrs", "charset-normalizer", "jsonschema", "jsonschema-specifications", "lxml", "numpy",
                 "Pillow", "pypdf", "pypdfium2", "python-docx", "referencing", "reportlab", "rpds-py", "typing-extensions",
                 "PyInstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes"):
        distribution = metadata.distribution(name)
        target = destination / name
        for entry in distribution.files or ():
            base = Path(entry).name.casefold()
            if not any(word in base for word in ("license", "licence", "copying", "notice")):
                continue
            if base.endswith((".py", ".pyc")):
                continue
            path = Path(distribution.locate_file(entry))
            if path.is_file():
                target.mkdir(exist_ok=True)
                output = target / ("_".join(entry.parts[-2:]))
                shutil.copy2(path, output)
    shutil.copy2(ROOT / "THIRD_PARTY_NOTICES.md", destination)


def verify_x64_executable(path):
    with path.open("rb") as source:
        header = source.read(64)
        if len(header) == 64 and header[:2] == b"MZ":
            offset = struct.unpack_from("<I", header, 60)[0]
            source.seek(offset)
            pe = source.read(6)
            if pe == b"PE\0\0" + struct.pack("<H", 0x8664):
                return
    raise ValueError(f"{path.name} is not a Windows x64 executable.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iscc", type=Path)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().casefold() not in {"amd64", "x86_64"} or sys.version_info[:2] != (3, 12) or sys.getwindowsversion().build < 22000:
        parser.error("Run this build under 64-bit CPython 3.12 on Windows 11 x64.")
    from mcqdesk.domain import file_hash
    from mcqdesk.local_models import ModelPack
    check_locked()
    pack = ModelPack.load(args.pack)
    if any(pack.members[role].suffix.lower() != ".exe" for role in ("server", "ocr")):
        parser.error("The offline pack must include Windows x64 EXE assets.")
    for role in ("server", "ocr"):
        verify_x64_executable(pack.members[role])
    iscc = str(args.iscc.resolve()) if args.iscc else shutil.which("ISCC.exe")
    if not iscc or not Path(iscc).is_file():
        parser.error("Install the Inno Setup compiler and supply --iscc.")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(output / "frozen"),
                    "--workpath", str(output / "build"), str(ROOT / "packaging/windows/MCQDesk.spec")], cwd=ROOT, check=True)
    application = output / "frozen" / "MCQDesk"
    verify_x64_executable(application / "MCQDesk.exe")
    license_files(application / "third-party-licenses")
    bundle = output / "offline-pack"
    bundle.mkdir()
    for name, path in pack.files.items():
        target = bundle / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    manifest = bundle / "pack.json"
    shutil.copy2(pack.manifest, manifest)
    if ModelPack.load(manifest).identity != pack.identity:
        raise RuntimeError("The staged offline pack did not preserve its integrity.")
    subprocess.run([iscc, f"/DAppSource={application}", f"/DOutputRoot={output}",
                    str(ROOT / "packaging/windows/Installer.iss")], check=True)
    setup = output / "MCQDesk-Setup-x64.exe"
    receipt = {"installer": setup.name, "sha256": file_hash(setup), "offlinePack": "offline-pack/pack.json",
               "packIdentity": pack.identity, "buildWindows": platform.platform(), "python": platform.python_version()}
    (output / "build-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(setup)


if __name__ == "__main__":
    main()
