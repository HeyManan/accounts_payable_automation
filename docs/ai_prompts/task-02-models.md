# Task 2: Shared data models

Branch `task-02-models`. What was built and corrected: [AI_USAGE_LOG.md, Task 2](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `371df4a4`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-27 22:06 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config.py, log.py,
config/*.yaml) before starting. Work on a new branch `task-02-models` from main.

This is Task 2: shared data models. Every later task (reference loader, PO index, LLM extraction,
matching, rules, dedupe, coding, outputs, pipeline) will import these models and use them
unchanged, so design them carefully and keep them stable. No business logic in this task.

Before designing, read:
- ground_truth/AP_Policy/AP_Coding_Rules_and_Approval_Matrix.docx
- the import template workbook (Field_Guide, Import_Template, Entrata_Handoff tabs)
- the master data and history workbooks (column names)
- a few invoices from input_batches/ (a normal invoice, a pay application, a credit memo)
  and a PO and a subcontract excerpt, so the fields match the real documents

Build src/ap_automation/models.py (or a models/ package) with pydantic v2 models:

1. Reference data (filled by the Task 3 loader)
   Entity, Project, Vendor (incl. status, terms, remit address, phone, email if present, bank last 4,
   COI expiration, lien waiver required, default GL, owner dept), CostCode (allowed cost types),
   CostType (COGS account), Period, AllocationShare, HistoryBill (one row of the history file).

2. PurchaseDoc (filled by the Task 4 PO index)
   One model for PO, subcontract and service agreement: doc_no, doc_type, vendor_id, project_id,
   description, status, total / original contract, lines (line_no, description, cost_code,
   cost_type, amount), change_orders (id, description, status, date, amount), retainage_pct,
   monthly_fee, term dates, source_file, source_sha256.

3. ExtractedInvoice (filled by the Task 5 LLM extraction; this is the LLM's output schema)
   - source_file, doc_type (invoice / pay_application / credit_memo / other)
   - vendor block: name, address, phone, email, remit-to as printed
   - invoice_no, invoice_date, bill_to_name, ship_to / project text, reference_raw (as printed),
     terms_printed
   - lines (description, qty, unit, rate, amount), subtotal, tax_amount, tax_description, total
   - pay_app block (optional): application_no, period, the numbered contract lines (original sum,
     net change orders, contract to date, completed to date, retainage to date, earned less
     retainage, previous certificates, current payment due) and per-line this-period amount,
     retainage and any change-order reference
   - flags: lien_waiver_attached, lien_waiver_amount, payment_instruction_change (+ the text),
     revised, replaces_invoice_no, stamps (e.g. REPRINT, PAST DUE), original_invoice_ref (credits),
     notes (free text worth a human's attention)
   - Every field the document may not have is Optional and defaults to None. Never infer.
   - It must produce a clean JSON Schema (model_json_schema()) that can be sent to the Claude API
     as a structured output / tool schema: no custom types the schema can't express.

4. Pipeline results
   - MatchResult: vendor_id + how it was matched, purchase doc_no, project_id, category
     (construction / stabilized / corporate), system, posting entity, department, bill-to valid,
     bill-to corrected from, invoice-line → PO-line mapping, issues found.
   - CheckResult: check name, passed, exception key (the purpose key from rules.yaml, e.g.
     `duplicate`), severity (HOLD or INFO), plain-English reason with the numbers, details dict.
   - BillLine: one Sage Intacct import row. Field names are the snake_case form of the template
     columns (bill_no … supdoc_id), so the output writer can map them to the template header.
   - EntrataRow: one Entrata handoff row, matching the Entrata_Handoff tab columns.
   - Decision: supdoc_id, vendor, invoice_no, amount, status (ENTERED / HELD), all CheckResults,
     route(s), confidence (high / medium / low) + reason, approvers, bill_lines, entrata_rows,
     info notes.
   - LedgerRecord: vendor_id, normalized invoice key, raw invoice no, amount, status, exception
     keys, run_id, supdoc_id, source_sha256, recorded_at.

Rules:
- All money fields are Decimal (accept strings/ints; reject floats so rounding errors can't sneak
  in). Dates are datetime.date. Serialize money as strings with 2 decimals.
- Internal enums (doc_type, severity, status, category, confidence) are fine as Literal/Enum.
  Policy values (exception codes, routes, GL accounts, entity IDs, approver titles) are plain
  strings that come from config or the workbook, never enums hardcoded in models.
- Models only describe data. No file reading, no LLM calls, no rule logic.
- Docstring on each model saying which task fills it and which tasks read it.

Tests (tests/test_models.py):
- Each model validates a realistic example taken from the real documents (e.g. the Gulfline pay
  app, the Ridgeway two-line invoice, the Pinecrest credit memo, PO2410315-014, SC2410315-06)
- Floats are rejected for money; strings like "15102.07" are accepted
- JSON round-trip (dump → load) gives an equal object
- ExtractedInvoice.model_json_schema() is valid and contains no unsupported types
- Optional fields default to None

Done when: pytest passes, and README.md has a short "Data models" section listing each model and
which task fills it. Record any design choice in ASSUMPTIONS.md under "Data models (Task 2)",
add an AI_USAGE_LOG.md entry, and commit following the commit rules in CLAUDE.md.
Don't merge to main.
```

## Follow-up 1 (2026-11-27 22:28 UTC)

```text
Add to ASSUMPTIONS.md under Data models (Task 2): the vendor master has no email column, so the
BANKCHG check compares only fields the master has (remit address, phone, bank last 4). An email
printed on an invoice is not by itself a payment-detail change (e.g. Gulfline 0003 must not be
held). Also confirm that a Decision with status ENTERED may carry INFO-severity checks, and add a
test for it if missing. Run pytest and commit.
```

**Claude's reply, in one line:** Added ASSUMPTIONS #27 (BANKCHG compares only remit address, phone and bank last 4) and #28, and a test that an ENTERED decision may carry INFO checks (Copperline 0014); 188 tests pass.

## Follow-up 2 (2026-11-27 22:36 UTC)

```text
merge into main and delete the branch task-02-models
```

**Claude's reply, in one line:** Merged task-02-models into main (b80d0b9) and deleted the branch; nothing pushed.
