# Acceptance and test protocol
Use three test layers: (1) deterministic components with a fake proposer/verifier, (2) integration with real parsers, OCR and renderers, and (3) reviewed benchmark with chosen local models. Run app tests on Windows and record exact versions. Test the entire workflow through the UI with a fresh project. Add a gold set of at least 30 manually adjudicated Anatomy records using the original supplied inputs. Keep gold keys and explanations outside runtime, and tune with distinct development examples if possible. No external holdout was specified. Separate determinate, disputed and unreviewable labels. Treat the historical bank values as provenance only.
## Required regressions
| ID | Input/action | Expected |
|---|---|---|
| T01 | Anatomy pages 6 to 10 | Two-page printed Index, retain detailed hierarchy, skip objectives as proof-bearing start, skeletal exposition at physical p10 and first bank item grounded there |
| T02 | Synthetic book and split PDF/TXT | PDF extraction includes all physical pages. A stem and a single choice cross pages independently. Expected IDs and exact normalized continuations in golden.json |
| T03 | Synthetic table | Reconstruct unlabeled header continuation, merged group cell, and split cell. Use both pages; table lookup completes on page 3 |
| T04 | Synthetic flow | Same page p2: left column before right; note links to parent; unique figure label excluded; text in raster table tested with a separate OCR region |
| T05 | Synthetic no lexical overlap pair | Semantic route recovers concept synonyms even after disabling lexical route. Retrieval alone must not pass the question |
| T06 | Q20 and dedicated adversarial variants | Two excluded before None with a third unknown goes to NONE_PARTIAL. All applicable alternatives excluded resolves None. Two supported and one unknown cannot resolve All |
| T07 | Q21 and synthetic negative cases | Closed-list exception works; open list silence does not. Double negative normalizes and is visible. Truth validation preserves quantifiers |
| T08 | Q22 and reordered compounds | A+B requires both. If option moves alter resolved references preserve both variants. Resolve references against old labels before any display remapping. Reject cycles/missing refs |
| T09 | Q23/Q24 | Do not add external domain facts. Numeric nearest valid only after units/assumptions and unique distance; material tie reviews |
| T10 | Ordering examples in golden.json | p2/line 4 follows p2/line 3; same line uses input order; multi-span p2+p3 ranks on p3; deleting redundant p4 citation yields earlier rank; choosing later defensible proof moves the record |
| T11 | Duplicate literal with reordered ordinary options | Merge with earliest representative, keep all source labels and positions. Paraphrases and distinct shared cases never merge |
| T12 | Answer key adversarial test | Unique key canary absent from semantic queries, proposer/verifier payloads, caches and report. Test historical explanation/answer values likewise via JSON adapter |
| T13 | Chapter and evidence revisions | Correct classification after moving local boundary; selected anchor follows source citation; all prior stale jobs rejected; uncited manual override never misreported |
| T14 | Material OCR failure and interruption | Recovery with a second crop pass when clear; ambiguity flagged if material; process restart/timeout preserves completed work and pending IDs |
| T15 | Export formats and schemas | Same complete result set across human exports; exact platform keys and indices; sidecar contains all canonical IDs/occurrences; references link correctly in supported viewers; no clip or overlap |
| T16 | Unreadable/partial inputs | Do not drop fragments; invalid findings stay review or pending; provide direct navigation to the problem slice |
| T17 | Applicable no-ToC scenarios | Headings and semantic cues propose an editable tree; mixed printed labels do not shift physical citations |
| T18 | Concurrent/export race | An export captures one revision; no mixed chapter/answer versions during atomic commits |
| T19 | Cold and warm load | Measured first run and reuse, retention under process crash, no paid tokens or required account on default path |
| T20 | Metadata | FINAL, MID, second rounds, QUIZ, multiple labels and repeated question numbers retain occurrence provenance. A naked year does not become an invented exam source |
## Quality report
Report confusion matrix for supported vs unsupported/review, answer correctness conditional on supported, support recall among determinate gold cases, exact physical citation validity and proof adequacy, outline path accuracy, and pairwise order accuracy (including equal-line input order). Include sample counts and uncertainty estimates where meaningful. Show per-case failures and distinguish retrieval miss, extraction miss, and proof rejection. Give particular focus to false supported answers, then misses, then placement, then incorrect citation. Proposed gates: zero invented source anchors and zero loss of parsed occurrences on all suites; zero wrong automatic supported decisions on the small gold set before pilot; aim for at least 90% recall on its determinate supported questions. These are pilot gates, not general accuracy guarantees. Report gold-set coverage for direct/inferred/compound/negative cases before presenting any rate.
