from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

root = Path(SPECPATH).resolve().parents[1]
fixtures = root / "tests" / "fixtures"
datas = [
    (str(path), "mcqdesk/assets") for path in (root / "mcqdesk" / "assets").iterdir() if path.is_file()
]
datas += [(str(fixtures / name), "mcqdesk/fixtures")
          for name in ("synthetic_book.pdf", "split_bank.pdf", "split_bank.txt")]
datas += [(str(root / "THIRD_PARTY_NOTICES.md"), ".")]
binaries, imports = [], []
for name in ("pypdfium2_raw", "pypdfium2", "reportlab"):
    module_data, module_binaries, module_imports = collect_all(name)
    datas.extend(module_data)
    binaries.extend(module_binaries)
    imports.extend(module_imports)
for name in ("docx", "jsonschema_specifications"):
    datas.extend(collect_data_files(name))
a = Analysis([str(root / "packaging/windows/start.py")], pathex=[str(root)], binaries=binaries, datas=datas,
             hiddenimports=imports, hookspath=[], excludes=["pytest"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="MCQDesk", console=False, debug=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="MCQDesk", upx=False)
