# Development and acceptance commands
Run the commands from the repository root with CPython 3.12. The commands are compatible with PowerShell and CMD.
```text
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --no-deps -r requirements.lock
.venv\Scripts\python.exe tools\verify_handoff.py
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_01*.py" -v
.venv\Scripts\python.exe -m mcqdesk fixture acceptance-local\fixture
.venv\Scripts\python.exe -m mcqdesk status acceptance-local\fixture
```
## Milestone 2
Install the pinned English OCR pack or place its Tesseract executable on PATH for development.
```text
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_02*.py" -v
```
The optional Anatomy files are private local inputs under `tests/local_inputs`. They never go in the release archive.
## Milestone 3
```text
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_03*.py" -v
```
## Milestone 4
```text
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_04*.py" -v
```
The synthetic demonstration provider is restricted to the original fixture PDF digest. The tests call the actual proposer and verifier interfaces with isolated inputs.
## Milestone 5
```text
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_05*.py" -v
```
The HTTP integration test uses an IPv4 loopback process with fixture embeddings and proof responses. Production requires verified GGUF weights and a local inference executable. Model and quantization choices remain candidates pending measurement.
## Milestone 6
```powershell
$env:MCQ_UI_SMOKE = "1"
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_06*.py" -v
.venv\Scripts\python.exe -m mcqdesk gui
```
The desktop smoke test exercises import, physical highlighting, bank preview and the background analysis button. The workflow tests cover crash, pause, resume, revisions, and reviewer decisions.
## Milestone 7
```text
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_07*.py" -v
.venv\Scripts\python.exe -m mcqdesk analyze acceptance-local\fixture
.venv\Scripts\python.exe -m mcqdesk export acceptance-local\fixture acceptance-local\report
```
Open the resulting DOCX in Word or a supported Windows viewer. Follow a proof link to its internal report bookmark in both PDF and DOCX.
## Milestone 8
```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_08*.py" -v
.venv\Scripts\python.exe tools\benchmark.py --output acceptance-local\synthetic-timing.json
.venv\Scripts\python.exe tools\evaluate_pilot.py --project C:\projects\reviewed --gold tests\local_inputs\anatomy_gold.csv --output acceptance-local\pilot-metrics.json
```
Use the private gold template. Add `form` and `last_necessary_line` columns for form coverage and pairwise exact-line ordering. Keep disputed and unreviewable adjudications explicit. Run the evaluator after analysis, never as input to it. See [Windows validation](WINDOWS.md) for the clean installer gate and [release measurements](RELEASE_REPORT.md) for the work performed.
