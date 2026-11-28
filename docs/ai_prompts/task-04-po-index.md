# Task 4: PO and contract index

Branch `task-04-po-index`. What was built and corrected: [AI_USAGE_LOG.md, Task 4](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `26e3f3d2`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-27 23:16 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, log, models,
core/reference.py) before starting. Work on a new branch `task-04-po-index` from main.

This is Task 4: the PO and contract index. Parse every purchase order, subcontract excerpt and
service agreement PDF into the existing PurchaseDoc model and save them as one JSON index. No LLM
in this task. These documents use Hillpointe's own fixed templates, so plain text extraction plus
parsing is enough.

Before writing code, extract and read the text of all PDFs in the PO/contract folder (path from
settings.yaml) so the parser matches the real layouts. There are three templates:
PURCHASE ORDER, SUBCONTRACT EXCERPT and SERVICE AGREEMENT.

Build src/ap_automation/core/po_index.py:

1. Text extraction
   - Use pdfplumber (add it to pyproject.toml). Use word positions, not just raw text, so table
     columns are assigned by the x position of their header (Ln, Description, Cost Code,
     Cost Type, Pricing, PO Amount; and CO, Description, Status, Date, Amount).
   - Ignore lock files and non-PDFs, same as the invoice folders.

2. Parsing each template into PurchaseDoc
   - PO: PO number, PO date, vendor name and the vendor ID in brackets, project ID and name,
     description, status, lines (line no, description, cost code, cost type, pricing text,
     amount), PO total.
   - Subcontract: number, effective date, subcontractor + vendor ID, project, scope, cost code /
     cost type ("03300 / S"), original contract, retainage % from Article 5, whether a lien waiver
     is required per Article 5.3, change order log (id, description, status as printed, executed
     flag, date, amount), revised contract (executed COs only). "No change orders to date." means
     an empty list.
   - Service agreement: agreement number, owner entity, property (project) ID, vendor + ID, term
     start/end, scope, monthly fee, and the fee components if the scope lists them
     (e.g. "Grounds maintenance ($3,150) and monthly pest service ($700)"). The components are
     needed later to split an Entrata invoice across GL accounts.
   - Wrapped text: descriptions, pricing and change-order rows continue onto the next line
     (e.g. "Framing lumber package (studs, plates, joists," / "sheathing), delivered in phases";
     "Pending, not executed" followed by "Submitted 09/28/2026. Under review by PM. Not approved.").
     Join continuation lines into the row they belong to; never create extra rows from them.
   - Keep the pricing text as printed, and also parse a unit rate and unit when the text has one
     (e.g. "$38.40 per ton plus tax" → 38.40, ton; "$1,240.00 per month" → 1240.00, month).
     The rate is needed later to suggest a likely PO for an invoice with no PO reference.
   - Money is Decimal; dates are date. If PurchaseDoc lacks a field you need, you may add an
     Optional field. Explain why in ASSUMPTIONS.md. Don't change or remove existing fields.

3. Validation (using the Task 3 reference data)
   A document that fails any of these is not indexed: it gets a warning naming the file and
   the problem, and the other documents still index.
   - PO lines sum to the PO total
   - Subcontract: original contract + executed change orders = revised contract
   - Service agreement: fee components (if any) sum to the monthly fee
   - Vendor ID exists in the vendor master and is active, and the vendor name on the document
     matches it (normalize "&"/"and", case, punctuation)
   - Project ID exists in the Projects tab
   - Each line's cost code exists and its cost type is allowed for that code
   - Document numbers are unique across the folder
   Warning only, but still indexed: the project number embedded in the document number
   disagrees with the project field (e.g. PO2410315-xxx should be project 2410315).

4. Index file and sync
   - Index path from settings.yaml (reference_dir). Write it atomically (temp file, then rename).
   - Each entry stores source_file, source_sha256, indexed_at and an active flag.
   - sync_po_index(config, reference, logger) runs at the start of every pipeline run:
       new file → parse, validate, add
       changed file (SHA-256 differs) → re-parse, validate, replace
       unchanged → reuse the saved entry without re-parsing
       file removed → keep the entry, mark it inactive (past decisions stay explainable)
       parse or validation failure → not indexed, warning
   - Return a result with counts (added, updated, unchanged, deactivated, failed) and warnings.
   - Lookup helper: get_purchase_doc(index, doc_no) with exact match ignoring case and
     surrounding spaces. Pulling "SC2410315-03" out of "Subcontract SC2410315-03" is the
     matching task's job, not this one.
   - One execution-log event per sync with the counts and any warnings.

