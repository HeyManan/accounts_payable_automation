# AI Usage Log

How AI was used to build this project: the tools, the working method, and one entry per
task (what was asked, what the AI did, what was corrected). The prompts themselves are in
[docs/ai_prompts/](docs/ai_prompts/README.md).

## How AI was used

| Tool | Used for |
|---|---|
| **Claude Code** (model Claude Opus 5.5), in VS Code | Building: reading the source documents, writing the code, config, tests and docs, running the tests and the tool, committing on the task branch |
| **A separate Claude chat** | Brainstorming the design and the task breakdown, and writing each task prompt before it was sent to Claude Code |
| **Claude Opus 5.5 through the API** | Inside the tool only: reading invoice PDFs into JSON (Task 5). It makes no decisions |

**Working method.**

- **Standing instructions.** [CLAUDE.md](CLAUDE.md) is loaded in every Claude Code session.
  It holds the code rules (no hardcoded values, AI only for reading, never guess, money as
  `Decimal`, `core/` free of printing, tests for every rule), the files to read at the
  start of a session, and the commit rules. Each session started by reading CLAUDE.md,
  README, ASSUMPTIONS and this log, then the code, so the work carried across independent
  sessions.
- **One branch per task.** `task-NN-name`, created from `main`, small commits with
  Conventional Commit messages, merged only after review. Twelve tasks: config → models →
  reference data → PO index → extraction → matching → rules → duplicates and ledger →
  coding and approvals → outputs → pipeline → submission, then a short Task 13 of final
  ASSUMPTIONS edits.
- **Review and follow-up rounds.** After each task the result was reviewed: diffs, test
  output, the generated files, and the decisions recorded in ASSUMPTIONS. Follow-up prompts
  asked for changes before merging, for example re-keying exception codes by purpose
  (Task 1), keeping a vendor's bad cell from stopping the whole load (Task 3), indexing
  invalid POs as inactive instead of dropping them (Task 4), and needing the API key only
  at a cache miss (Task 11). They are listed under "Follow-up" in each entry below.
- **The AI asks before deciding policy.** Where the policy was silent, the AI either held
  the document (OTHER) and recorded the assumption, or asked. The human decided, e.g. the
  future-dated bill rule (Task 3) and the approval basis fields (Task 10). The AI also
  pushed back where the prompt was wrong or unworkable, for example `temperature: 0`
  rejected by the API (Task 1) and the strict schema rejected as too large (Task 5).
- **Checking the AI's work.** The AI was asked to read the real documents before designing
  each step, to run each step on the real data and read the output as an AP reviewer
  would, and to show that the new tests can fail (by breaking the code temporarily).
  Several entries below record where its first draft was wrong and how that was caught.

---

## Task 1: Project setup and configuration (2026-11-27)

**Prompt (summary).** "Read CLAUDE.md. Task 1: project setup and configuration. Keep it small and
stable; no pipeline logic. First look at `ground_truth/` and `input_batches/` and read the AP
policy so the config matches the real files and policy. Build `pyproject.toml` with an `ap-run`
placeholder, `.gitignore`, `.env.example`, `config/settings.yaml`, `config/rules.yaml` (policy values
not in the master data, each commented with its policy section), `config.py` (pydantic, loud
errors, inbox override), a JSON Lines logger, tests (including a scan of `src/` for hardcoded
names), and README / ASSUMPTIONS / this log."

