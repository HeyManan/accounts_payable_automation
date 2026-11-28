# Task 6: Invoice matching

Branch `task-06-matching`. What was built and corrected: [AI_USAGE_LOG.md, Task 6](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `f3e16120`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 00:41 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, log, models,
core/reference.py, core/po_index.py, core/extract.py) before starting. Work on a new branch
`task-06-matching` from main.

0. Small config change first (its own commit)
   Set `llm.fallbacks: null` in settings.yaml, so every extraction is answered by the configured
   model only. Make sure the committed extraction fixtures stay valid: none of them used a
   fallback, so if the fallback setting is part of the cache key or the fixture check, adjust
   that so this change doesn't invalidate them. Don't regenerate the fixtures. Update ASSUMPTIONS
   and README.

This is Task 6: matching. Given an ExtractedInvoice, the reference data (Task 3) and the PO index
(Task 4), work out who the vendor is, which PO, subcontract or service agreement the invoice
bills against, which project, category, system, entity and department it belongs to, whether the
bill-to is valid, and which PO line each invoice line belongs to. No LLM in this task. Matching
reports what it found and any problems as issues. Turning issues into exception codes and holds
is Task 7, so don't assign codes or routes here.

Build src/ap_automation/core/match.py, returning the existing MatchResult (add Optional fields
only if needed, and explain them in ASSUMPTIONS):

1. Reference
   - Pull document numbers out of reference_raw with patterns from config
     (e.g. "Subcontract SC2410315-03" → SC2410315-03).
   - Look them up with get_purchase_doc. An active entry is a match (read it only through
     usable_purchase_doc). An inactive entry is an issue carrying its inactive_reason. A number
     that matches no entry is an issue.
   - Some references aren't indexed documents (e.g. LedgerLoop's "Order Form OF-2024-0332").
     Keep them as the reference number, and don't report them as missing, unless the category
     requires a PO (construction).
   - No reference at all: report it; whether that's a hold depends on the category (Task 7).

2. Vendor
   - When a purchase document is matched, its vendor ID is the main signal. Confirm that the
     invoice's vendor name matches it (normalized: case, punctuation, "&" vs "and", legal
     suffixes). A clear match to a different vendor is an issue.
   - With no purchase document, match the name against active vendors: exact after normalizing,
     then fuzzy (rapidfuzz) with the threshold and the margin over the second-best in config.
     Below threshold → vendor not found. Two close candidates → ambiguous. Never pick an inactive
     vendor (e.g. V1092).
   - Record the method (purchase_doc / exact / fuzzy) and the score.

3. Project, category, system, entity, department
   - Project comes from the purchase document, never from the invoice's ship-to or bill-to text.
   - Category comes from the project status via rules.yaml (ASSUMPTIONS #5). If
     project_system_conflict(...) reports a conflict, that's an issue.
   - Construction: posting entity and department from rules.yaml (HPC / OPS). Stabilized: the
     project's owner entity, system Entrata. Corporate: there is no project, and the vendor master
     marks the vendor as corporate (owner dept / default GL filled, as for LedgerLoop V1008).
     Department is the vendor's owner dept. Put which vendor fields mean "corporate" in config.
   - If the category can't be determined (e.g. Harbor Point 0012: a construction supplier with no
     reference, shipped to "Hillpointe jobsite"), report "project cannot be confirmed". Don't guess.

4. Bill-to
   - Valid if the bill-to name, or its "c/o" name, is a Hillpointe legal entity from the Entities
     tab (normalized, legal suffixes from config ignored). "Pointe Grand Simpsonville c/o
     Hillpointe Property Management, LLC" is valid.
   - A valid bill-to that differs from the posting entity is recorded as bill_to_corrected_from
     (Task 7 turns it into an INFO check, ASSUMPTIONS #8). E.g. 0014 "Hillpointe, LLC" → HPC.
   - Not a Hillpointe legal entity (e.g. 0004 "Hillpointe Development") is an issue.

5. Invoice line → PO line
   - One-line PO or subcontract: every invoice line maps to it.
   - Multi-line PO: match each invoice line's description to the PO line descriptions by word
     overlap / fuzzy score, with the threshold and margin from config. No per-PO keyword lists.
     Below threshold or ambiguous → an unmapped-line issue (never guess a line).
     E.g. PO2410315-014: telehandler and its delivery → line 1; scissor lift and its delivery → line 2.
   - Service agreement with fee components (SA-PGSIM-2026): map each invoice line to a component
     the same way. Without components (SA-PGATH-2026): the whole invoice maps to the agreement.
   - Pay application lines that name a change order ("Change Order 2: …") are linked to that CO in
     the subcontract's change-order log, so Task 7 can check whether it's executed. A named CO that
     isn't in the log is an issue.
   - Tax is not a line here; allocating tax across lines is coding (Task 9).

6. Likely-PO suggestion (only when there's no usable reference)
   - Score the vendor's active POs: unit rate on the invoice equal to the PO's parsed unit rate,
     project text, cost code fit. Return the best candidate with the reason, if it's clearly
     ahead. E.g. 0012 Harbor Point at $38.40/ton → PO241088-022 (not PO2410315-019 at $41.10).
   - It's a suggestion for the exception log only: never use it for project, lines or coding.

7. Issues and logging
   - Each issue has a kind from a fixed internal list (e.g. no_reference, reference_not_found,
     reference_inactive, vendor_not_found, vendor_ambiguous, vendor_mismatch, project_unconfirmed,
     project_system_conflict, bill_to_invalid, line_unmapped, change_order_not_in_log) and a
     plain-English message with the values involved.
   - One execution-log event per document with the match result and issues.

Tests (tests/test_match.py), using the committed extraction fixtures, no API calls. Expected
results:
- 0001 V1004, PO2410315-008, project 2410315, construction, HPC/OPS, all lines → line 1
- 0002 V1008, reference OF-2024-0332 kept, corporate, HCM, department IT, no issues
- 0003/0019 V1001, SC2410315-03 · 0013 V1010, SC2410315-09
- 0004 vendor not found, no reference, bill-to invalid
- 0005/0020 V1003, PO2410315-011 · 0016 V1003, PO241088-009, project 241088
- 0006 V1011 ("&" matches "and"), SA-PGSIM-2026, stabilized, Entrata, PGSIM, lines → grounds
  and pest components
- 0007 and 0014 V1007, PO241088-031; 0014 bill_to_corrected_from HLLC (Hillpointe, LLC)
- 0008 V1012, SA-PGATH-2026, stabilized, Entrata, PGATH
- 0009 V1005, SC2410315-06, the Change Order 2 line linked to CO2
- 0010/0017 V1002, PO2410315-014, lines → 1, 1, 2, 2 · 0015 V1002, telehandler lines → 1
- 0011 V1004, PO2410315-008 (credit memo)
- 0012 V1009, no reference, project unconfirmed, suggestion PO241088-022 with reason
- 0018 V1009, PO241088-022, project 241088
Also unit tests for: inactive PO entry, unknown reference, ambiguous vendor, vendor/PO mismatch,
inactive-only vendor match, ambiguous PO line, CO not in log.

Done when: pytest passes. Update README.md (what matching does), add assumptions under
"Matching (Task 6)" in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry, and commit following the
commit rules in CLAUDE.md. Don't merge.
```

## Follow-up 1 (2026-11-28 02:55 UTC)

```text
merge to main and push main, delete the 06 branch
```

**Claude's reply, in one line:** Merged task-06-matching into main (0b5af85), pushed, and deleted the branch.
