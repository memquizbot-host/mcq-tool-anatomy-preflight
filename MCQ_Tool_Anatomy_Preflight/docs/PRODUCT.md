# Product requirements
## User workflow
1. Install an English-language Windows desktop app without requiring a developer environment. Start or reopen a local project. Import one English book PDF and one or more separate English PDF/TXT question files in an explicit order. Support a fixture/import adapter for the two supplied platform JSON examples; keep PDF/TXT the public minimum. Validate passwords, integrity, encoding and physical page count with actionable errors. Accept user password in memory only when a PDF is encrypted and user has it.
2. Inspect a split view of the detected content tree and physical PDF. Display outline provenance, actual heading and first explanation anchor. Allow create, rename, reorder or reparent logical nodes, correct range anchors, or confirm inferred sections. Physical document order remains fixed. Record unresolved ranges and conflicting labels, allow safe work on resolved regions.
3. Preview bank extraction with original numbering, original file/page/line provenance, exam labels, normalized layout repairs, duplicates and parser warnings. Allow reviewing uncertain blocks, assigning labels, fixing text and choosing the correct type before rerun. Do not expose input answers in this workflow.
4. Start analysis; show count by stage, elapsed time, benchmark-informed ETA if available, progress and cancel/pause/resume. Keep completed work across restart. Analyze individual questions independently even when model calls are batched. Preserve partial evidence and review status; never show timed-out items as unsupported.
5. Review in a paginated or virtualized list with filters for chapter, support, issue, confidence and exam source. Open the question beside the PDF at the relevant highlighted span. Show each option's assessment and citations, check/revise chapter and correct or override the outcome. Recompute downstream material when a user edits a question, evidence or the outline. An override is immediately usable; distinguish textbook-backed and manual status in output.
6. Export one complete English report per selected format. Include all supported records by textbook position, then grouped exclusions and pending review. Show counts and input reconciliation. Produce exact compatibility JSON and full evidence JSON. Export a consistent revision while background tasks continue; identify partial snapshots.
## Capacity and constraints
| Item | Scope |
|---|---|
| Language | English book, questions, review and output |
| Book | One PDF, typically 100 to 250 pages, up to 400; digital, clear scanned, and hybrid |
| Bank | Typically 500 to 700 items, up to 3,500; ordered PDF/TXT files |
| Question kinds | Single best answer and True/False; compound options within single-choice |
| Visuals | Text in prose, tables, and eligible OCR; ignore extra claims unique to illustrative figures. Question images are not answered or reproduced; flag image-dependent items |
| Runtime | Free local default. Target up to 60 minutes, with accuracy taking priority and actual runtime verified on declared hardware |
| Unsupported volume | Expect unsupported to be the majority in many runs. Use this in performance tests, never as a classification prior |
| Source labels | Preserve multiple labels and raw spelling, e.g. FINAL 69, MID 67, MID 2022, QUIZ, MID 68 (2ND), UNIVERSITY BANK |
## User-facing states
Book error blocks analysis for fatal unreadability. Partial unreadable regions are explicit and affect relevant question reviews. Split/incorrectly numbered pages warn without changing physical order. A corrupt question-file segment is retained as an unparsed fragment with provenance. Runtime or model errors render a recoverable queue item. Unknown values remain unknown; never present guessed page numbers or choices as verified.
