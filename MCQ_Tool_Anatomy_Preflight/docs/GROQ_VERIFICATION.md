# Groq verification in MCQDesk

Choose **Groq verification** in the desktop, select the verified local `pack.json` and confirm use of the Groq API. Set `GROQ_API_KEY` in the environment before launching the desktop or running analysis. `curl` must be available on PATH (`curl.exe` on Windows). The selected pack runs embeddings and reranking locally. **Local model pack** selects offline analysis.

```powershell
python -m mcqdesk configure C:\MCQ\project --pack C:\MCQ\models\pack.json --groq
python -m mcqdesk analyze C:\MCQ\project
```

Selecting a pack also refreshes ruled table metadata for earlier imported PDFs while retaining the saved page and line anchors. For an earlier password-protected import, unlock the book or add `--prompt-book-password` to the configure command.

The application uses `openai/gpt-oss-120b` for two separate requests. The proposal receives the question, choices and eligible textbook excerpts, including the complete row and header for a retrieved table cell. The verifier also receives the proposed choice index and its citation labels. It checks whether those cited lines themselves establish the proposed choice and the qualifiers in the question. Page numbers and line anchors are resolved locally from the labels. The bank key, review workbook, grader and approved answers stay outside both requests. [Groq structured outputs](https://console.groq.com/docs/structured-outputs)

| Verification result | Application behavior |
|---|---|
| Complete, grounded proof | Save one verified choice with the necessary physical anchors. |
| Required evidence missing | Widen retrieval once and repeat the proposal and verification. If support still falls short, save **Insufficient support** with an empty choice. |
| Recoverable technical failure | Save **Pending** with an empty choice and allow resume. |
| Material conflict or ambiguous source | Keep the result available for review. |

## Anatomy question 196 regression

Measured on 1 December 2026 using the supplied `Anatomy_clean (1).pdf`, a question-only copy of item 196, and the sealed local retrieval pack. The live application worker proposed and verified **A. 1st** as direct support. Local retrieval included physical PDF page **55**, printed page **48**, lines **6 through 32**. That range contains both table titles, all column headers and the complete `Tibialis anterior` row. The selected proof cites the `Insertion` header, both lines of the muscle name and all four lines of the insertion cell. Its necessary lines are **10, 14, 16, 19, 21, 25 and 29**. The proof ends at **55, line 29** in the front and lateral leg muscles section.

| Executed check | Observed result |
|---|---|
| Live Q196 through the application worker | Direct support, A. 1st. Two Groq calls took **11.38 seconds** together. Worker run took **15.59 seconds** including startup with the local index and retrieval selection already cached. The decision itself was fresh. |
| Fresh local index and uncached Q196 retrieval | **82.12 seconds** to start the local services and build the index. **1.35 seconds** for the initial retrieval, including reranking. |
| Live verification with the `Origin` cell cited in place of `Insertion` | `needs_evidence` with an empty choice in **5.33 seconds**, even with the complete row present in the request. |
| Scripted deficient proof and HTTP failure | Exactly one wider retrieval in each case. Persistent insufficiency saved no choice. An HTTP 503 during widened verification saved **Pending**. A CLI run with the key unset also kept Q196 pending. |

The handoff check and all **51 tests** passed, including the Linux Tk desktop flow, the Anatomy source anchors, and the privacy and transport checks. Environment was Linux x86-64, AMD EPYC 9V74, nine visible logical CPUs, 9.7 GiB RAM, and CPython 3.12.14. The live regression measures one question. The 30-question short-answer comparison is recorded separately. A fresh offline installer run remains open pending a Windows 11 x64 host or VM.
