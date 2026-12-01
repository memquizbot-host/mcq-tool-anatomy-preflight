# Optional Groq Anatomy benchmark

The benchmark uses `openai/gpt-oss-120b`. It replays the previous 30-case Qwen retrieval and then tests the same 25 supported items using the verified lines marked Necessary evidence in the approved workbook. Both runs use the original short-answer system instructions and the same option order. The API receives question text, choices, and book excerpts with short citation labels. The frozen textbook geometry, reference workbook, answer fields, physical page mapping and grade comparison stay local.

The CLI uses `curl` from the system PATH. Set `GROQ_API_KEY` in the process environment using your credential manager or shell. The optional adapter reads it when the run command starts. See the [desktop proof workflow](GROQ_VERIFICATION.md) for application setup and its separate regression results. Reuse the original prepared excerpts to reproduce the original short-answer comparison.

## Prepare on the local machine

Use `tools/pilot_inputs.py` to freeze the approved workbook and question-only bank, as described in the [Anatomy preflight guide](ANATOMY_PREFLIGHT.md). Import the approved book and the 30-question blind bank into a local project using the same verified OCR configuration as the Qwen comparison. Use the Qwen 1.5B pack from that comparison for the shared embedding encoder and reranker. The following commands use PowerShell paths.

```powershell
python -m mcqdesk init C:\private\layout
python -m mcqdesk configure C:\private\layout --pack C:\packs\small\pack.json
python -m mcqdesk import C:\private\layout "C:\private\Anatomy_clean (1).pdf" C:\private\approved\blind\ANATOMY_MCQ.json
python tools/benchmark_groq.py prepare `
  --book "C:\private\Anatomy_clean (1).pdf" `
  --bank C:\private\approved\blind\ANATOMY_MCQ.json `
  --approved C:\private\approved\blind\approved.json `
  --workbook C:\private\Anatomy_30_Reviewed.xlsx `
  --layout-project C:\private\layout `
  --retrieval-pack C:\packs\small\pack.json `
  --qwen-report C:\private\Anatomy_Model_Evaluation_Report.md `
  --output C:\private\groq-questions-and-passages.json
```

The prepare command verifies the approved workbook and book digests and checks that the replayed passages cover the Qwen 7B citation pages. The output holds the two cohorts and local citation mappings. Keep it in the private benchmark directory.

## Run and score

```powershell
python tools/benchmark_groq.py run `
  --prepared C:\private\groq-questions-and-passages.json `
  --output C:\private\groq-results
python tools/score_groq.py `
  --prepared C:\private\groq-questions-and-passages.json `
  --results C:\private\groq-results `
  --gold C:\private\approved\gold.csv `
  --review-receipt C:\private\approved\review_receipt.json `
  --qwen-report C:\private\Anatomy_Model_Evaluation_Report.md `
  --report C:\private\Groq_Anatomy_Comparison.md
```

The run command completes the retrieved cohort before starting the approved cohort. It records one result at a time and uses `Retry-After` for brief rate-limit responses. Running the same command again continues from the recorded cases when the prepared input and settings match. Run the offline scorer after both cohorts finish. The model comparison uses the same 30 cases and the evidence comparison uses the same 25 supported cases in both Groq runs.

[Groq quickstart](https://console.groq.com/docs/quickstart) · [Structured outputs](https://console.groq.com/docs/structured-outputs) · [Rate limits](https://console.groq.com/docs/rate-limits)
