# AI Usage Log

How AI was used to build this project, one entry per task.
Tool: Claude Code (model: Claude Opus 5.5) in VS Code.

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