**What the AI did.**
- Read the folder tree, the policy doc, the brief, and the sheet names and contents of all three
  workbooks before writing config. Sheet names in `settings.yaml` are the real ones (e.g. the
  template's Intacct sheet is `Import_Template`, the history sheet is `Bill_History`).
- Found that the forbidden GLs (20000, 25000-25120) are in the GL_Intacct usage notes and Field_Guide,
  not in the policy text, and recorded where they come from.
- Built strict pydantic models (`extra="forbid"`, frozen): unknown keys and typos are rejected, and
  error messages name the dotted key. Money is `Decimal`. Unquoted floats in money fields and
  unquoted GL numbers are rejected.
- Added tests: real config loads, every input path exists, missing keys are named (settings and
  rules), typos rejected, rule change picked up, inbox override, API key handling, logger output,
  and an AST scan of `src/` string literals for folder, file and sheet names from `settings.yaml`.
  The scan has its own test with a planted literal, so it can't pass by finding nothing.

**What was corrected or decided differently from the prompt.**
- The task asked for `temperature: 0`. The Claude API reference shows that current models reject
  sampling parameters (HTTP 400), so the key is kept but set to `null`, with the reason in
  ASSUMPTIONS #9.
- No Python 3.11+ was installed (system Python was 3.9). Installed `python@3.12` with Homebrew.
- `config.py` error messages first mentioned the CLI flag `--inbox`. Reworded to "inbox override"
  so the config module stays free of CLI concerns.
- `pytest` is a main dependency as the task asked, not a dev extra, so `pip install -e .` is enough
  to run the tests.

**Follow-up (reviewer feedback).**
- I flagged that exceptions keyed by code would force pipeline code to name codes like `DUP`
  directly. The reviewer asked to re-key them by purpose: `exception_codes.duplicate: {code: DUP,
  meaning, route}`. `config.py` now has an explicit `ExceptionCodes` model, so a missing or unknown
  purpose is named in the error and duplicate codes are rejected. Tests were updated and added.
- ASSUMPTIONS #8: bill-to corrections get no code but appear in `exception_log.csv` with status
  `INFO` (entered); held documents are `HOLD`.
- ASSUMPTIONS #2: for non-pay-app construction invoices, "gross" is the bill total including tax.

---

## Task 2: Shared data models (2026-11-27)

**Prompt (summary).** "Task 2: shared data models, on branch `task-02-models`. Every later task
imports them unchanged, so design carefully; no business logic. First read the policy, the
import template (Field_Guide, Import_Template, Entrata_Handoff), the master data and history
columns, and a normal invoice, a pay app, a credit memo, a PO and a subcontract excerpt. Build
pydantic v2 models for reference data, PurchaseDoc, ExtractedInvoice (the LLM output schema),
MatchResult, CheckResult, BillLine, EntrataRow, Decision and LedgerRecord. Money is Decimal
(floats rejected, 2-decimal strings in JSON). Policy values are plain strings, not enums. Tests
on real examples, float rejection, JSON round trip, a clean JSON Schema, None defaults."

**What the AI did.**
- Read the policy, brief, all three workbooks (every tab's columns), all 20 invoices, and all
  12 POs, subcontracts and service agreements before designing. It used a throwaway venv in
  the scratchpad for the PDF/DOCX readers, so project dependencies were not changed.
- Checked the Claude structured-output JSON Schema limits in the Claude API reference.
  Supported: object/array/string/boolean/null, enum, anyOf, $ref/$defs, `format: date`, and
  `additionalProperties: false` on every object. Not supported: length and number constraints.
  The AI then probed pydantic: its default `Decimal` schema allows a JSON `number`, and a
  float arriving from JSON reaches the validator as a float. So money is `type: string` in
  the schema, and the float check works for JSON input too.
- Built `src/ap_automation/models/` (types, reference, purchase, extraction, results) with
  docstrings naming the filling and reading tasks.
- 136 new tests (187 total). They use examples typed from the real documents (Gulfline pay
  app with lien waiver, Ridgeway INV-20417, Pinecrest credit memo, Sterling bank change,
  PO2410315-014, SC2410315-06 with its CO log, SA-PGSIM-2026, Example_Completed rows) and real
  file hashes. They cover: float rejection at 14 nested money paths, JSON round trip for every
  example, a schema walker that allows only supported keywords, formats and types (checked to
  flag a default pydantic schema), a no-recursion check, a simulated LLM answer, consistency
  invariants, and BillLine / EntrataRow field names checked against the real template headers.

**What was decided beyond or differently from the prompt.**
- Added fields the real documents need (ASSUMPTIONS #21), e.g. `bill_to_care_of` and the
  printed bank last 4 for the Sterling bank change.
- `source_file` / `source_sha256` are left out of the LLM schema and added by code (#18).
- Every LLM field is required-but-nullable in the schema, so the model must answer each one
  (#17).
- Quantities and unit rates are `Number`, not `Money` (#15). Fractions of a cent are rejected,
  not rounded (#14).
- Added `Department`, `IntacctGLAccount`, `EntrataGLAccount`, `ReferenceData`, `LineMatch` and
  `Ledger`, which the prompt didn't list but later tasks will need.
- `ChangeOrder` date is `co_date` (not `date`, which would shadow the type).
- Added `openpyxl` to dependencies for the template-header test (#26).

**Follow-up (reviewer feedback).**
- ASSUMPTIONS #27: the vendor master has no email column, so BANKCHG compares only remit
  address, phone and bank last 4 (plus explicit payment-instruction requests). A printed email
  alone is not a change (Gulfline 0003 must not be held).
- Confirmed that an ENTERED `Decision` may carry INFO checks (the validator rejects only failed
  HOLD checks) and added a test for it: Copperline 0014, entered to HPC with a bill-to INFO
  note (ASSUMPTIONS #28).

---

## Task 3: Reference data loader (2026-11-27)

**Prompt (summary).** "Task 3: reference data loader, on branch `task-03-reference`. Load the
master data and history workbooks into the Task 2 models unchanged. Read paths, sheet names
and a field → header column mapping from settings.yaml; find columns by header; openpyxl
read-only. Handle the Excel traps (leading zeros, float money, text dates and N/A, footnote
and Total rows, the GL range, 'Multiple' entity). Validate at load time (allocation sum,
forbidden GLs vs usage notes, project entities, COGS accounts; warn on AP System disagreement
and inactive vendors). Pure lookup helpers. One log event per workbook. Tests on the real
and on synthetic workbooks."

**What the AI did.**
- Dumped every sheet of both workbooks with cell types before writing code. Findings: IDs and
  dates are already text in these files, money is int/float (`9697.59`, `12326.4`), the
  history has a blank row and three footnotes, Allocation_Table has Total, blank and note
  rows, and Periods has labels only (no dates).
- Added `columns:` (field → header) beside the existing `sheets:` keys, and a
  `workbook_format:` block, so existing keys did not change. Added `vendors.active_status`,
  `periods.open_status`, `gl.forbidden_note_marker` and `rounding.mode` to `rules.yaml`
  instead of writing those values in code. `config.py` validates all of them.
- Built `core/reference.py`. A generic table reader finds columns by header and stops
  at the end of the table, allowing only single-cell notes below it. Typed cell converters
  handle text IDs, money, fractions, dates, Y/N and lists. Master-data and history
  validation, a `ReferenceLoad` result carrying warnings, one log event per workbook, and
  pure lookup functions.
- 45 tests: real-workbook facts from the task, plus synthetic workbooks built from the
  configured headers (so they follow config edits). Checked that the tests can fail by
  temporarily breaking zero-padding and the allocation-sum check: 3 tests failed as expected.

**What was corrected or decided differently from the prompt.**
- "Lookup helpers on ReferenceData" are module functions taking `ReferenceData`, not
  methods, so the Task 2 model stays unchanged and `models/` stays data only (ASSUMPTIONS #39).
- The AP-System warning has to be "recorded so matching can hold", but `ReferenceData` has
  no place for warnings. The loader returns a `ReferenceLoad` (data + warnings), and
  `project_system_conflict()` gives matching the same answer directly (ASSUMPTIONS #36).
- A numeric cost code cannot be zero-padded safely from its value alone. The loader uses the
  cell's zero-padded number format if there is one, and otherwise relies on the history
  cross-check to fail loudly (ASSUMPTIONS #31).
- The Task 1 literal scanner now also covers column headers. It flagged `"Entity"`,
  `"Period"` and `"Department"` in `models/__init__.py`'s `__all__`, which are class names. The
  scanner now skips `__all__` lists, and a new test checks that it still catches a planted header.
- The first version of the project-entity check wrote the headers "Owner Entity" and
  "AP Posting Entity" as literals in code. It now takes them from the column mapping.
- Posting-date selection was left to Task 9. Policy §7 read literally would also move a
  Future-period date to the open period, and that is flagged for Task 9 (ASSUMPTIONS #43).

**Follow-up (reviewer feedback, before merge).**
- *Rehearsing a live rule change.* New tests edit copies of the real workbooks in
  `tmp_path`: add an active vendor, change a COI date (text and date cell), set the
  allocation to 50/30/20, and put "pending" in a COI cell. A final test checks that the
  originals still load with their original values.
- *"pending" COI.* The first version stopped the whole load for one vendor's bad COI cell.
  The reviewer asked that a vendor-level data problem be a warning instead. Now any
  unreadable optional Vendors cell is left unknown with a `vendor_data_unreadable` warning
  naming the vendor and field. `coi_status()` tells `unreadable` apart from `not_applicable`
  and `missing`, so Task 7 can hold only that vendor's documents ("COI date unreadable").
  Structural problems still stop the load: missing sheet or column, allocation not summing
  to 1, duplicate IDs (ASSUMPTIONS #38). The AI applied the same rule to all optional
  vendor fields, not only COI. A 3-digit bank last 4 is now unknown plus a warning rather
  than a stopped load.
- *Future-dated bills.* The reviewer decided the policy question raised in #43:
  `rules.yaml periods.future_dated_action: hold` (or `post_to_open`), validated in
  `config.py`. The AI also added `periods.future_status: Future`, so Task 9 can recognise
  a Future period by its status without a literal in code. The logic is built in Task 9.
- Bug found while writing the rehearsal tests: a test helper indexed openpyxl's
  `iter_cols` generator. It was fixed in the test. The loader was not affected.

## Task 4: PO and contract index

**Task.** Parse every purchase order, subcontract excerpt and service agreement PDF into
`PurchaseDoc` with pdfplumber (no LLM). Assign table columns by header x position, join
wrapped text, parse unit rates, validate against the Task 3 reference data, and keep one
atomically written JSON index synced by SHA-256 (new / changed / unchanged / removed /
failed). Add a lookup helper, one log event per sync, and tests on the real files and on
copies in tmp_path.

**What the AI did.**
- Dumped the text and the word positions, fonts and sizes of all 12 PDFs before writing
  code. Findings: labels are Helvetica-Bold at x=40 with values at x=150 (x=135 on service
  agreements). Table amounts are right-aligned and can start left of their header.
  Change-order notes ("Submitted 09/28/2026 ...", "No cost change") are in
  **Helvetica-Oblique**, while wrapped cell text is regular. That gave a layout rule for
  note vs. wrap instead of a text heuristic.
- Put the template layout in `settings.yaml inputs.contract_layout`, validated in
  `config.py`. Also added `ignore_file_prefixes`, `name_equivalents` and
  `outputs.po_index_file`.
- Built `core/po_index.py`: positioned word lines, label-font field reading, header-based
  column assignment by word centre, a row reader that joins continuation lines and refuses
  ambiguous ones, the three template parsers, validation, index I/O (atomic, fingerprinted),
  `sync_po_index`, `get_purchase_doc`.
- Added optional model fields (`unit_rate`, `unit`, `lien_waiver_required`,
  `lien_waiver_clause`) and the index models.
- Wrote `tests/pdf_render.py`, which re-renders a real PDF's words at their original
  positions and fonts with one edit. It was checked first: all 12 re-rendered copies parse
  identically to the originals. Tests for invalid totals, vendors, projects, cost codes,
  change orders and fee components then go through the real parser. 77 new tests.
- Checked the tests can fail: disabling note detection failed 3 tests, disabling reuse of
  unchanged entries failed 4.

**What was corrected or decided differently from the prompt.**
- The Task 1 literal scanner flagged three things. A `","` separator in config collided with
  the thousands separator in money parsing, so punctuation is now always stripped and
  only joining words are configured. A message named the `Cost_Codes` sheet as a literal;
  sheet names now come from config. `retainage_keyword: retainage` collided with the existing
  `HistoryBill.retainage` field name in `reference.py`; the keyword is now "withhold
  retainage" and `reference.py` was not touched (ASSUMPTIONS #50, #57).
- "Unchanged → reuse the saved entry": the entry is not parsed again but *is* validated
  again against the current master data, so the index does not depend on when a file was
  first seen (ASSUMPTIONS #51).
- Added a parser fingerprint so a parser or layout change re-parses saved entries. The
  prompt's SHA-256 check alone would keep stale parse results after a parser fix.
- A changed file that now fails deactivates its old entry rather than leaving stale data
  active. Duplicate document numbers index neither file (ASSUMPTIONS #52).
- The first rehearsal test for a renamed label ("PO No.") edited only one PO and expected
  no failures. The other six POs correctly failed under the new label. The test now
  re-renders all seven POs, as a real template change would.
- `mkstemp` created the index as 0600; the file now gets the normal umask mode.
- `.gitignore` lacked `reference/` although the README said it was ignored. Added.
- Not done: the CLI does not call `sync_po_index` yet. It is a library step like the
  reference loader, to be wired into the pipeline in Task 11.

**Follow-up (reviewer feedback, before merge).**
- *Unchanged documents that fail the re-check.* The reviewer asked that such an entry be
  kept and flagged instead of dropped, so matching can hold an invoice with the real reason
  rather than "PO not found". The sync already marked a failing active entry inactive, but
  `inactive_reason` read "not indexed: vendor V1002 has status 'Inactive', not active", and
  `get_purchase_doc` hid inactive entries unless the caller passed `include_inactive=True`.
  Changes:
  - `inactive_reason` is now the failure itself ("vendor V1002 is Inactive in the vendor
    master"). The warning says `made inactive:` for an entry that was active and
    `not indexed:` for a file that never was.
  - An entry that stays inactive gets its reason updated when the cause changes, and keeps
    its `deactivated_at`.
  - `get_purchase_doc` now returns the `PurchaseDocIndexEntry` rather than the
    `PurchaseDoc`, active or not (an active entry wins), so `entry.active` and
    `entry.inactive_reason` travel with the document. `include_inactive` was removed. This
    is an interface change; nothing outside the tests called it yet.
  - New test: PO2410315-014 with V1002 made Inactive. It stays inactive across runs, the
    reason changes when the vendor is removed from the master, and it becomes active again
    without parsing once the vendor is reactivated. Disabling the reason update failed it.
  ASSUMPTIONS #51 and #52 were updated.
- *Asymmetry flagged, not changed.* A *new* file that fails validation still has no entry,
  so `get_purchase_doc` returns None for it. A rebuild from scratch would lose the inactive
  entries described above. Recorded in ASSUMPTIONS #51 for a decision.
- *Lint tool.* pyflakes had been installed into `.venv` ad hoc. It is now an optional `dev`
  extra in `pyproject.toml` (`pip install -e ".[dev]"`), and the README setup shows it.

**Follow-up 2 (reviewer decision on ASSUMPTIONS #51).**
- *Decision:* index first-time validation failures as inactive, so a rebuild gives the
  same entries as an incremental sync.
- *What changed:*
  - The sync now records an outcome per file (active / inactive with a document /
    nothing to store). A parsed document that fails validation (new, changed, unchanged or
    rebuilt) is stored as an inactive entry with the failure as `inactive_reason`. A
    changed file's inactive entry now holds the current file's document, not the previous
    version, because a rebuild would read the current file.
  - `PurchaseDocParseError` carries `doc_no` and `doc_type` when they were read before the
    failure. Such a file gets an inactive entry holding only those, with the new
    `PurchaseDocIndexEntry.parse_error`. A failure before the number is known still
    creates no entry.
  - Duplicate numbers: still neither indexed, now one warning naming both files
    (`POIndexWarning.files`, which every warning now has).
  - New `usable_purchase_doc(entry)` raises `InactivePurchaseDocError` for inactive
    entries. It is the only accessor to an entry's document.
- *Interpretation flagged:* the decision covered "number known, validation fails" and
  "parse fails before the number is known". The AI treated "parse fails *after* the number
  is read" as number-known (inactive skeleton entry) and recorded that in #51.
- *Proving inactive entries are unusable:* a test checks that `usable_purchase_doc` refuses
  an inactive entry that still holds real lines and amounts, and that
  `active_purchase_docs` leaves it out. A static AST test fails if any module outside
  `core/po_index.py` and `models/purchase.py` reads `entry.doc`, and a planted-access test
  shows the scanner works. Later tasks (matching, rules, coding) must go through the
  accessor.
- *New tests:* first-time validation failure (inactive vendor on an empty index, then
  reactivated without parsing), parse failure with a known number, duplicate of an active
  entry, and rebuild from scratch equal to an incremental sync. The rebuild scenario
  covers: changed valid, changed invalid, unparseable with number, new invalid, new valid,
  garbage file, removed file, unchanged file invalid by master data. The only difference
  is the removed file's history entry, as documented.
- *Corrected while testing:* the "parse fails after the number" test expected an
  "end of table" error. The parser actually rejects the relabelled total row earlier, as
  an ambiguous continuation line, which is the stricter and correct behaviour. The
  assertion was fixed, not the parser.
- *Checked the tests can fail:* not storing invalid documents failed 16 tests. Letting
  `usable_purchase_doc` return inactive documents failed 1.

---

## Task 5: LLM extraction (2026-11-27)

**Task.** Build `core/extract.py` and `prompts/extract_invoice.md`: one invoice PDF to a
validated `ExtractedInvoice`, the only module that calls the LLM, extracting what is printed
and deciding nothing. Text (pdfplumber, layout kept) or PDF input mode, structured output
with the Task 2 schema, validation with one retry, checks in code (arithmetic, pay app, lien
waiver, grounding) that produce issues, a SHA-256 + model + prompt-hash cache, one log event
per document, and an `ap-extract --inbox` command. Tests with a fake client only. One live
run on Batch 01 and 02, saved as committed fixtures and checked by eye against a list of 14
expected values.

**What the AI did.**
- Read the layout text of all 20 invoices before writing the prompt. Patterns found: header
  columns interleaved with the BILL TO address, descriptions wrapped mid-word ("chemic" /
  "als", "10/05/202" / "6)"), a wrapped unit number printed after the row's amounts
  ("Unit 1 4WK ... $4,850.00" then "TH-1142"), blank `Customer Ref` and a
  `Customer PO: ______` fill-in line, an attached waiver page vs. "to follow under separate
  cover", a bank-change paragraph, a parenthesised credit, a REVISED title.
- Found that the REPRINT / PAST DUE stamps are characters drawn at 30° whose letters land
  inside other words in layout text ("SubtotTal", "NSC sales tax", "IRnc"). They are now
  split out by text matrix and listed after the page as rotated text (ASSUMPTIONS #59).
- Wrote the prompt as rules for each pattern above, with examples taken from the documents,
  plus a retry prompt with placeholders. Both files are hashed into `prompt_hash`.
- Built `core/extract.py` (text reading, wire schema, request, validation and retry, checks,
  cache, log event, folder run) and `ap-extract` in `cli.py`. Added `llm.input_mode`,
  timeout, retry limits, refusal fallback and prompt file settings, plus
  `outputs.extract_dir`, all validated in `config.py`.
- 65 new tests, all with a fake client (valid; invalid → retry with the error → valid; invalid
  twice; API error; refusal; cut-off answer; pdf mode; cache hit, prompt / model / mode
  miss, identical bytes, corrupt entry; checks pass and fail; log events; CLI). Plus
  fixture tests that pin the 14 by-eye checks and re-run the checks on the real PDF text.
  Config tests cover the new keys (missing, invalid mode, fallback without beta, missing
  prompt file), and the literal scanner now includes the prompt file names.

**Prompt iterations.**
1. First live pilot (3 documents): HTTP 400, "too many parameters with union types (25 ...
   limit: 16)". Every Task 2 field is nullable.
2. Sent nullable text and amounts as strings with `""` for null: HTTP 400, "compiled grammar
   is too large". Probed schema variants with a one-word message (a grammar error returns
   before any inference): 4 nullable booleans or 5 nullable dates still fail, and a single
   nullable object works. Final wire schema: strings with `""` for text, amounts, numbers
   and dates, `"true"/"false"/""` for booleans, and only `pay_app` nullable. The prompt's
   "null" wording was changed to "empty" to match (ASSUMPTIONS #58).
3. Pilot on 0003 (pay app + waiver page), 0008 (mid-word wrap) and 0010 (4 lines, two
   wraps): all correct on the first attempt.
4. Full run on 20 invoices: 19 API calls, all valid on the first attempt, no issues, and all
   14 by-eye checks right. No further prompt change was needed.

**What was corrected or decided differently from the prompt.**
- The Task 2 schema could not be sent as is (above). Strict output was kept, with a derived
  schema, rather than falling back to a non-strict tool.
- `messages.parse()` was not used (as asked). Forced `tool_choice` is rejected by this
  model, so the request uses `output_config.format` with `messages.create`.
- API retries use the SDK's built-in exponential backoff (`max_retries` from config), not a
  custom loop. Schema retries are a fresh request with the error, not a multi-turn reply
  (ASSUMPTIONS #64).
- Bug found in the live run: APINBOX_0019 is byte-identical to 0003, so it was a cache hit,
  and its invoice said `source_file: APINBOX_0003.pdf`. A cache hit now takes the current
  file name (test added).
- The second Batch 02 run was all cache hits and overwrote the run outputs with zero-token
  results. The fixtures were taken from the cache entries, which hold the original live
  results with real token counts. 0019 stays a cache hit, which is what happened.
- Extra: grounding also checks the replaced and original invoice numbers, and the pay-app
  check includes 1 + 2 = 3 and bill total = payment due (ASSUMPTIONS #61, #62).
- The cache key also includes the input mode and an output-schema hash (ASSUMPTIONS #63).

**Live run.** 20 documents, 0 with issues. Per document about 9,900 to 10,500 input and 560
to 850 output tokens (pay applications are at the high end). Total 190,329 input and 13,179
output tokens, about **$1.03** at $4 / $20 per million (Opus 5.5), roughly $0.054 per
document. Development calls on top of that: the 3-document pilot (30,481 in / 2,241 out, about
$0.17) and the schema probes (about 25,000 input tokens, about $0.10). About $1.30 in all.

---

## Task 6: Matching (2026-11-27)

**Task.** First, turn off the LLM refusal fallback (`llm.fallbacks: null`) without
invalidating the committed extraction fixtures. Then build `core/match.py`: from an
`ExtractedInvoice`, the reference data and the PO index, work out the vendor, the purchase
document, project, category, system, entity, department, bill-to validity and the PO line
for each invoice line, and report problems as typed issues. No LLM, no exception codes. Tests
on the 20 committed fixtures against a list of expected results, plus unit tests for each
problem case.

**What the AI did.**
- Fallback: checked that the setting is not in the cache key or the fixture check and that
  all 20 fixtures have `served_model == model`. Added that check to the fixture test, split
  the request test into "off by default" and "on when enabled", and fixed the config test
  that assumed it was on. The fixtures were not regenerated.
- Read the policy, the brief, the PO index entries, the vendor and entity tabs and every
  fixture's reference, vendor, bill-to, ship-to and lines before designing anything.
- Measured rapidfuzz scorers on the real data before choosing thresholds. Vendor names:
  `token_sort_ratio` after dropping legal suffixes puts true matches at 92-100 and the
  closest wrong vendor below 60. PO lines: plain fuzzy ratios were too weak (the telehandler
  line scored 50 against 33, and `partial_token_set_ratio` gave 100 to both lines). So it
  built a word-overlap score where a word counts by how well it separates the PO's lines.
  Every real line now scores 100 on its line and 0 on the other.
- Extended the models (typed `MatchIssue`, optional score / reference / reason /
  change-order fields, `fuzzy` method), added `settings.yaml matching` and the
  `requires_purchase_doc` / `vendor_fields` category keys with validation, and wrote
  `core/match.py`, with 65 matching tests and 11 config tests.

**What was corrected or decided along the way.**
- The PO index test that forbids `entry.doc` outside the index module flagged the module's
  own `.doc` attributes (any attribute named `doc`). They were renamed to `purchase_doc`.
- `on` in the stopword list loaded as a YAML boolean. It is now quoted.
- Issue messages were reworded after reading them as an AP reviewer would: the vendor
  master note in quotes, the score labelled, the ship-to shown once, and the line basis
  listing only the words that decided it.
- The likely-PO cost code fit first read only invoice lines, so a pay application without a
  reference could not get it. It now reads pay application lines too.
- A test assumed 0013's ship-to was blank. It prints "Pointe Grand Columbia", so the test
  was rewritten around that.
- Decisions recorded in ASSUMPTIONS #68-78. 0004 also gets `project_unconfirmed`: every
  document without a category carries an issue saying why. Inactive vendors are scored
  too, so a name closest to merged V1092 is reported, not quietly matched to V1002. With a
  PO, a name that clearly belongs to another vendor is `vendor_mismatch` and the PO's
  vendor ID is kept.

---

## Task 7: Rule checks (2026-11-27)

**Task.** Build `core/rules.py`: given an extraction result, its match result, the
reference data, the PO index and the amounts already billed, run every policy check (§2,
§5-§9, §11) and return all the CheckResults, each failed one with HOLD or INFO, the
exception key and a reason with the numbers. Add a summary (codes, routes, primary route,
confidence), a simple prior-billings source (history plus an in-memory list), one log event
per document, and tests on the 20 fixtures with a given list of expected outcomes. No
duplicates, coding or Decision.

**What the AI did.**
- Read the policy, the brief, the existing config, models and modules, and dumped every
  fixture's extraction and match result, the vendor master, the bill history, the periods
  and every PO index entry before designing the checks.
- Added the rule check settings (`match_issue_exceptions`, `route_priority`,
  `bank_change`, `lien_waiver`, `coi`, `vendors.coding_fields` in `rules.yaml`;
  `payment_details` in `settings.yaml`), validated in `config.py`. Every issue kind must be
  mapped, and the route priority must name every exception key once.
- Wrote `core/prior_billings.py` (the `PriorBillings` protocol, `HistoryBillings`,
  `from_invoice`) and `core/rules.py` with 15 checks, `run_checks`, `summarize` and the
  log event. 106 tests in `tests/test_rules.py`, 11 config tests.
- The first run over the 20 fixtures gave exactly the expected outcomes. The reasons were
  then read as an AP reviewer would, and four were reworded ("a invoice", the credit memo
  "not applicable" wording, the order of compared fields, the change order status).

**What was corrected or decided along the way.**
- The task proposed `missing_po`, `lien_waiver` and `insurance` as exception keys. The
  existing keys `no_po`, `lien_waiver_missing` and `coi_expired` were kept (ASSUMPTIONS #79).
- Matching leaves the category empty whenever there is no PO, so "construction with no
  reference → NOPO" and "stabilized without an agreement → OTHER" could not be told apart.
  A likely category was added, from the vendor's POs and history, then the bill-to. It is
  used for routing only, never for coding, and makes confidence medium (#80). With it,
  0012 is NOPO, a new vendor with no PO (0004) is NEWVEND + OTHER rather than also NOPO
  (#81), and Bluewater (its history bill has no project) gets the corporate-vendor message
  (#82).
- The PO index test that forbids reading `.doc` outside the index module flagged the
  context's `doc` attribute. It was renamed to `purchase_doc`, as in Task 6.
- The Task 1 literal scanner flagged the date format `%m/%d/%Y` (it is a settings value)
  and the words "not executed" (a change-order marker). Dates are now formatted by a
  helper without a format string, and the status text was reworded.
- `bills_against(doc_no)` was added to the proposed prior-billings interface, so the OVERPO
  reason can show history and run amounts separately (#97). Credit memos and documents
  that are not bills skip the checks that cannot apply to them (#84, #93).
- A test asserted "phone" was absent from a reason that always names the phone on file
  for Treasury's call-back. The test was fixed, not the reason. A fuzzy-match test with a
  skip guard was made a hard assertion once it was seen to match.
- Follow-up after review: a matched service agreement now counts like a PO or subcontract
  for the §2 bill-to correction, because it identifies the property. The code already gave
  INFO for any matched purchase document. The condition is now explicit (a usable PO,
  subcontract or service agreement that names a project), the reason names the document
  type, and a test covers 0008 addressed to HCM (#83 updated).

---

## Task 8: Duplicate check, ledger and the real prior billings (2026-11-27)

**Task.** Build `core/ledger.py` (append-only ledger with atomic writes and a reset that
keeps a backup) and `core/dedupe.py` (invoice number keys, merged vendors, the duplicate
check against the history, the ledger and the current run, and the real `PriorBillings`
for the OVERPO and pay application checks). Tests play run 1, a rerun of Batch 01 and
Batch 02 against a ledger in tmp_path. Writing the ledger during a run is Task 11.

**What the AI did.**
- Read CLAUDE.md, README, ASSUMPTIONS and the config, models, prior billings and rules
  code, and listed every fixture's number, total, reference, revised and stamp fields, the
  bill history and the vendor notes before designing the keys.
- Added `duplicates.invoice_number` and `vendors.merged_into` to `rules.yaml` and the
  ledger backup name and timestamp to `settings.yaml`, validated in `config.py` (merge
  cycles, backup name placeholders, single-character separators).
- Added optional ledger fields (`doc_type`, `gross_amount`, `retainage`,
  `billed_against` / `LedgerBilling`, `hold_codes`) with consistency checks, and optional
  provenance fields on `PriorBill`.
- Wrote `PriorDocuments` (history + ledger + in-run records; it also implements
  `PriorBillings`), `check_duplicate` with one log event per document, and the ledger
  functions. 94 new tests (`tests/test_dedupe.py`, `tests/test_ledger.py`).
- Ran the three runs as a script first. Every expected outcome matched before the tests
  were written; the reasons were then reread and the repeated "previously held" phrase for
  several runs was merged into one.

**What was corrected or decided along the way.**
- While designing the rerun it was seen that a resent document would also fail OVERPO or
  the pay application history against its own earlier entry (0003 resent: previous
  certificates $183,600 against $317,250 with itself included). `for_document` leaves a
  document's own entries out of its billings, so a resend is held as DUP only
  (ASSUMPTIONS #105); a test checks the resent 0003 (0019) still passes that check.
- Duplicate holds failed with "hold() got multiple values for argument 'key'": the
  details used `key`, which is the exception key parameter. Renamed to `invoice_key`.
- The Task 4 guard test (no `.doc` attribute outside the PO index) flagged an internal
  field named `doc`. Renamed to `prior`. A first rename with BSD `sed` and `\b` silently
  did nothing; it was redone in Python and the suite rerun.
- The `" "` separator would have been stripped to `""` by the strict config model. A
  first workaround used a placeholder character; it was replaced by turning off whitespace
  stripping for that one model.
- Decisions recorded in ASSUMPTIONS #98-110: prefixes are dropped only before a separator
  or digit; numeric-core near-matches with another amount are OTHER, medium; credits are
  not compared with bills by numeric core; the same file is always DUP; merges are checked
  against the vendor master; a NEWVEND resend is recognised by its printed name.
- Not done here: a CLI command for resetting the ledger (README shows a one-line Python
  call, as for the PO index). Running that call against the real `state/` folder was
  blocked by the permission check; the reset is covered by tests on a tmp ledger.

---

## Task 9: Coding and approvals (2026-11-27)

**Task.** Build `core/coding.py` (Intacct bill lines and Entrata handoff rows for a
document that passed every check, with header dates, terms, descriptions and validation)
and `core/approvals.py` (the §13 approval matrix). No LLM; coding never decides holds and
raises `CodingError` when a document cannot be coded safely. Tests on the committed
fixtures for every expected value in the task.

**What the AI did.**
- Read CLAUDE.md, README, ASSUMPTIONS, the config, models, reference lookups, PO index,
  matching and rules code, then dumped the master data workbook, the import template
  (Field_Guide, Example_Completed, Entrata_Handoff), the policy and the brief, and printed
  every relevant fixture with its match result and the purchase documents' lines before
  designing anything.
- Printed the literal scanner's token set first, so reasons name master data columns and
  template fields through config (`_column`, `field.upper()`) rather than literals.
- Added `rules.yaml coding` (term days, shared software vendor types, one-time service
  keywords, Entrata GL keyword map) and `settings.yaml coding` (DOC_TYPE values, date
  format, 80-character limit, description and memo templates, approver text), validated
  in `config.py`: template placeholders must be known names, description keys must be
  categories and coded document kinds, terms and Entrata GLs unique.
- Wrote approvals first (no dependency on coding: it raises `ApprovalError`), then coding:
  dates and terms, tax and allocation splits with the rounding difference where the policy
  puts it, the four line builders, Entrata rows, validation and the log event.
- Ran coding over all 20 fixtures as a script before writing tests. Every value the task
  lists matched on that first run (0002 allocation, 0003 retainage, 0005 Net 15, 0008 and
  0006 Entrata rows, 0010 tax split, 0011 adjustment, 0014 / 0016 / 0018). 95 new tests
  (`tests/test_coding.py`, `tests/test_approvals.py`).

**What was corrected or decided along the way.**
- Long memos: shortening the whole text would cut the tax amount off the end ("... incl.
  tax"). Shortening was limited to free-text placeholders (`{item}`, then the project and
  vendor names), so numbers and identifiers are never cut; trailing stopwords are dropped
  ("..., weekly service and" -> "..., weekly service").
- A credit memo that prints no original invoice now cannot be coded (hold OTHER), because
  §9 requires the number in the description. This narrows Task 7's #92; recorded as #118.
- Follow-up after review: that hold was moved out of coding into the rules as its own
  check, `credit_original_number` (HOLD, OTHER, "credit memo does not name the original
  invoice (§9)"), so the decision sits with the other policy checks and shows in the
  exception log like any hold. `credit_original` now only looks up a printed number (INFO
  when not found) and reports "not checked" when none is printed, so the gap is listed
  once. Coding keeps its CodingError as a safety net. #92 and #118 were rewritten as the
  two separate cases; tests cover the hold, the single report and the safety net.
- The approvals module was kept free of a `coding` import (separate `ApprovalError`) to
  avoid an import cycle.
- Review of the first test draft: one approval assertion relied on conditional-expression
  precedence and one "never forbidden" assertion checked only two literal prefixes. Both
  were rewritten (explicit parentheses; `is_gl_valid` against the master data).
- An `import string` placed inside a function in `config.py` was moved to the top.
- Decisions recorded in ASSUMPTIONS #111-123: summing per PO line, taxable-line rule, the
  one-time rule only for shared software, Entrata post month from the Intacct periods, the
  Entrata GL from the agreement text only, pay application checks, text templates in
  settings, approver joining on the Entrata row.

## Task 10: Output writers (2026-11-27)

**Task.** Build `core/outputs.py`: from the run's Decisions write intacct_import.csv,
entrata_handoff.csv, exception_log.csv, approvals.csv and a filled copy of the import
template into the run folder. No business logic: formatting, column order and a final
validation of the import file only. Tests on Decisions built from the committed fixtures.

**What the AI did.**
- Read CLAUDE.md, README, ASSUMPTIONS, the config loader, the result models, coding,
  approvals, rules and dedupe, the literal scanner in `test_config.py`, and dumped the
  import template (header rows, Field_Guide, the notes and autofilter on Entrata_Handoff)
  before designing.
- Found that `Decision` carried neither the document type nor the gross work, so
  approvals.csv could not show "gross work $148,500.00 exceeds $100,000.00" without the
  writer recomputing it. Asked the user before touching Task 2 / Task 9 modules (CLAUDE.md
  rule); the user chose optional fields. Added `approval_basis()` in `approvals.py`,
  `CodingResult.approval_basis`, `Decision.doc_type` and `Decision.approval_basis`, with
  the text in settings (`coding.approval_basis_format` / `_labels`). Own commit.
- Checked the scanner's token sources first: everything under `outputs` becomes a token,
  so values such as `utf-8` and `"; "` there would have flagged existing code. File names
  went to `outputs.files` (scanned, as they should be); formats and columns to a new
  `reports` section. All validated in `config.py` (unique plain file names, known
  encoding, exact column sets, labels for every DocType and Category).
- Wrote the writer: template headers → model fields, one formatting function for every
  file, the validation pass collecting every failure, the four tables, CSV and xlsx
  writers, staging folder and moves, the log event. Printed all four files on the fixture
  Decisions before finishing the tests and read them through.
- 52 new tests: 37 in `tests/test_outputs.py`, 11 config validation, 4 approval basis.

**What was corrected or decided along the way.**
- The first test draft had guessed fixture values (Gulfline as V1003, 9 Intacct rows,
  Gulfline on 0009); the printed files showed V1001, 10 rows and Summit Framing on 0009.
  The tests were fixed to the data, not the code to the tests.
- Validation errors came out in input order; decisions are now sorted by SUPDOC_ID before
  validating, so errors and rows share the file's order.
- A leftover placeholder (`_unused`) and an `__all__` list were removed from the new module
  before committing.
- The Entrata_Handoff tab has two notes under its header; filling from row 2 would have
  overwritten them once there were three rows, so rows are inserted above them instead.
- Decisions recorded in ASSUMPTIONS #124-131.
- Follow-up before merge (asked by the user): the pre-write validation now also checks the
  job cost fields row by row (TASK_ID needs PROJECT_ID, COST_TYPE_ID and REFERENCE_NO;
  PROJECT_ID needs TASK_ID), still without deciding which lines are job cost. 5 tests,
  including the retainage line. #126 updated.

## Task 11: Pipeline and CLI (2026-11-27)

**Task.** Wire the existing modules into one run: `core/pipeline.py` (no printing, returns
a `RunResult`) takes an inbox folder, produces the run folder and its manifest, then updates
the ledger. CLI: `ap-run --inbox [--label] [--offline]`, `ap-reset-state --confirm`,
`ap-runs`. End-to-end test of the demo sequence without API calls, then the real sequence
once on the project's state and cache.

**What the AI did.**
- Read CLAUDE.md, README, ASSUMPTIONS and every module in `core/` before designing. Took
  the per-document order from `dedupe.py`'s docstring and Task 10's test helper (match →
  run_checks with `prior.for_document` → check_duplicate → summarize → code_document →
  Decision → `plus_run`), so the pipeline uses the existing functions unchanged.
- Checked the literal scanner in `test_config.py` before adding settings. The new
  `outputs.run_timestamp_format` made `ap-extract`'s own timestamp literal a hit, so that
  line now reads the setting.
- One small change to an existing module: `extract_invoice(offline=True)` and the issue
  kind `offline`. Keeping the cache key logic in one place was better than copying it into
  the pipeline (ASSUMPTIONS #133).
- New settings `outputs.run_id_format`, `run_timestamp_format`, `run_label_pattern`,
  `manifest_file`, validated in `config.py` (both placeholders present, a folder name, a
  valid regex, a manifest name that is not an output file name).
- Ran the three-run demo in a scratch sandbox (temp settings, cache seeded from the
  fixtures, `--offline`) and read the exception logs and the manifest before writing the
  tests. 39 new tests in `tests/test_pipeline.py`: the three runs (files, holds, reasons,
  amounts, ledger after each run, manifests and hashes, CLI summary, execution log steps,
  `ap-runs`), plus output validation failure (no ledger records, existing ledger
  unchanged), an unexpected error on one document, a CodingError, offline with an empty
  cache, a run folder that already exists, label rules, an unreadable ledger, both reset
  modes, and the two new config validators.
- Real run: checked first that the project cache had an entry for all 20 PDFs under the
  current key, so the online runs made no API calls (0 calls, 35 cache hits). Then
  `ap-reset-state` (refused), `ap-reset-state --confirm` (no ledger yet), and the three
  runs. Their four CSVs are byte-identical to the test sandbox's, apart from run ids.

**What was corrected or decided along the way.**
- The first draft kept the ledger exception keys in check order. Switched to the
  summary's route_priority order, as Task 10's helper did (#138).
- `ap-runs` first sorted by start time with a sentinel for unreadable manifests. Run ids
  start with the UTC time, so folder name order is enough, and the sentinel went.
- Every held document joins the in-run list (Task 8's design), not only entered ones, as
  the task text said; only entered ones count as billings (#132).
- Decisions recorded in ASSUMPTIONS #132-141.
- Follow-up before merge (asked by the user): the API key is now needed only at the first
  cache miss, not at run start. The pipeline makes a client only when the key is set.
  `extract_invoice` reads a `None` client as "no key": the cache still works, and a miss
  gets a `no_api_key` issue, so that document is held OTHER and the run goes on. 3 tests:
  a fully cached run with no key and no `--offline`, a run where one document misses, and
  the extraction unit case. The first draft of the miss test left out 0003's fixture, but
  0019 has the same bytes and seeded the same cache entry, so the test used 0002 instead.
  #134 rewritten.

## Task 12: Submission package and live-session readiness (2026-11-28)

**Task.** Make the package complete and ready for the live session: narrow the
hardcoded-values test, make the run robust to unseen files (scans, non-PDFs, empty,
damaged and password-protected PDFs), commit the rerun evidence and the extraction cache,
rehearse the likely rule changes with tests and a guide (`docs/RULE_CHANGES.md`), and write
the final README, SUMMARY and this log ([prompt](docs/ai_prompts/task-12-submission.md)).

**What the AI did.**
- Re-read the brief and mapped each deliverable to a file (README, "Read next").
- *Scanner.* Replaced the Task 1 literal scanner with `tests/test_hardcoded_values.py`,
  which watches only folder and file names, sheet names, thresholds, dates and periods,
  exception codes, GL accounts and entity and vendor IDs (from the config and the master
  data). Before choosing to match exception codes as whole literals, it measured what a
  whole-word rule would flag: "COI expired" in reasons and "held (OTHER)" in CLI help. It
  added 13 planted-value cases (path, file, sheet, threshold as a string, a number and in a
  message, code, GL, entity, vendor, date, period, `date()` call) and 13 allowed generic
  strings. The "withhold retainage" workaround went back to `retainage`. The other two
  workarounds were left, since moving them would not be simpler (ASSUMPTIONS #142).
- *Robustness.* Extraction now checks each file before opening it, with reasons that say
  what to do ("AP to ask the vendor for an unprotected copy"). A PDF with no text layer is
  sent as a PDF and held with one `scanned` issue in place of the grounding checks, which
  cannot run on an image. The pipeline treats every non-hidden inbox file as a document,
  so a non-PDF is held, not silently skipped. Test inputs are generated in tmp_path
  (`tests/bad_inputs.py`): an image-only scan rendered from a real invoice with
  pypdfium2, and a hand-built PDF with a Standard security handler that needs a password.
  `tests/test_robustness.py` runs a mixed inbox with a fake client, then again offline
  (ASSUMPTIONS #143, #144).
- *Rule changes.* `tests/test_rule_changes.py` applies each likely change to a temporary
  rules.yaml or workbook copy and runs the real pipeline offline against a baseline. The
  effects were probed with a script first and the tests written from what the runs
  showed. The worked "new kind of rule", `vendor_type_limits` ("hold any bill over $X
  from vendor type Y"), was built as a real optional check, off as committed, so that
  request is a config edit in the live session (ASSUMPTIONS #145).
- *Evidence.* Checked that the 19 cache files are exactly the current-key entries of the
  20 invoices and equal to the fixtures, committed `cache/`, then ran the evidence sequence
  on a clean tree, offline and with no API key. Their CSVs are identical to the Task 11
  runs, so no change in this task moved a result. `tests/test_evidence.py` replays the
  sequence from `cache/` and compares; it was checked to fail when one evidence amount is
  changed by a cent.
- *Docs.* New README for an AP team member, with the developer reference moved to
  `docs/TECHNICAL.md`. Also `evidence/README.md`, `docs/RULE_CHANGES.md`, `SUMMARY.md`,
  `docs/ai_prompts/`.

**What was corrected or decided along the way.**
- The first scanner draft read `_name` / `_file` keys everywhere, so column headers such as
  "File Name" and "W9 on File" became watched paths. It was limited to the `outputs`,
  `logging` and `inputs` path keys.
- The first evidence pass recorded `git_dirty: true` in runs 2 and 3, because the ledger
  snapshots were being copied into the (untracked) `evidence/` folder during the sequence.
  It was rerun with the snapshots kept outside the repo until the end. All three manifests
  now say `git_dirty: false`.
- A first loop over the three runs used shell word splitting that zsh does not do, so only
  the reset ran. The commands were rerun one by one.
- The rule-change helper first used a relative sandbox path. `make_sandbox` resolves
  outputs against the project root, so the probe wrote folders into the repo. They were
  deleted and the helper now resolves the path.
- Adding the new vendor with placeholder contact details gave BANKCHG on 0004. That is
  correct behavior, so the rehearsal uses the invoice's own details, and
  `docs/RULE_CHANGES.md` says every vendor field matters.
- The robustness test first expected a "previously held" note on a rerun of an unreadable
  file. The duplicate check needs an extraction to compare, so it reports "not checked".
  The test now asserts the actual behavior. Adding a same-file note would change
  `dedupe.py`, which is outside this task, so it is recorded in #144 as a possible
  follow-up.
- Noticed while writing the guide: several tests pin the committed policy (the
  expected outcome of each invoice, the Policy §12 routes), so after a real rule change the
  full `pytest` fails by design. `docs/RULE_CHANGES.md` says so and gives the procedure
  (`ap-runs`, reset, rerun, diff).
- The fresh-clone check found a flaw in the new scanner tests. With the tolerance changed
  to $5,000, the planted-threshold cases failed, because they wrote `500.00` as a
  literal. They now take the thresholds from `rules.yaml`. The same check measured how
  many policy-pinned tests a real rule change trips, and `docs/RULE_CHANGES.md` now gives
  the numbers.

**Final check.** In a fresh clone of the branch: the README setup (`python3.12 -m venv`,
`pip install -e ".[dev]"`) worked as written. `pytest`: 973 passed, with no `.env` and no
API key. `pyflakes src tests` is clean. The three evidence runs (`ap-reset-state
--confirm`, then Batch 01, Batch 01 again, Batch 02, all `--offline`, `ANTHROPIC_API_KEY`
unset) made 0 API calls, and all 12 CSVs are identical to `evidence/` apart from the run
IDs. A secret scan of every tracked file and the git history found no key (the only match
is the `sk-ant-...` placeholder in the README).

**Follow-up (before merge).** Five parts, each committed separately
([prompt](docs/ai_prompts/task-12-submission.md#follow-up-1-2026-11-28-1619-utc)):
- *Relative paths.* The logger now takes the project root: Paths are written relative to
  it, and text such as error messages and tracebacks loses the project, code and Python
  folder prefixes (#147). The evidence was regenerated on a clean tree. All 12 CSVs are
  identical to the previous evidence apart from run IDs. `tests/test_relative_paths.py`
  covers the evidence, a normal run, unreadable files and a stopped run. Its first draft
  caught a traceback that still named the code's absolute location, which is why code and
  Python prefixes are stripped too.
- *Junk files.* Untracked 3 Office lock files and 3 `.DS_Store` files (`git rm --cached`);
  the ignore rules now match them in any folder.
- *Snapshot tests.* Measured rather than guessed: each of the ten RULE_CHANGES.md changes was
  applied to the real files of a fresh clone and the suite run. The `test_outputs` module
  fixture asserted today's entries, which errored all 30 writer tests, so that assertion
  became its own test. The tests that still failed (88 functions) and `test_rule_changes.py`
  are marked `snapshot`, and `pytest -m "not snapshot"` passed under all ten changes (#148).
- *Prompt files.* Read the 14 session transcripts (read-only). Tasks 1 to 11 were written
  from them, verbatim with UTC times, and the Task 12 file kept its prompt and gained this
  follow-up. Task 3's prompt was sent in two sessions (the first stopped after one line).
  The session before Task 1 drafted CLAUDE.md and is not a task. The scan for keys, emails
  and absolute paths found nothing to remove.
- *CLAUDE.md.* `cache/` and `evidence/` are committed. New rule: save the task prompt to
  `docs/ai_prompts/` at the start of a session and append follow-ups.
- Two shell slips along the way. zsh does not split an unquoted variable, so a copy step
  failed and was redone with explicit names. An in-place `sed` loop was refused by the
  safety check and redone in Python. Neither deleted or changed anything unintended.

## Task 13: Final ASSUMPTIONS.md edits (2026-11-28)

**Task.** Documentation only, no code changes: fix three stale statements in ASSUMPTIONS
(#146 absolute paths, the #43 heading, the #92 note on Task 8's key), record the
processing order as a new entry, add a "Read this first" summary at the top, and check every
`#N` cross-reference ([prompt](docs/ai_prompts/task-13-assumptions.md)).

**What the AI did.**
- Checked that `evidence/` was made after #147 before writing that it was. Each manifest's
  `git_commit` is the relative-paths commit with `git_dirty: false`. Since then only the
  pytest markers in `pyproject.toml` changed, and nothing in `src/`, `config/` or `cache/`.
  `tests/test_evidence.py` and `tests/test_relative_paths.py` pass, so the evidence was
  current and was not regenerated.
- #146 now says the evidence was regenerated after #147 and names only relative paths. The
  #43 heading says "built in Tasks 7 and 9" (#91, #114). The #92 sentence contradicted by
  #110 was removed.
- New #149 (processing order), at the end of the Pipeline section. The 0001 amounts were
  read from the evidence exception logs ($3,552.07 in run 1, $1,392.07 on the rerun).
- "Read this first": 13 one-line items for the decisions named in the prompt, each with its
  entry number.
- Listed every `#N` reference with the entry it sits in and checked each target by hand
  (49 references, all correct). Confirmed 149 entries with no duplicate number. No entry
  was renumbered, so the `ASSUMPTIONS #N` references in this log still hold.

**What was corrected or decided along the way.**
- The prompt asked #149 to say another order "would change only these in-run balances,
  never which documents are held". The AI tested this before writing it. A scratch script
  replayed the three evidence runs offline with each inbox in reverse order (the pipeline's
  `inbox_files` patched in memory, nothing in the repo changed). Only 0001's run 1 balance
  moved, to $1,392.07, and every document's status and codes matched. It is not true in
  general, though: a credit that brings an invoice within the tolerance, or two copies of one
  invoice in an inbox, would make the order decide the outcome. #149 therefore states it as
  a measured fact about these batches and names those cases.
- The "Read this first" items give the entry numbers as `#N` text, like the rest of the
  file. Numbered list items have no anchors to link to, and adding anchors would mean
  editing every referenced entry.
