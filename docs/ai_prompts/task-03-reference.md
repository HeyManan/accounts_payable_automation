# Task 3: Reference data loader

Branch `task-03-reference`. What was built and corrected: [AI_USAGE_LOG.md, Task 3](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `71584d3a`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

The same prompt was first sent in session `c41754fd`, which stopped after its first line ("I'll start by reading the project docs and existing code."). It was sent again, unchanged, in the session below, which did the work.

## Task prompt (2026-11-27 22:38 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, log, models)
before starting. Work on a new branch `task-03-reference` from main.

This is Task 3: reference data loader. Load the master data workbook and the history workbook into
the existing models (ReferenceData, Vendor, Project, Entity, Department, GL accounts, CostCode,
CostType, AllocationShare, Period, HistoryBill). Use the models from Task 2 unchanged; if a model
truly can't represent the data, stop and explain before changing it.

Build src/ap_automation/core/reference.py:

1. Loading
   - Workbook paths and sheet names come from settings.yaml.
   - Find columns by header name, not position. Put the mapping of model field → header text in
     settings.yaml so a renamed column is a config edit. A missing sheet or column fails loudly,
     naming the sheet and column.
   - Use openpyxl, read-only mode.

2. Excel traps to handle (check each against the real files)
   - IDs that must stay text with leading zeros: cost codes (01540, 03300), bank last 4 (0918),
     project IDs, vendor IDs, account numbers, invoice numbers in the history. If a cell arrives
     as a number, convert without ".0" and fail if it can't be done safely (e.g. a cost code that
     no longer matches the Cost_Codes list).
   - Money arrives from Excel as floats: convert via the cell value to Decimal and quantize to the
     cent using rules.yaml rounding. Never keep a float.
   - Dates may be date objects or text like "2027-03-31"; "N/A" (e.g. COI for software vendors)
     means not applicable → None, recorded as not applicable rather than missing.
   - Non-data rows: the history sheet has footnote rows under the table, the Allocation_Table has
     a "Total" row and a note row. Stop or skip safely and log what was skipped. Don't guess
     from position.
   - The GL list contains a range ("25000-25120"); represent it so "is account X allowed" works.
   - History "Entity" can be "Multiple" (allocated bills), and Entrata rows use Doc Type "Invoice".

3. Validation at load time (fail loudly or log a warning, as stated)
   - Fail: allocation shares (excluding the Total row) don't sum to 1.
   - Fail: rules.yaml forbidden GLs don't agree with the GL_Intacct usage notes (ASSUMPTIONS #4).
   - Fail: a project's posting entity or owner entity doesn't exist in Entities.
   - Fail: a cost type's COGS account doesn't exist in GL_Intacct.
   - Warn: a project's AP System column disagrees with the system its status maps to in rules.yaml
     (ASSUMPTIONS #5). Record it so matching can hold affected documents.
   - Warn: a vendor's status is Inactive (keep it loaded, but mark it).

4. Lookup helpers on ReferenceData (pure functions, no I/O)
   - vendor by ID; active vendors only; all vendors including inactive (for explanations)
   - project, entity, department by ID
   - allowed cost types for a cost code; COGS GL for a cost type; is a GL valid / forbidden
   - period status for a date; first day of the current open period
   - history bills by vendor; history bills by reference (PO / subcontract number)
   Don't compute billed-to-date or duplicates here; those belong to the rules and dedupe tasks.

5. Logging
   - One execution-log event per workbook loaded: rows loaded per sheet, rows skipped and why,
     warnings.

Tests (tests/test_reference.py):
- Against the real workbooks: counts per sheet, V1092 loaded but Inactive and excluded from active
  vendors, cost code "01540" keeps its leading zero, bank last 4 "0918" stays text, allocation
  sums to 1, the open period is October 2026 and a 09/30/2026 date maps to 10/01/2026, the history
  amount 9697.59 is Decimal("9697.59"), the footnote rows are not loaded as bills, and LedgerLoop's
  COI is "not applicable", not missing.
- Against small synthetic workbooks built in the test (tmp_path): a missing column fails with a
  clear message, a numeric cost code is handled, allocation not summing to 1 fails.

Done when: pytest passes. Update README.md (what the loader reads and the column-mapping config),
add assumptions under "Reference data (Task 3)" in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry,
and commit following the commit rules in CLAUDE.md. Don't merge to main.
```

## Follow-up 1 (2026-11-27 23:04 UTC)

```text
Two follow-ups before merging task-03-reference.

1. Rehearse a live rule change
   On copies of the workbooks in tmp_path (never the originals), test that:
   (a) adding a new active vendor row loads cleanly,
   (b) changing a vendor's COI date loads cleanly,
   (c) changing the allocation to 50/30/20 loads cleanly,
   (d) "pending" in a COI cell no longer stops the load.
   For (d), change the behaviour: a vendor-level data problem records a warning and marks that
   vendor's COI as unknown (distinct from "not applicable" and from a valid date), so the rules
   task can hold only that vendor's documents with COI ("COI date unreadable"). Keep stopping the
   load for structural problems: missing sheet or column, allocation not summing to 1, duplicate IDs.
   Add tests for all four cases and update ASSUMPTIONS #38.

2. Record the future-dated bill decision (logic is built later in Task 9, not now)
   - Add to rules.yaml: `periods.future_dated_action: hold` with allowed values `hold` and
     `post_to_open`, validated in config.py, with a comment citing Policy §7.
   - Update ASSUMPTIONS #43: by default a bill dated in a Future period is held (OTHER, routed to
     the AP Manager, confidence medium), because §7's "otherwise" was written for closed periods
     and §1 says to hold documents that don't fit the rules. `post_to_open` follows §7 literally.
     A bill dated in a period that is not on the Periods tab at all is always held, whichever
     setting is used. The decision is based on period status, never on today's date, so results
     are reproducible.

Run pytest, update the AI_USAGE_LOG.md entry for Task 3, and commit following the commit rules in
CLAUDE.md. Don't merge.
```

**Claude's reply, in one line:** Added live-change rehearsal tests on workbook copies (new vendor, COI date, 50/30/20 allocation, "pending" COI now a vendor warning, not a stopped load) and the periods.future_dated_action setting (plus future_status); ASSUMPTIONS #38 and #43 updated; 258 tests pass.

## Follow-up 2 (2026-11-27 23:10 UTC)

```text
merge task-03-reference into main
```

**Claude's reply, in one line:** Merged task-03-reference into main (c21da6b); not pushed, branch kept until asked.

## Follow-up 3 (2026-11-27 23:10 UTC)

```text
push main and delete the task-03-reference branch
```

**Claude's reply, in one line:** Pushed main to origin and deleted task-03-reference.
