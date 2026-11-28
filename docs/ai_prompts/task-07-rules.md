# Task 7: Rule checks

Branch `task-07-rules`. What was built and corrected: [AI_USAGE_LOG.md, Task 7](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `dddc1446`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 02:59 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, models,
core/reference.py, po_index.py, extract.py, match.py) before starting. Work on a new branch
`task-07-rules` from main.

This is Task 7: rule checks. Given an ExtractionResult, its MatchResult, the reference data, the
PO index and the amounts already billed, run every policy check and return a list of CheckResults
(Task 2 model). Each failed check has severity HOLD or INFO, the exception purpose key from
rules.yaml, and a plain-English reason with the numbers. No LLM. The duplicate check (DUP) is
Task 8; coding and posting dates are Task 9. Don't build those here.

Build src/ap_automation/core/rules.py: one small function per check, plus run_checks(...) that
runs them all and returns every result (don't stop at the first failure; the exception log needs
all reasons).

Inputs
- ExtractionResult (invoice + extraction issues), MatchResult, ReferenceData, PO index entries
  (only through usable_purchase_doc), and a PriorBillings object with:
    billed_against(doc_no) -> Decimal        (net, credits included)
    bills_for(vendor_id, doc_no) -> list     (for pay-app history checks)
  Task 8 and the pipeline will provide the real one (history + ledger + bills entered earlier in
  the same run). Here, implement a simple version built from the history file plus an in-memory
  list, and use it in tests.

Checks (policy section in brackets; all values from rules.yaml / settings.yaml)
1. Extraction issues (Task 5) → hold OTHER, with the issue as the reason.
2. Document type: anything that isn't a bill, pay application or credit memo (e.g. a standalone
   lien waiver) → hold OTHER, "not a bill or credit" [§11].
3. Matching issues → map each MatchIssue kind to an exception purpose key with a mapping in
   rules.yaml. Proposed mapping:
   - vendor_not_found → new_vendor (NEWVEND)
   - construction with no_reference / reference_not_found / project_unconfirmed → missing_po (NOPO).
     Include the likely-PO suggestion in the reason, if there is one [§6].
   - stabilized with no service agreement → other, routed to the AP Manager (NOPO's route is the
     Project Manager, and stabilized communities have a Community Manager instead)
   - change_order_not_in_log → unapproved_change_order (UNAPPCO)
   - vendor_inactive, vendor_mismatch, vendor_ambiguous, reference_inactive, reference_ambiguous,
     bill_to_invalid, bill_to_missing, line_unmapped, project_system_conflict → other, with the
     specific reason
   - a corporate vendor with no Owner Dept or Default GL (e.g. Bluewater V1014) → other:
     "Corporate vendor with no owner department or default GL on file; AP to assign department
     and GL"
   - bill_to_corrected_from → INFO (not a hold), "addressed to <X>, posted to <Y> per <PO>" [§2]
