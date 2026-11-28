# Task 5: LLM invoice extraction

Branch `task-05-extraction`. What was built and corrected: [AI_USAGE_LOG.md, Task 5](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `a61b9427`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 00:06 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at the existing code (config, log, models,
core/reference.py, core/po_index.py) before starting. Work on a new branch `task-05-extraction`
from main.

This is Task 5: LLM extraction. Turn one invoice PDF into a validated ExtractedInvoice. This is the
only module that calls the LLM. It extracts what is printed and makes no decisions: no matching,
no rules, no coding.

Before writing code, read the text of all invoices in input_batches/ (Batch 01 and Batch 02) so
the prompt covers every document type: normal invoices, pay applications with a lien waiver page,
a credit memo, stamped resends (REPRINT, PAST DUE) and a revised invoice.

Build src/ap_automation/core/extract.py and src/ap_automation/prompts/extract_invoice.md:

1. Input to the LLM
   - Extract the PDF's text with pdfplumber, keeping the layout (all pages, including lien waiver
     pages).
   - Add a setting `llm.input_mode: text | pdf` in settings.yaml. `text` (default) sends the
     extracted text; `pdf` sends the PDF itself as a document block. Model name, max tokens,
     timeout and retry limits come from settings.yaml.

2. The prompt (prompts/extract_invoice.md, loaded at run time, never inlined in code)
   - Extract exactly as printed. Never compute, infer, correct or fill in a value.
   - A field the document doesn't show is null. A blank or fill-in line such as
     "Customer PO: ______" means the reference is null.
   - Invoice and reference numbers are copied exactly as printed (e.g. "INV-20417", "Subcontract
     SC2410315-03"); normalizing is done later in code.
   - Amounts as printed, with parentheses meaning negative.
   - Wrapped descriptions are joined into one line item, never split into extra items.
   - Flags: lien waiver attached (only if the waiver itself is in the document; "to follow" or
     "under separate cover" means not attached), waiver type, amount and through date; any request
     to change bank or payment instructions (copy the text and any printed bank details);
     stamps such as REPRINT, PAST DUE, REVISED; "replaces invoice X"; a credit's original invoice.
   - Notes: copy any sentence a human reviewer should see (e.g. "Additional quantities per field
     request from site super", "New client. Please send W9 request").
   Store a hash of the prompt file; it goes in the log and is part of the cache key.

3. Structured output and validation
   - Use the Anthropic Python SDK. Send ExtractedInvoice's LLM schema (from Task 2) as a strict
     tool or structured-output schema. Per ASSUMPTIONS #18, validate the answer yourself and add
     source_file and source_sha256 in code. Don't use messages.parse() with this model.
   - If the answer fails schema validation, retry once, sending the validation error back.
     API errors retry with backoff. Limits come from config.
   - Return an ExtractionResult: the ExtractedInvoice (or None), a list of issues, attempts, token
     usage, model, prompt hash.

4. Checks in code after extraction (these produce issues, not decisions)
   - Arithmetic: line amounts sum to the subtotal; subtotal + tax = total.
   - Pay applications: completed to date − retainage = earned less retainage; earned less retainage
     − previous certificates = current payment due; this-period lines sum to the printed totals;
     retainage this period sums to its printed total.
   - Lien waiver: if attached, its amount equals the current payment due.
   - Grounding: the extracted invoice number, reference (if any) and total must appear in the PDF
     text. A value that isn't in the text was not read from the document, so report an issue.
   Any issue means the later pipeline must hold the document (OTHER) with the issue as the reason;
   extraction itself never drops a document.

5. Cache
   - Save each result to the cache dir from settings.yaml, keyed by file SHA-256 + model +
     prompt hash. If a matching entry exists, reuse it without calling the API. Keep it simple;
     cost features come later.

6. Logging
   - One execution-log event per document: file, model, prompt hash, cache hit or not, attempts,
     input/output tokens, duration, issues.

7. Command for running it by hand
   - `ap-extract --inbox <folder>` extracts every PDF in the folder and writes the JSON results
     to an output folder (from settings.yaml). It needs ANTHROPIC_API_KEY.

Tests (tests/test_extract.py), with no API calls:
- Use a fake client injected into extract_invoice: valid answer → ExtractedInvoice; invalid answer
  → retry with the error → success; invalid twice → None with an issue.
- Arithmetic, pay-app and grounding checks each have a passing and a failing case.
- Cache hit skips the client; a changed prompt hash misses.

Live run (do this once, with the API key):
- Run ap-extract on Batch 01 and Batch 02 (20 invoices). Save the results as committed fixtures
  in tests/fixtures/extracted/, so later tasks can test end to end without calling the API.
- Check these by eye and fix the prompt until they're right:
  0003 waiver attached, conditional, $133,650 through 09/30/2026 · 0004 reference null ·
  0006 payment-instruction change with bank ending 9930 and remit address 9 Commerce Ct ·
  0008 one line (wrapped "chemicals" joined) · 0009 a pay-app line referencing Change Order 2,
  no lien waiver · 0010 four lines, tax 523.60 · 0011 credit, total −2160.00, original
  PBS-603977 · 0012 reference null · 0013 waiver not attached ("to follow") · 0014 bill-to
  "Hillpointe, LLC" · 0015 invoice no "INV-20417" · 0017 stamp REPRINT · 0018 REVISED,
  replaces HPA-31877, reference PO241088-022 · 0020 stamp PAST DUE.
- Report how many documents had issues, token use per document, and total cost.

Done when: pytest passes, all 20 fixtures exist and pass the checks above. Update README.md
(how extraction works, ap-extract, the input mode, where results and cache live), add
assumptions under "Extraction (Task 5)" in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry that
includes the prompt iterations, and commit following the commit rules in CLAUDE.md. Don't merge.
```

## Follow-up 1 (2026-11-28 00:35 UTC)

```text
I dicarded the .env.example change. Merge this branch to main and delete the 05 branch.
```

**Claude's reply, in one line:** Merged task-05-extraction into main (f92da2b) and deleted the branch; nothing pushed.
