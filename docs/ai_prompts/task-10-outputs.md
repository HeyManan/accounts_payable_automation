# Task 10: Deliverable file writers

Branch `task-10-outputs`. What was built and corrected: [AI_USAGE_LOG.md, Task 10](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `f2736105`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 04:03 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, models,
core/coding.py, core/rules.py, core/dedupe.py) before starting. Work on a new branch
`task-10-outputs` from main.

This is Task 10: output writers. Given the run's list of Decisions (Task 2 model), write the
deliverable files into a run folder. No business logic: every value is already decided. Only
formatting, column order and final validation happen here.

Build src/ap_automation/core/outputs.py with write_outputs(decisions, run_dir, config,
reference) → a list of the files written. File names and column lists come from settings.yaml.

1. Sage Intacct import: intacct_import.csv [Field_Guide]
   - Column order read from the template's Import_Template header row, never written in code.
   - One row per BillLine, in document order (by SUPDOC_ID), with header fields repeated on every
     line and LINE_NO 1, 2, 3 within each bill.
   - Dates with format_date (MM/DD/YYYY). Amounts as plain numbers with 2 decimals, no thousands
     separator, minus sign for negatives. Conditional fields left blank when not used. UTF-8.
   - Validate the whole file before writing, because Intacct rejects the full file if any row
     fails: required fields present, each bill's lines sum to its amount owed, no forbidden GL,
     TASK_ID always with COST_TYPE_ID, DESCRIPTION and LINE_MEMO ≤ 80 chars. Any failure raises
     an error naming the bill and field, and no file is written.

2. Entrata handoff: entrata_handoff.csv
   - Columns from the template's Entrata_Handoff tab, same formatting rules, one row per
     EntrataRow (split rows stay separate).

3. Exception log: exception_log.csv [brief, Policy §11, ASSUMPTIONS #8]
   - One row per document that was not entered (status HOLD): file name, vendor ID and name (the
     printed name if the vendor is unknown), invoice number as printed, amount as printed,
     exception code(s), reason(s), primary route, all routes, confidence and its reason.
     A document with several holds stays one row: codes and reasons joined with "; " in
     route-priority order.
   - Plus one row per entered document that has INFO checks (status INFO, code blank), e.g. 0014's
     bill-to correction and any "previously held" note.
   - Column names from settings.yaml.

4. Approvals: approvals.csv [Policy §13; brief: "include the required approvers for each bill
   you did enter"]
   - One row per entered document: file name, vendor ID and name, invoice number, doc type,
     system (Sage Intacct / Entrata), category, amount, approvers joined with "; ", and the basis
     for any additional approver (e.g. "gross work $148,500.00 exceeds $100,000.00").

5. Filled template: ap_import.xlsx
   - A copy of the import template workbook with the Import_Template and Entrata_Handoff tabs
     filled with the same rows as the CSVs. Other tabs (Field_Guide, Example_Completed) are left
     untouched. Can be turned off with a setting.

6. General
   - Every file is written even when it has no rows (header only). An empty Intacct file on a
     rerun is the evidence that nothing was entered twice.
   - Write everything to a temporary folder inside run_dir first, then move the files into place,
     so a failure never leaves half a set of outputs.
   - One execution-log event listing the files written and their row counts.

Tests (tests/test_outputs.py), using Decisions built from the committed fixtures with the existing
modules (a small test helper is fine). Cover entered 0002, 0003, 0008, 0010, 0011, 0014 and held
0001, 0004, 0006, 0009:
- Intacct header equals the template header exactly, in order; 0003 has two rows (+148500.00 /
  −14850.00) with header fields repeated; 0011 is an Adjustment with −2160.00; amounts are
  "1271.29" style strings; dates are MM/DD/YYYY
- Entrata file has 0008's row with 6200-0085 and 1475.00
- Exception log: one row each for 0001, 0004, 0006, 0009 (0004 shows NEWVEND; OTHER in one row,
  0009 shows UNAPPCO; LIEN), plus an INFO row for 0014
- Approvals: 0003 lists Project Manager Pointe Grand Columbia and VP Construction with the basis
- Reading the CSVs back with the csv module gives the same values; the files are UTF-8
- ap_import.xlsx has the rows in both tabs and its Field_Guide tab is unchanged
- No decisions → every file exists with only a header
- An invalid bill line → error, and no files are written

Done when: pytest passes. Update README.md (list of output files and what each one is for), add
assumptions under "Outputs (Task 10)" in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry, and commit
following the commit rules in CLAUDE.md. Don't merge.
```

## Follow-up 1 (2026-11-28 04:24 UTC)

```text
Small follow-up before merging task-10-outputs: add a row-level consistency check to the
pre-write validation, without deciding what is job cost. If a row has TASK_ID, it must also have
PROJECT_ID, COST_TYPE_ID and REFERENCE_NO (Field_Guide: required for HPC job cost, including
retainage lines). If a row has PROJECT_ID, it must have TASK_ID. Failures are reported like the
other validation errors and no file is written. Add a test, update ASSUMPTIONS #126, run pytest
and commit. Don't merge.
```

**Claude's reply, in one line:** Added the row-level job cost consistency check to the pre-write validation (TASK_ID needs PROJECT_ID, COST_TYPE_ID, REFERENCE_NO; PROJECT_ID needs TASK_ID) with tests; ASSUMPTIONS #126 updated; 863 tests pass.