Tests (tests/test_po_index.py):
- Real files, all 12 index with no failures:
  - PO2410315-014 has two lines: 06100/E $15,000 and 09250/E $10,000, total $25,000
  - PO2410315-008's wrapped description is one line; total $180,000
  - PO241088-022 pricing parses to rate 38.40 per ton; PO2410315-019 to 41.10 per ton
  - PO2410315-011 parses to 1240.00 per month, cost code 01540, type O
  - SC2410315-06: CO1 executed $22,500; CO2 status "Pending, not executed", executed False,
    $18,400; revised contract $906,500; retainage 10; cost code 06100/S
  - SC2410315-03: CO1 executed, $0.00; SC2410315-09: no change orders
  - SA-PGSIM-2026: vendor V1011, property 3206040, monthly fee $3,850 with components
    $3,150 and $700; SA-PGATH-2026: V1012, property 310522, $1,475
- Sync on copies in tmp_path (never the originals): unchanged files are not re-parsed; a modified
  file is re-parsed; a new file is added; a removed file becomes inactive; an unparseable or
  invalid file gives a warning while the rest still index.

Done when: pytest passes and the index file is created from the real folder. Update README.md
(what the index is, where it lives, when it rebuilds), add assumptions under "PO index (Task 4)"
in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry, and commit following the commit rules in
CLAUDE.md. Don't merge to main.
```

## Follow-up 1 (2026-11-27 23:38 UTC)

```text
Two small follow-ups before merging task-04-po-index:

1. When an unchanged document fails the re-check against current master data (e.g. its vendor is
   now Inactive), keep its index entry but mark it inactive with an inactive_reason
   (e.g. "vendor V1002 is Inactive in the vendor master"), instead of dropping it. get_purchase_doc
   should still return inactive entries, clearly flagged, so the matching task can hold the
   invoice with the real reason rather than "PO not found". Add a test, and update the relevant
   ASSUMPTIONS entry.
2. Add pyflakes as an optional dev dependency in pyproject.toml (e.g. [project.optional-dependencies]
   dev), and mention it in README setup.

Run pytest, update the AI_USAGE_LOG.md entry for Task 4, and commit. Don't merge.
```

**Claude's reply, in one line:** Failing unchanged entries are now kept inactive with the real reason and get_purchase_doc returns them flagged; added pyflakes as a dev extra; flagged that first-time failures still get no entry (ASSUMPTIONS #51) for a decision; 337 tests pass.

## Follow-up 2 (2026-11-27 23:44 UTC)

```text
Decision on ASSUMPTIONS #51: yes, index first-time validation failures as inactive.
- If a document was parsed and its document number is known but validation fails (new, changed,
  or during a rebuild), store it as an inactive entry with inactive_reason set to the failure.
- If parsing fails before the document number is known, keep the current behaviour: no entry,
  a file-level warning in the sync result and log.
- Inactive entries are for explaining holds only: no code may use their lines or amounts for
  coding or PO balance checks. Add a test that proves it.
- Duplicate document numbers: keep the current rule (neither is indexed), but record both files
  in the warning.
Add tests for a first-time validation failure and for a rebuild from scratch giving the same
entries as an incremental sync. Update ASSUMPTIONS #51, run pytest, update AI_USAGE_LOG.md and commit.
Don't merge.
```

**Claude's reply, in one line:** Implemented the #51 decision: invalid documents indexed as inactive, usable_purchase_doc as the only accessor plus a static test, duplicates name both files, rebuild equals incremental; treated "parse fails after the number" as number-known and said so; 344 tests pass.

## Follow-up 3 (2026-11-27 23:56 UTC)

```text
merge task-04-po-index into main
```

**Claude's reply, in one line:** Merged task-04-po-index into main (190c251); asked before pushing.

## Follow-up 4 (2026-11-27 23:58 UTC)

```text
push it and delete the 04 branch
```

**Claude's reply, in one line:** Pushed main to origin and deleted task-04-po-index.
