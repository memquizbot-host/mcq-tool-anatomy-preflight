# Evidence for the specification
- [Codex AGENTS.md configuration](https://learn.chatgpt.com/docs/agent-configuration/agents-md).
- [PDFium Python documentation and licensing](https://pypdfium2.readthedocs.io/en/stable/readme.html).
- [Tesseract OCR documentation](https://tesseract-ocr.github.io/tessdoc/).
- [Sentence Transformers retrieve and rerank](https://www.sbert.net/examples/sentence_transformer/applications/retrieve_rerank/README.html).
## Inspected inputs
- Anatomy_clean (1).pdf has 175 physical pages and no embedded bookmarks. A printed table of contents labeled Index begins on PDF page 6 and continues on 7. The Skeletal System objectives are on PDF page 9 (printed 2); actual main exposition begins on PDF page 10 (printed 3). Actual ranges are to be verified line by line when building. Do not hardcode this book's page offset.
- ANATOMY_MCQ.json contains 451 exported records and reports 634 original. The missing 183 are not available from this attachment; do not infer their position or support. Options per present record range from 2 to 5. Use question-only content for regression; historical answers do not establish textbook support.
- RESPIRATORY_VIP_Exact_Schema.json contains 387 records and reports 393 original. Use as a schema reference, not a respiratory evidence or answer dataset. Both JSON examples have the same seven top-level keys, eight keys on every question, and zero-based correctAnswerIndex. All observed answer texts match their historical option index mechanically; that is not independent verification of correctness.
- Real spot fixture: the first Anatomy record asks which cartilage persists throughout life. The book's introduction to the list and its articular-cartilage entry on physical PDF p10 support Articular (legacy option C, re-derive from the source). This single observed case is not a full accuracy validation.
