# Book-grounded MCQ Desktop source pilot
The [Groq verification update](GROQ_VERIFICATION.md) records the current application setup, the Anatomy 196 regression and the outstanding Windows acceptance check. The original source-pilot measurements follow.
## Milestone results

| Step | Observed acceptance result |
|---|---|
| 1. Project storage | Fresh Python environment with the installed lock versions. Tested migrations, immutable book hashing, repeatable fixture import, checkpoint resume and stale-lease rejection. The handoff validator passed. |
| 2. Book layout | Tested PDF geometry, cropped and rotated highlights, encrypted PDF entry, column flow, raster table OCR, an inherited table header and a cell carried across pages. The supplied Anatomy Index was identified on physical pages 6 and 7. Skeletal System exposition started at page 10, line 2. |
| 3. Bank parsing | Reconstructed the split stem and split option, retained exam and occurrence provenance, and tested exact deduplication and compound meaning. The private Anatomy JSON yielded 451 occurrences, 440 canonical questions and zero fragments. Answer canaries were absent from safe bank and solver inputs. |
| 4. Evidence policy | Tested direct, inferred, negative, True/False, compound, partially excluded None, numeric units and ties, and material OCR disagreement. Tested earliest adequate proof, chosen later proof, and tie breaking by import order. The first Anatomy answer was checked manually against its original page 10 list heading, lead-in and articular line. |
| 5. Retrieval and verification | Synthetic dense retrieval with lexical retrieval disabled recovered a no-overlap paraphrase. A controlled case required widening. The loopback transport exercised the actual embedding, reranking, proposer and verifier request paths with fixture responses. Pack hash validation rejected changed bytes. Real GGUF weights and reviewed model comparisons were unavailable. |
| 6. Desktop and recovery | Fresh Tkinter workflow ran under a Linux X display. It opened the map, highlighted a physical anchor, loaded the bank preview and ran analysis from the UI. A seeded worker exit, pause/resume, deadline, stale writes, shared chapter boundary changes and review history were tested. |
| 7. Reports | PDF, DOCX, TXT and both JSON files reconciled the same 10 synthetic canonical items. Platform JSON carried eight verified items. One unsupported and one review item stayed in the complete report and sidecar. Tested a long question across pages and a concurrent revision. PDF and DOCX references resolved inside the reports. LibreOfficeDev 26.8 opened and rendered the DOCX on Linux. Windows Word remains to be tested. |
| 8. Windows packaging and release | Offline manifest creation, lock verification, a PyInstaller spec and Inno Setup script are supplied. The build command reached its Windows host check. A Windows executable, clean Windows install and real-model performance benchmark could not be produced in the Linux environment. |

The full local acceptance run passed **37 tests**, including the GUI case and both private Anatomy spot checks. It took 10.705 seconds. The application and report sample were checked independently of the specification-input validator.

## Measured synthetic capacity

| Workload | Cold wall clock | Warm wall clock | Cold retrieval P50 / P95 per item | Cold decision P50 / P95 per item |
|---|---:|---:|---:|---:|
| 175 pages, 600 items | 8.954 s | 0.786 s | 6.872 / 10.678 ms | 1.091 / 1.635 ms |
| 400 pages, 3,500 items | 76.527 s | 10.599 s | 15.554 / 19.737 ms | 1.184 / 1.580 ms |

Cold includes import, indexing, retrieval, decision and SQLite progress commits. Warm includes cache lookups and replay. Export rendering was measured separately in the regression suite. The synthetic book has 14 lines per filler page and one OCR page at each workload size. Seventy percent of the synthetic questions lack support. The remainder use a low-overlap paraphrase. The two cold runs committed all 600 and 3,500 results respectively. The fixture decision engine produced 180 and 1,050 expected supports, zero unexpected supports, and zero pending in these specific synthetic workloads.

Environment: Linux x86-64, AMD EPYC 9V74, nine logical CPUs and 9.7 GiB RAM visible to the run, no GPU, CPython 3.12.14, PDFium adapter 5.13.0 and Tesseract 5.5.0. The dense fixture encoder and deterministic synthetic verifier are identified in the [raw timings](benchmark-synthetic.json). The one-hour target for real inference and dense scanned books remains unmeasured.

## Gates still open

- Run at least two pinned local model and quantization configurations against a private, independently adjudicated Anatomy sample of at least 30 determinate or explicitly disputed cases. The executed real-book check covers one manually verified record. No medical-bank accuracy, support recall, or false-supported rate is inferred from it.
- Build and install the Windows 11 x64 executable with a verified offline model pack. Validate Tesseract, the model server, the UI, and the DOCX in supported Windows software. Measure the usual and maximum workloads with real models before claiming the one-hour runtime.
- Validate outline matching, table carry and OCR on varied publishers and denser pages. The structural rules and OCR thresholds were exercised on the fixtures and the specified Anatomy range. Numerically inferred choices are conservative where units, a unique nearest value or an explicitly implemented arithmetic rule are missing.
- Review D04 practice-question eligibility and ratify D16 pilot thresholds.

See the [Anatomy pilot and Windows preflight](ANATOMY_PREFLIGHT.md) for the source-only follow-up and its remaining acceptance gates.