4. Payment details (BANKCHG) [§8, ASSUMPTIONS #27]: hold if the invoice asks to change payment
   instructions, or if the printed remit address (or the vendor address when no remit-to is
   printed), phone or bank last 4 differs from the vendor master. Compare only fields the master
   has; never compare email. Normalize addresses (case, punctuation, common abbreviations like
   St/Street, Rd/Road, Ste/Suite) and phones (digits only). Bank last 4 unknown in the master →
   hold BANKCHG, "bank details on file unreadable; Treasury to verify". Route: Treasury, verify
   by phone number on file. Never use contact details from the invoice.
5. Over PO (OVERPO) [§6], POs only: PO total − billed_against(PO) − this invoice. If over by more
   than the tolerance → hold, showing PO total, billed in history, billed earlier in this run,
   this invoice, and the amount over. Credit memos are never OVERPO.
6. Unapproved change order (UNAPPCO) [§5]: hold the whole pay application if any line is linked
   to a change order that isn't executed (executed False or unknown), or if the application's
   net change by change orders / contract sum to date differs from the executed change orders in
   the log.
7. Lien waiver (LIEN) [§5]: for vendors marked Lien Waiver Required (unknown counts as required,
   say so in the reason), the waiver must be attached, conditional, for the current payment due,
   and through the end of the application period. Missing or wrong → hold.
8. Insurance (COI) [§5]: the vendor's COI expiration must be on or after the bill date. Expired,
   blank or unreadable → hold. Not applicable (N/A) → pass. Add
   `coi.applies_to: all | pay_applications` to rules.yaml, default `all` (every vendor with a
   COI date is checked), and record the reasoning in ASSUMPTIONS.
9. Pay-app history [§5]: previous certificates on the application must equal the vendor's earlier
   bills for that subcontract (bill totals, from PriorBillings); retainage % must equal the
   subcontract's. Mismatch → hold OTHER with both numbers.
10. Service agreement fee [§6]: the invoice total must equal the monthly fee (tolerance from config)
    and lines must match the fee components when there are any. Mismatch → hold OTHER.
11. Bill date period [§7]: the date is in a Future period → act on `periods.future_dated_action`
    (default hold OTHER, confidence medium, ASSUMPTIONS #43). The date is in no period on the
    Periods tab → always hold OTHER.
12. Vendor data needed for coding is unknown (e.g. terms) → hold OTHER, naming the field.
13. Credit memo: the original invoice isn't in the history or PriorBillings → INFO
    "original invoice not found".

Summary helper
- summarize(checks, rules) → all hold codes, all routes, one primary route, confidence
  (high / medium / low) with a reason.
  - Primary route comes from a priority list in rules.yaml (proposed: new_vendor, bank_change,
    duplicate, missing_po, unapproved_change_order, lien_waiver, insurance, over_po, other).
  - Confidence: high when a clear rule failed or everything passed; medium for judgment calls
    (future date, fuzzy vendor match, suggestion-based reason); low when the result depends on
    an extraction issue.
- Don't build the Decision here; the pipeline (Task 11) does that.

Logging: one execution-log event per document with every check's result.

Tests (tests/test_rules.py), using the committed extraction fixtures plus match results, and
PriorBillings from the history only (no ledger, no other invoices from this run). Expected:
- 0001 OVERPO: PO $180,000, history $168,450, invoice $15,102.07, over by $3,552.07
- 0004 NEWVEND + OTHER (bill-to "Hillpointe Development"); primary route Vendor Master team
- 0006 BANKCHG (payment-instruction request; remit address, phone and bank 9930 vs 2215 differ)
- 0009 UNAPPCO (CO2 pending; contract sum $924,900 vs executed $906,500) + LIEN (no waiver);
  primary route Project Manager
- 0012 NOPO, reason includes the PO241088-022 suggestion
- 0013 LIEN (waiver "to follow") + COI (expired 2026-09-15, bill 09/29/2026)
- 0014 INFO bill-to correction only (no holds)
- 0003/0019 pass: math ties to history ($86,400 + $97,200 = $183,600), waiver attached for
  $133,650, COI 2027-03-31
- 0003 must not be held for its printed email (ASSUMPTIONS #27)
- 0002, 0005, 0007, 0008, 0010, 0011, 0015, 0016, 0017, 0018, 0020 pass all checks here
  (duplicates are caught in Task 8)
Plus unit tests for each check's pass and fail cases, credit memo never OVERPO, OVERPO
including amounts billed earlier in the run (e.g. 0001 after the 0011 credit is entered:
over by $1,392.07), exactly $500 over not held (ASSUMPTIONS #1), future-dated and no-period
dates, unknown lien-waiver flag, unknown bank last 4.

Done when: pytest passes. Update README.md (list of checks and where their settings live), add
assumptions under "Rules (Task 7)" in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry, and commit
following the commit rules in CLAUDE.md. Don't merge.
```

## Follow-up 1 (2026-11-28 03:19 UTC)

```text
Follow-up before merging task-07-rules: for the bill-to correction rule (§2), treat a matched
service agreement like a PO or subcontract. It identifies the property, so a stabilized invoice
addressed to the wrong Hillpointe entity but matched to its service agreement gets the INFO
correction, not a hold. Add a test (e.g. a copy of the 0008 fixture with a different Hillpointe
entity as bill-to). Update the ASSUMPTIONS entry, run pytest and commit. Don't merge.
```

**Claude's reply, in one line:** A matched service agreement now counts like a PO or subcontract for the bill-to correction (explicit condition, reworded reason, test with 0008 addressed to HCM); ASSUMPTIONS #83 updated; 615 tests pass.

## Follow-up 2 (2026-11-28 03:20 UTC)

```text
merge task-07-rules into main and push, delete the 07 branch
```

**Claude's reply, in one line:** Merged task-07-rules into main, pushed, and deleted the branch.
