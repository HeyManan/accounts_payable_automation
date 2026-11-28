# Task 9: Bill coding and approvals

Branch `task-09-coding`. What was built and corrected: [AI_USAGE_LOG.md, Task 9](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `1818be8f`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 03:43 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, models,
core/reference.py, po_index.py, match.py, rules.py, dedupe.py) before starting. Work on a new
branch `task-09-coding` from main.

This is Task 9: coding and approvals. For a document that has passed every check (no HOLD),
build its Sage Intacct bill lines (BillLine) or Entrata handoff rows (EntrataRow), and its
required approvers. No LLM. Coding never decides holds. If a document can't be coded safely
(unmapped Entrata GL, totals don't tie, a missing required field), raise a CodingError with a
plain-English reason, and the pipeline (Task 11) will hold it as OTHER.

Build src/ap_automation/core/coding.py and src/ap_automation/core/approvals.py. All GL accounts,
keywords, templates and thresholds come from rules.yaml / settings.yaml or the workbook.

1. Header fields (Intacct) [Policy §7, §9, Field_Guide]
   - BILL_NO: the invoice or credit memo number exactly as printed. DOC_TYPE: Bill, or Adjustment
     for credit memos. VENDOR_ID from matching. SUPDOC_ID: file name without extension.
   - BILL_DATE: printed date. GL_POSTING_DATE: the bill date if its period is Open; if Closed,
     the first day of the current open period. If the period is Future and
     `periods.future_dated_action` is post_to_open, also the first day of the open period (with
     the default `hold`, Task 7 already held it).
   - TERM_NAME from the vendor master, never from the invoice. DUE_DATE = bill date + term days
     (term → days map in rules.yaml), counted from the bill date, not the posting date.
     Adjustment: due date = bill date.
   - REFERENCE_NO: the PO / subcontract number, or a corporate reference such as the order form
     (OF-2024-0332).
   - DESCRIPTION (≤ 80 chars): from configurable templates per document kind, like the example
     "Summit Framing Pay App 4 Pointe Grand Columbia". Credit memos name the original invoice
     [§9]. Truncate safely, never mid-number.
   - Dates formatted MM/DD/YYYY as the Field_Guide says.

2. Construction job cost lines [§3, §4]
   - One bill line per PO line the invoice maps to (from MatchResult's line mapping); invoice
     lines mapped to the same PO line are summed. Record this in ASSUMPTIONS.
   - ACCT_NO from the cost type's COGS account (Cost_Types tab). LOCATION HPC, DEPARTMENT OPS
     (rules.yaml). PROJECT_ID, TASK_ID (cost code), COST_TYPE_ID from the PO line.
   - Tax, freight, delivery and surcharges follow the line they relate to (already in the
     mapping). A single tax total is allocated to lines in proportion to taxable amounts,
     rounded to the cent, with any rounding difference on the largest line [§4].
   - LINE_MEMO from a template (≤ 80 chars).

3. Pay applications [§5, Example_Completed]
   - Line 1: gross work completed this period to the COGS account. Line 2: retainage withheld
     this period as a negative line to the retainage GL (20500, rules.yaml), with the same
     project, cost code and cost type.
   - Retainage % is stored as a percentage (10 → 0.10, ASSUMPTIONS #16). Compute gross ×
     fraction, round, and it must equal the printed retainage this period. If it doesn't,
     raise CodingError.
   - The bill total must equal the current payment due, or raise CodingError.

4. Credit memos [§9]
   - DOC_TYPE Adjustment, every amount negative, coded like the original bill (same PO line,
     cost code, cost type, GL), with tax handled the same way. The description references the
     original invoice number.

5. Corporate [§2, §3]
   - Shared corporate software (vendors whose type is in a configured list, e.g. "Software", as
     LedgerLoop V1008): split the subscription portion across entities per the Allocation_Table,
     rounded to the cent, with any rounding difference on the entity in
     `rounding.allocation_difference_to_entity` (HCM). GL is the vendor's Default GL.
   - One-time services on the same invoice (keywords in rules.yaml: implementation, consulting,
     training) are not allocated: 100% to HCM on the one-time services GL (65010).
   - Other corporate bills: HCM, the vendor's Default GL.
   - DEPARTMENT: the vendor's Owner Dept on every line. PROJECT/TASK/COST_TYPE blank.

6. Entrata handoff rows [§2, §3, Entrata_Handoff tab]
   - Property name, owner entity, PROJECT_ID, VENDOR_ID, vendor name (from the master), invoice
     no, invoice date, post month, due date (vendor-master terms), Entrata GL, description,
     amount, approver, SUPDOC_ID.
   - Post month: the bill date's month if open, otherwise the current open period (same rule
     as Intacct); record this in ASSUMPTIONS.
   - Entrata GL from a keyword map in rules.yaml (e.g. grounds / landscaping → 6200-0055,
     pest → 6200-0075, pool → 6200-0085). One row per fee component when the agreement has
     components (SA-PGSIM: $3,150 grounds, $700 pest). Otherwise one row with the GL from the
     agreement's scope (SA-PGATH pool service → 6200-0085). No GL match → CodingError.

7. Approvals [§13] (approvals.py)
   - Construction: the project's approver from the Projects tab; plus VP Construction when gross
     work billed exceeds the threshold (pay app gross before retainage; other bills total
     including tax, ASSUMPTIONS #2).
   - Stabilized: the Community Manager from the Projects tab; plus Regional Property Manager when
     the invoice exceeds the threshold.
   - Corporate: Department head of the owner department; plus CFO when the bill exceeds the
     threshold.
   - Adjustments: AP Manager review only.
   - "Exceeds" means strictly greater (ASSUMPTIONS #1).

8. Output validation (before returning)
   - Lines sum to the amount owed or credited. ACCT_NO is valid and never forbidden. TASK_ID has
     a COST_TYPE_ID that's allowed for that cost code. Required fields are present. Memo and
     description fit in 80 chars. Any failure → CodingError naming the field.

9. Logging: one execution-log event per document with the lines produced and the approvers.

Tests (tests/test_coding.py, tests/test_approvals.py), using the committed fixtures. Expected:
- 0002 LedgerLoop: HCM 66025 1,452.90 · HPC 66025 1,271.29 · HPM 66025 908.06 · HCM 65010
  1,050.00; total 4,682.25; dept IT; ref OF-2024-0332; bill 10/01/2026, posting 10/01/2026,
  due 10/31/2026, Net 30; approver Department head, IT
- 0003 Gulfline: 51000 +148,500.00 and 20500 −14,850.00, HPC/OPS/2410315/03300/S; total
  133,650.00; bill 09/30/2026, posting 10/01/2026, due 10/30/2026; approvers Project Manager
  Pointe Grand Columbia + VP Construction
- 0005 Coastal: 54000 1,240.00, 2410315/01540/O; due 10/16/2026 (Net 15, not "due upon receipt")
- 0008 Magnolia: Entrata, PGATH, 310522, 6200-0085, 1,475.00, post month October 2026, due
  10/31/2026; approver Community Manager, Pointe Grand Athens
- 0010 Ridgeway: 53000 06100/E 5,616.00 (5,200.00 + tax 416.00) · 53000 09250/E 1,452.60
  (1,345.00 + tax 107.60); total 7,068.60; due 11/04/2026
- 0011 Pinecrest credit: Adjustment, 50000 2410315/06100/M −2,160.00; due = bill date
  10/02/2026; description references PBS-603977; approver AP Manager review
- 0014 Copperline: 50000 241088/22000/M 8,081.71; due 11/06/2026; approver Project Manager
  Pointe Grand Kingsland East
- 0016 Coastal: 54000 241088/01560/O 2,180.00; due 10/23/2026
- 0018 Harbor Point: 50000 241088/31230/M 16,948.80; due 11/01/2026
- Sterling (0006 is held, but test the coding): Entrata rows 6200-0055 3,150.00 and
  6200-0075 700.00
- Unit tests: 10% retainage on 148,500.00 gives exactly 14,850.00; tax rounding difference goes
  to the largest line; allocation rounding difference goes to HCM; gross exactly 100,000.00
  doesn't add VP Construction; stabilized invoice over 5,000 adds the Regional Property Manager;
  an Entrata scope with no GL match raises CodingError; post_to_open sets the posting date to
  10/01/2026 for a November bill.

Done when: pytest passes. Update README.md (how coding works, where GL keywords and templates
live), add assumptions under "Coding and approvals (Task 9)" in ASSUMPTIONS.md, add an
AI_USAGE_LOG.md entry, and commit following the commit rules in CLAUDE.md. Don't merge.
```

## Follow-up 1 (2026-11-28 03:59 UTC)

```text
Small follow-up before merging task-09-coding: move the "credit memo with no original invoice
number" hold out of coding and into rules.py (Task 7) as its own check: HOLD, OTHER, reason
"credit memo does not name the original invoice (§9)". Keep the CodingError only as a safety net.
Update ASSUMPTIONS #92 and #118 so they read as two separate cases: no original number printed →
hold; original number printed but not found in history → INFO, entered. Add or adjust tests,
run pytest and commit. Don't merge.
```

**Claude's reply, in one line:** Moved the "credit memo with no original invoice number" hold into rules.py as check credit_original_number (coding keeps a safety net); ASSUMPTIONS #92 and #118 split into the two cases; 806 tests pass.
