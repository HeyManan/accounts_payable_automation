# Task 8: Duplicate check and ledger

Branch `task-08-dedupe-ledger`. What was built and corrected: [AI_USAGE_LOG.md, Task 8](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `fc10cf1c`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 03:22 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, models,
core/reference.py, po_index.py, match.py, rules.py) before starting. Work on a new branch
`task-08-dedupe-ledger` from main.

This is Task 8: duplicate check, ledger, and the real PriorBillings. After this task the system
remembers what it has entered across runs, so nothing can be entered twice [Policy §10], and the
OVERPO and pay-app history checks from Task 7 see history + earlier runs + earlier documents in
the same run.

Build src/ap_automation/core/ledger.py and src/ap_automation/core/dedupe.py.

1. Ledger (state/ledger file, path and name from settings.yaml)
   - Use the existing Ledger / LedgerRecord models. Add Optional fields if needed (explain them
     in ASSUMPTIONS). Each record holds: vendor ID, normalized invoice key, invoice number as
     printed, doc type, amount, status ENTERED or HELD, hold codes, run ID, supdoc ID, file
     SHA-256, recorded_at, and what it billed against: purchase doc number(s) with net amount
     per doc, and for pay applications the gross, retainage and bill total.
   - Append-only: a status change is a new record, never an edit. "Is this key entered?" is true
     if any record for it is ENTERED.
   - load_ledger(path), append_records(path, records) with an atomic write (temp file, then
     rename), and reset_ledger(path) that keeps a timestamped backup of the old file instead of
     deleting it.
   - Writing to the ledger is the pipeline's job (Task 11), after outputs are saved. This task
     only provides the functions.

2. Invoice number normalization (all settings in rules.yaml)
   - Canonical key: uppercase, remove separators (space - _ / . #), and remove generic prefixes
     from a configured list (INV, INVOICE, NO). E.g. "INV-20417" → "20417", "inv 20417" → "20417",
     "PBS-604418" → "PBS604418".
   - Numeric core: digits only, leading zeros removed. Used only as a secondary check (below).
   - Merged vendors: rules.yaml `vendors.merged_into` maps a retired vendor ID to its surviving
     one (V1092 → V1002, from the vendor master note), so history keyed under the old ID still
     matches.

3. Duplicate check: check_duplicate(...) returns a CheckResult (key `duplicate`, DUP, route
   AP Manager)
   Sources: the history file, ledger ENTERED records, and documents entered earlier in the same
   run.
   - Same vendor (after the merged-vendor mapping) and same canonical key → DUP, confidence high.
     The reason names where it was found: "already entered as AP-260917 in Sage Intacct" or
     "entered in run <id> from APINBOX_0010".
   - Same vendor, same numeric core, but a different canonical key → DUP only if the amount is
     also equal (confidence high). If the amount differs, hold OTHER "possible duplicate of <X>",
     confidence medium.
   - Different vendors with the same number are never duplicates (Live Oak 55388 vs Copperline 55388).
   - Same vendor and same amount with a different number is never a duplicate (recurring
     services) [§10].
   - Revised invoices (revised flag or replaces_invoice_no, ASSUMPTIONS on Task 5): if the
     original or the same number is already ENTERED → DUP: "revision of an invoice already
     entered as <X>; AP Manager to decide whether an adjustment is needed", with both amounts
     if they differ. If the original was only HELD or never seen → not a duplicate; the revised
     invoice goes through every other check [§10, §11].
   - A previously HELD document sent again is not a duplicate. It goes through every check again
     [§11]. Add an INFO note: "previously held in run <id> for <codes>".
   - Use the `revised` flag, not the stamps list, to detect revisions (REVISED is in the title,
     not in stamps).

4. PriorBillings (the real one, replacing the history-only version for pipeline use)
   - Built from the history file + ledger ENTERED records + an in-run list that the pipeline
     adds to as it enters each document.
   - billed_against, bills_against and bills_for keep the interface Task 7 uses. Net amounts
     include credits. For pay applications, previous certificates compare against bill totals.
   - A document that is entered and later found to be a duplicate is never counted twice.

5. Logging: one execution-log event per document with the duplicate result and the key used.

Tests (tests/test_dedupe.py, tests/test_ledger.py), using the committed extraction fixtures and a
ledger in tmp_path:
- Run 1 (Batch 01, empty ledger): 0007 DUP (history AP-260922), 0015 DUP ("INV-20417" vs history
  "20417", AP-260917). 0014 is NOT a duplicate (Live Oak V1006 has 55388, Copperline is V1007).
  0005 and 0008 are NOT duplicates (same amount as earlier months, different numbers).
- Simulate run 1's entries by appending ENTERED records for 0002, 0003, 0005, 0008, 0010, 0011,
  0014 and HELD records for 0001, 0004, 0006, 0009, 0012, 0013 (0007 and 0015 are DUP).
- Rerun of Batch 01: every previously entered document is DUP (found in the ledger). Held
  documents are not DUP; they go through the checks again and get the "previously held" INFO note.
- Batch 02: 0016 not a duplicate; 0017 DUP (ledger, from APINBOX_0010); 0019 DUP (from
  APINBOX_0003); 0020 DUP (from APINBOX_0005); 0018 REVISED HPA-31877 not a duplicate, because
  the original 0012 was only held.
- PriorBillings: after the 0011 credit is entered, billed_against(PO2410315-008) = 168,450 − 2,160
  = 166,290; after Batch 01 entries, billed_against(PO2410315-014) includes RER-77310.
- Unit tests: a revised invoice whose original was entered → DUP with both amounts; numeric-core
  match with equal amount → DUP, with a different amount → possible duplicate (OTHER);
  merged-vendor history match; ledger append is atomic and reset keeps a backup;
  "entered" wins over a later "held" record for the same key.

Done when: pytest passes. Update README.md (how duplicate detection works, where the ledger lives,
how to reset it), add assumptions under "Duplicates and ledger (Task 8)" in ASSUMPTIONS.md, add an
AI_USAGE_LOG.md entry, and commit following the commit rules in CLAUDE.md. Don't merge.
```

## Follow-up prompts

None: the task was finished from the first prompt.
