# Third-party components
This source pilot pins Python packages in `requirements.lock` and Windows build tooling in `requirements-build.lock`. It does not contain their wheel files or runtime model weights. Windows builds copy third-party notices from the installed distributions and carry the verified offline pack separately.
| Component | License or upstream notice |
|---|---|
| CPython 3.12 | [PSF license and bundled components](https://docs.python.org/3/license.html) |
| Tcl/Tk | [Tcl/Tk licensing](https://www.tcl.tk/software/tcltk/license.html) |
| pypdfium2 / PDFium | [Apache-2.0 or BSD-3-Clause and bundled PDFium notices](https://pypdfium2.readthedocs.io/en/stable/readme.html) |
| pypdf | [BSD-3-Clause](https://github.com/py-pdf/pypdf/blob/main/LICENSE) |
| Pillow | [MIT-CMU](https://github.com/python-pillow/Pillow/blob/main/LICENSE) |
| NumPy and BLAS | [BSD-3-Clause and bundled numerical libraries](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| jsonschema, referencing and rpds-py | [jsonschema MIT](https://github.com/python-jsonschema/jsonschema/blob/main/COPYING), [referencing MIT](https://github.com/python-jsonschema/referencing/blob/main/COPYING), [rpds-py MIT](https://github.com/crate-py/rpds/blob/main/LICENSE) |
| ReportLab and Vera fonts | [ReportLab project and BSD license](https://pypi.org/project/reportlab/), [Bitstream Vera font permission](https://www.gnome.org/fonts/) |
| python-docx and lxml | [python-docx MIT](https://github.com/python-openxml/python-docx/blob/master/LICENSE), [lxml licenses](https://lxml.de/FAQ.html#what-is-the-license-for-lxml) |
| Tesseract and English trained data | [Tesseract Apache-2.0 and dependencies](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE), [tessdata_fast license](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE) |
| llama.cpp | [MIT](https://github.com/ggml-org/llama.cpp/blob/master/LICENSE) and the pinned build's native dependency notices |
| PyInstaller | [GPL with bundling exception](https://pyinstaller.org/en/stable/license.html) |
The offline pack inventory records the exact versions, SHA-256, licenses, notices and origins of the assets selected for a build. Preserve upstream redistribution notices when preparing the pack.
