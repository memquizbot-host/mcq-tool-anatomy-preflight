# Windows build and offline validation
The build targets Windows 11 x64 (build 22000 and later). A successful clean-machine run is required before publishing a supported Windows release.
## Builder
Use x64 CPython 3.12 and the Inno Setup command-line compiler. Before transferring to the offline builder, acquire all Windows wheels pinned in both lock files and an approved Windows x64 model pack. Keep the wheelhouse and pack outside this repository.
```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --no-index --find-links C:\wheelhouse --no-deps -r requirements.lock -r requirements-build.lock
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe tools\verify_handoff.py
.venv\Scripts\python.exe tools\build_windows.py --pack C:\mcq-pack\pack.json --iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" --output release
```
The build generates a per-user setup executable and a separate verified offline pack. On the end-user machine, copy both to local disk, install the application, then open **Local model pack** and choose `offline-pack\pack.json` before importing scanned content. The app does not require Python, an account, a subscription or an API key on this path. Keep the model pack folder accessible after configuration.
## Offline pack inventory
Use only binaries and weights from reviewed origins. Pin each file to its exact version or upstream commit and license. Include the Windows x64 llama.cpp server executable and its DLLs, GGUF embedding, reranking and instruction models, the x64 Tesseract executable and its DLLs, and `eng.traineddata` with English data and notices. `tools/seal_pack.py` hashes the inventory and verifies the complete pack. A verified checksum establishes byte integrity against the supplied manifest. Verify the publisher and redistribution permissions separately.
```text
roles keys: server, embed, rerank, generate, ocr, english
file entry keys: path, version, license, licenseFile, source
optional top-level key: context (4,096 to 32,768 tokens)
```
```powershell
.venv\Scripts\python.exe tools\seal_pack.py C:\inventory.json C:\mcq-pack
.venv\Scripts\python.exe -m mcqdesk verify-pack C:\mcq-pack\pack.json
```
Evaluate BGE small English v1.5 for dense retrieval and a compatible BGE reranker in GGUF before pinning a production pack. Proposed instruction-model comparisons are Qwen2.5 1.5B Instruct Q4_K_M and Qwen2.5 7B Instruct Q4_K_M or Q5_K_M, subject to the source licenses and validation. These are candidates. [BGE model card](https://huggingface.co/BAAI/bge-small-en-v1.5) · [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) · [Qwen 1.5B GGUF](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF) · [Qwen 7B GGUF](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF)
## Fresh machine smoke
Use a clean Windows VM without a Python developer environment. Disable external network connectivity while keeping loopback available. Record Windows build, CPU/GPU, RAM, installer digest, native asset and model digests. Install, launch, configure the verified local pack, create an empty project, import both split question files and the fixture book, confirm the book map, pause and resume analysis, review a physical span, and export the full report. Open the DOCX in Word or a supported Windows viewer and follow a reference bookmark. Follow the same sequence with reviewed real cases and both workload sizes. Ensure the uninstaller leaves user-created project folders available.
## Optional local endpoints
Developers can configure three existing HTTP providers on IPv4 loopback. This option skips the decision and embedding cache when their versions are unknown.
```powershell
.venv\Scripts\python.exe -m mcqdesk configure C:\projects\example --loopback 8081 8082 8083
```
The endpoints must implement the embeddings, reranking and proof responses used by the app. External cloud providers are outside this pilot.
