# Book-grounded MCQ Desktop
An English-language desktop pilot for ordering and answering multiple-choice questions from one supplied textbook PDF. The application imports ordered PDF and TXT banks, previews the book map and question occurrences, runs a resumable local analysis queue, and exports PDF, DOCX, TXT, platform JSON and an evidence sidecar.
## Pilot status
The source, fixtures, regression tests, and Windows build tooling are included. See the [release report](docs/RELEASE_REPORT.md) for the completed acceptance checks, benchmark measurements and remaining Windows and real-model gates.
## Try the sample
Run from the repository root with CPython 3.12 and English Tesseract OCR available on PATH.
```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --no-deps -r requirements.lock
.venv\Scripts\python.exe -m mcqdesk gui
```
Choose **Run sample**, review its book map and bank, then select **Start or resume** and **Export**. The sample provider is limited to the supplied synthetic textbook. To analyse a new book, configure a verified local GGUF model pack. The [Windows guide](docs/WINDOWS.md) covers the builder, offline pack and fresh-machine checks.
```powershell
.venv\Scripts\python.exe tools\verify_handoff.py
.venv\Scripts\python.exe -m unittest discover -s tests -v
```
Set `MCQ_UI_SMOKE=1` on a desktop display to include the Tk workflow smoke. Place the separately supplied Anatomy PDF and question JSON in `tests/local_inputs` to include the private regressions. Public example fixtures are synthetic.

## Optional Groq verification

Choose **Groq verification** in the desktop or pass `--groq` with `configure --pack` in the CLI. Groq proposes and checks textbook evidence using `openai/gpt-oss-120b`. The local pack supplies retrieval and the key comes from `GROQ_API_KEY`. See the [setup and question 196 regression](docs/GROQ_VERIFICATION.md). The [short-answer benchmark](docs/GROQ_BENCHMARK.md) has its own command and results.

## Project references

| File | Purpose |
|---|---|
| [AGENTS.md](AGENTS.md) | Repository evidence and engineering rules |
| [Build plan](docs/BUILD_PLAN.md) | Milestone order and acceptance commands |
| [Implementation](docs/IMPLEMENTATION.md) | Stage-specific developer commands |
| [Product](docs/PRODUCT.md) and [Decisions](docs/DECISIONS.md) | Workflow and precise semantics |
| [Architecture](docs/ARCHITECTURE.md) and [Evidence and order](docs/EVIDENCE_AND_ORDER.md) | Storage, parsing, retrieval, proof and physical ordering |
| [Export](docs/EXPORT.md) and [Acceptance](docs/ACCEPTANCE.md) | Format contracts and regression cases |
| [Sources](docs/SOURCES.md) and [Third-party notices](THIRD_PARTY_NOTICES.md) | Dependency and original fixture notes |
