# Hillpointe Accounts Payable Automation

A command-line tool that reads vendor invoice PDFs, matches them to POs and subcontracts,
applies the Hillpointe AP policy, catches duplicates, and writes:

- a Sage Intacct bill import file,
- an Entrata handoff list for stabilized communities,
- an exception log for documents that must not be entered,
- the required approvers of every bill entered.

See [Output files](#output-files) for each file.

It is rerunnable: a bill is never entered twice.

> Status: **Task 11**: the full pipeline. `ap-run --inbox FOLDER` processes one inbox into
> a run folder (Intacct import, Entrata handoff, exception log, approvals, manifest,
> execution log) and then updates the ledger. `ap-runs` lists past runs, `ap-reset-state
> --confirm` resets the ledger, `ap-extract` only extracts. See
> [Running the pipeline](#running-the-pipeline).

## Setup

Requires Python 3.11+ (developed on 3.12; on macOS: `brew install python@3.12`).

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"     # or `pip install -e .` without the dev tools (pyflakes)
cp .env.example .env        # then set ANTHROPIC_API_KEY=... (only needed for invoice extraction)
```

Set up before Task 6? Run `pip install -e ".[dev]"` again: matching added `rapidfuzz`.

Check it:

```bash
pytest          # run the tests (they never call the LLM)
ap-runs         # loads and validates the config, lists past runs
ap-run --inbox input_batches/Invoice_Batch_01 --offline   # a run from the extraction cache only
python -m pyflakes src tests   # lint: unused imports and names (dev extra)
```

## Commands

Run from the project root, or pass `--settings` and `--rules` explicitly (every command takes
them; defaults `config/settings.yaml` and `config/rules.yaml`).

```bash
ap-run --inbox FOLDER [--label NAME] [--offline] [--settings PATH] [--rules PATH]
ap-reset-state [--confirm] [--settings PATH] [--rules PATH]
ap-runs [--settings PATH] [--rules PATH]
ap-extract --inbox FOLDER [--settings PATH] [--rules PATH]
```

| Command / option | Meaning |
|---|---|
| `ap-run --inbox FOLDER` | Process every invoice PDF in `FOLDER` into a new run folder, then update the ledger (see [Running the pipeline](#running-the-pipeline)) |
| `--label NAME` | Part of the run folder name (`<UTC time>_<label>`); default the inbox folder name. Letters, digits, `-`, `_` (`outputs.run_label_pattern`) |
| `--offline` | Use cached extractions only. A document with no cache entry is held OTHER ("not extracted: offline run") instead of calling the API. No API key needed |
| `ap-reset-state --confirm` | Rename the ledger to a backup (`state/ledger.<UTC time>.bak.json`) so the next run starts from the bill history only. Without `--confirm` it refuses and explains. Never touches the extraction cache, input files or run folders |
| `ap-runs` | List past runs from their manifests: start time, run id, label, status, Intacct bills, Entrata documents, held, duplicates, inbox |
| `ap-extract --inbox FOLDER` | Extraction only (below); writes JSON results, decides nothing |

Exit codes: `0` the command completed. Holds are normal results, so a run that holds every
document still exits `0`. `1` the run stopped (reference data, PO index or ledger could not
be used, output validation failed, the run folder already exists), or `ap-reset-state` was
refused. `2` configuration error (the message names the bad key), a bad label or inbox.

`ANTHROPIC_API_KEY` is needed only when a document is not in the extraction cache. A run
without the key still uses the cache; a document that would need the API is held OTHER
("not extracted: ANTHROPIC_API_KEY not set") and the run goes on, as with `--offline`.

`ap-extract` extracts every invoice PDF in `FOLDER` with the LLM (see [Invoice extraction](#invoice-extraction))
and writes one JSON result per PDF to `outputs.extract_dir/<folder name>/` (`runs/extracted/...`,
git-ignored), with the execution log next to them. It prints one line per document (issues,
attempts or cache, tokens, time) and a summary. It needs `ANTHROPIC_API_KEY` (exit code `2`
without it). Documents with issues are still written: extraction never drops a document.

## Project layout

```
config/
  settings.yaml        locations: inputs, sheet names, outputs, LLM, logging
  rules.yaml           AP policy values (tolerances, approvals, exception codes, ...)
src/ap_automation/
  config.py            loads + validates all config (the only place config is read)
  log.py               JSON Lines execution logger
  models/              shared pydantic data models (data only, no logic)
  cli.py               `ap-run`, `ap-reset-state`, `ap-runs`, `ap-extract` (thin layer: parse, call, print)
  core/                pipeline steps, one module per step
    reference.py       master data + bill history workbooks -> ReferenceData (Task 3)
    po_index.py        PO / subcontract / service agreement PDFs -> PO index (Task 4)
    extract.py         invoice PDF -> ExtractedInvoice with the LLM, checks, cache (Task 5)
    match.py           ExtractedInvoice -> MatchResult: vendor, PO, project, entity, lines (Task 6)
    prior_billings.py  the PriorBillings interface and the history-only version (Task 7)
    rules.py           every policy check -> CheckResults, and their summary (Task 7)
    dedupe.py          duplicate check + PriorDocuments: history, ledger, this run (Task 8)
    ledger.py          the ledger file: load, atomic append, reset with backup, records (Task 8)
    coding.py          a document that passed every check -> Intacct bill lines or Entrata rows (Task 9)
    approvals.py       required approvers per the approval matrix, and why (Task 9)
    outputs.py         Decisions -> the deliverable files in the run folder (Task 10)
    pipeline.py        one inbox -> run folder, manifest and ledger records; past runs (Task 11)
  prompts/             LLM prompts, read at run time (extract_invoice.md, extract_invoice_retry.md)
tests/                 pytest suite
  fixtures/extracted/  one live extraction result per Batch 01 / 02 invoice (Task 5)
ground_truth/          source of truth, read only: brief, policy, master data, POs, history
input_batches/         invoice PDFs to process, one folder per batch, read only
reference/ state/ cache/ runs/   generated at run time, git-ignored
```

`tests/pdf_render.py` is a test helper: it re-renders a real contract PDF with one edit
(a total, a vendor ID) at the original word positions, so tests can feed changed documents
through the real parser without touching `ground_truth/`.

## Data models

All pipeline steps share the models in `src/ap_automation/models/`
(`from ap_automation.models import ...`). They describe data only: no file reading, no LLM
calls, no rules.

| Model | What it is | Filled by |
|---|---|---|
| `Entity`, `Project`, `Department`, `IntacctGLAccount`, `EntrataGLAccount`, `CostCode`, `CostType`, `Vendor`, `Period`, `AllocationShare` | One row of a master data tab | Task 3 reference loader |
| `HistoryBill` | One row of the bill history | Task 3 reference loader |
| `ReferenceData` | All of the above, keyed by ID | Task 3 reference loader |
| `PurchaseDoc` (+ `PurchaseDocLine`, `ChangeOrder`) | A PO, subcontract or service agreement | Task 4 PO index |
| `PurchaseDocIndex` (+ `PurchaseDocIndexEntry`) | The saved PO index: one entry per contracts-folder file | Task 4 PO index |
| `ExtractedInvoice` (+ vendor, line and pay-app parts) | What the LLM read from one PDF; the LLM output schema is derived from its JSON Schema | Task 5 extraction |
| `MatchResult` (+ `LineMatch`, `MatchIssue`) | Vendor, purchase doc, project, category, entity, bill-to, line mapping, and the issues found | Task 6 matching |
| `CheckResult` | Outcome of one rule check (HOLD or INFO, with the reason) | Task 7 rules, Task 8 dedupe |
| `BillLine` | One Sage Intacct import row (template columns in snake_case, same order) | Task 9 coding |
| `EntrataRow` | One Entrata handoff row | Task 9 coding |
| `Decision` | ENTERED or HELD for one document, with checks, routes, approvers (and the basis of any additional one), doc type and rows | Task 11 pipeline |
| `LedgerRecord` (+ `LedgerBilling`), `Ledger` | The persistent record of processed documents, and what each billed against | Task 8 ledger (appended by Task 11) |

Conventions:

- Money is `Decimal` in whole cents. Strings and ints are accepted, floats are rejected. In
  JSON, money is a string with 2 decimals (`"146000.00"`). Credits and retainage are negative.
- `*_pct` fields are percentages as printed (`10` = 10%); `fraction` fields are 0 to 1.
- Dates are `datetime.date`. Missing values are `None`, never `""`.
- Models are immutable and reject unknown fields.
- Exception codes, routes, GL accounts, entity IDs and approver titles are plain strings from
  config or the workbook. `CheckResult.exception_key` is the purpose key from `rules.yaml`
  (e.g. `duplicate`), not the code.

## Reference data loader

`ap_automation.core.reference.load_reference(config, logger)` reads two workbooks and returns
a `ReferenceLoad`: `.data` is the `ReferenceData` model, `.warnings` is what the loader
noticed but did not stop for.

| Workbook (`settings.yaml`) | Sheets read | Into |
|---|---|---|
| `inputs.master_data` | Entities, Projects, Departments, GL_Intacct, GL_Entrata, Cost_Codes, Cost_Types, Vendors, Allocation_Table, Periods | `ReferenceData` dicts keyed by ID, `allocation`, `periods` |
| `inputs.history` | Bill_History | `ReferenceData.history` |

**Column mapping.** Columns are found by header text, never by position. The mapping from
model field to header is in `settings.yaml` under `inputs.master_data.columns.<sheet>` and
`inputs.history.columns.bill_history`. Header matching ignores case and extra spaces. If a
column is renamed in the workbook, change its header there:

```yaml
inputs:
  master_data:
    columns:
      vendors:
        phone: Phone of Record      # <- the header text in the workbook
        email: null                 # null = the workbook has no such column
```

A missing sheet or column stops the load and names the sheet, the header and the settings
key. `inputs.workbook_format` says how values are written: text date formats, Y/N values,
not-applicable markers (`N/A`), the list separator for "Allowed Cost Types", the Allocation
Total row label, and the Periods label format.

**How cells are read.**
- IDs (cost codes, project, vendor and GL numbers, bank last 4, invoice numbers) stay text.
  A number in an ID cell is written without `.0`. A zero-padded number format (`00000`)
  restores the leading zeros. If a numeric history ID then does not match the master data,
  the load stops, because the leading zeros were probably lost.
- Money goes cell value → `Decimal` → `rules.yaml rounding` (quantum and mode). No float is
  kept. A value with fractions of a cent is rounded and reported as a warning.
- A COI of `N/A` becomes `coi_expiration = None` and `coi_note = "N/A"` (not applicable). A
  blank COI is missing. Other text (e.g. "pending") is kept in `coi_note` and reported as a
  warning. `coi_status(vendor, fmt)` returns `date`, `not_applicable`, `unreadable` or
  `missing`.
- A bad optional cell on one vendor (COI text, a Y/N cell reading "maybe", a 3-digit bank
  last 4) does not stop the load. The field is left unknown and a `vendor_data_unreadable`
  warning names the vendor, so only that vendor's documents are held later.
- The table ends at its first blank row or its Total row. Rows below it must be single-cell
  notes (the history footnotes, the allocation note). They are skipped and logged. Other
  data below the table stops the load rather than being dropped.

**Checks at load time.**

| Stops the load | Warning (loaded, reported) |
|---|---|
| Allocation shares (Total row excluded) do not sum to 1, or name an unknown entity | A project's AP System disagrees with the system its status maps to in `rules.yaml` |
| `rules.yaml gl.forbidden_accounts` differ from the GL_Intacct accounts whose usage notes contain `gl.forbidden_note_marker` | Vendor status is not `vendors.active_status` (kept, excluded from `active_vendors`) |
| A project's owner or posting entity is not on Entities | A cost code allows an unknown cost type; a vendor default GL or owner dept is unknown |
| A cost type's COGS account is not on GL_Intacct | The Allocation Total row disagrees with the shares |
| A `rules.yaml` entity, department or GL is not in the master data | Not exactly one open period |
| Duplicate IDs; a missing required vendor field; an unreadable cell outside the Vendors tab; a numeric history ID that matches nothing | A text history ID that is not in the master data; an unreadable optional vendor cell (field left unknown) |

One execution-log event (`step: reference_load`) is written per workbook, with rows loaded
and skipped per sheet, the skipped rows and the warnings. The result is `OK`, `WARN` or `ERROR`.

**Lookups** are pure functions in `core/reference.py` that take the `ReferenceData`:
`vendor`, `active_vendors`, `all_vendors`, `is_active_vendor`, `coi_status`, `coi_not_applicable`,
`project`, `entity`, `department`, `project_system_conflict`, `category_for_status`,
`allowed_cost_types`, `is_cost_type_allowed`, `cogs_account`, `gl_account` (includes ranges
such as `25000-25120`), `is_gl_known`, `is_gl_forbidden`, `is_gl_valid`,
`is_entrata_gl_valid`, `period_for`, `period_status`, `current_open_period`,
`first_day_of_open_period`, `history_for_vendor`, `history_for_reference`.

## PO and contract index

`ap_automation.core.po_index.sync_po_index(config, reference, logger)` reads every purchase
order, subcontract excerpt and service agreement in `inputs.contracts_dir` into a
`PurchaseDoc` and keeps them in one JSON file, the **PO index**. Matching (Task 6) and the
rules (Task 7) read POs from the index, not from the PDFs. No LLM is used. The documents
are Hillpointe's own fixed templates, read with `pdfplumber` text and word positions.

**Where it lives.** `outputs.reference_dir / outputs.po_index_file`
(`reference/po_index.json`, git-ignored). It is derived data: delete it and the next sync
rebuilds it from the folder. Only the inactive history is lost.

**When it rebuilds.** The sync runs at the start of every pipeline run and compares each
file's SHA-256 with the saved entry:

| File | What happens |
|---|---|
| new | parsed, validated, added |
| changed (SHA-256 differs) | parsed again, validated, replaces the entry |
| unchanged | saved entry reused, **not** parsed again, but validated again against the current master data. If it now fails (e.g. its vendor became Inactive), the entry is kept and marked inactive with the reason, and it becomes active again once it passes |
| removed | entry kept, marked `active: false` with `deactivated_at` and `inactive_reason`, so past decisions stay explainable |
| parsed but fails validation (new, changed, unchanged or in a rebuild) | stored as an **inactive** entry with the failure as `inactive_reason`, plus a warning |
| parse fails after the document number was read | inactive entry holding only the number and type, with `parse_error`, plus a warning. Parsed again on every sync |
| parse fails before the number is known (not a PDF, no template title) | no entry, file-level warning in the result and the log |
| two files with the same document number | neither is indexed, one warning naming both files. An earlier entry for either file is kept, inactive |
| lock file (`~$`), hidden file, non-PDF | skipped (`inputs.ignore_file_prefixes`, `inputs.contract_glob`), listed as `skipped` in the log |

If the parser (`PARSER_VERSION`) or `inputs.contract_layout` changes, every file is parsed
again on the next sync. The file is written atomically (temp file, then rename), and only
when something changed. A corrupt index file stops the run and says to delete it.
`sync_po_index` returns `added / updated / unchanged / deactivated / failed` file lists
(`.counts`) and `warnings`, and writes one execution-log event (`step: po_index_sync`).
`failed` lists every file in the folder that is not active. Rebuilding the index from
scratch gives the same entries as the incremental sync, apart from the timestamps and the
history of removed files.

**What is parsed.**

| Template | Fields |
|---|---|
| PURCHASE ORDER | number, date, vendor + vendor ID, project ID + name, description, status, lines (line no, description, cost code, cost type, pricing as printed, unit rate + unit when the pricing states one, amount), PO total |
| SUBCONTRACT EXCERPT | number, effective date, subcontractor + vendor ID, project, scope, cost code / type (one line), original contract, retainage % (clause 5.2), lien waiver required + clause text (5.3), change order log (id, description, status as printed, executed flag, date, amount, italic note), revised contract |
| SERVICE AGREEMENT | number, owner as printed, property (project) ID, vendor + ID, term start / end, scope, monthly fee, fee components from the scope as lines without cost codes |

Wrapped text (descriptions, pricing, change-order status) is joined into the row above. A
line printed in italic under a change order is its `note`. Continuation lines never create
rows.

**Validation.** A document is active only if all of these hold:
PO lines sum to the PO total. For a subcontract, original contract + executed change orders
= revised contract, and every change order status is recognised as executed or not. Service
agreement fee components (if listed) sum to the monthly fee. The vendor ID exists, is active,
and its name matches the document (case, punctuation and `inputs.name_equivalents` such as
`&` = `and` ignored). The project ID is on the Projects tab. Each line's cost code exists and
allows its cost type. The document number is unique in the folder (if two files share one,
neither is indexed). These are only warnings: the project inside the document number
(`project_in_doc_no`, e.g. `PO2410315-xxx`) disagrees with the project field, the project
name differs from the Projects tab, or a subcontract's retainage or lien waiver clause was
not found.

**Lookups.** `get_purchase_doc(index, doc_no)` is an exact match ignoring case and
surrounding spaces. It returns the index **entry**, active or not, so the caller can see
whether the document may be used: `entry.active` is False for a removed, invalid or
unparseable document, and `entry.inactive_reason` says why (e.g. "vendor V1002 is Inactive
in the vendor master"). Matching then holds the invoice with that reason instead of "PO not
found". An active entry wins over inactive ones. `None` means no file with that number
could be read.

**Inactive entries explain holds only.** Their lines and amounts must never be used for
coding or PO balance checks. `usable_purchase_doc(entry)` is the only way to an entry's
document: it raises `InactivePurchaseDocError` (with the reason) for an inactive entry.
`active_purchase_docs(index)` lists every matchable document and leaves inactive ones out.
A test fails if any module outside `core/po_index.py` and `models/purchase.py` reads
`entry.doc` directly. Pulling `SC2410315-03` out of
"Subcontract SC2410315-03" belongs to matching (Task 6).

**Template layout is config.** Titles, field labels, table headers, end-of-table labels,
clause numbers and the label and note fonts are in `settings.yaml inputs.contract_layout`. If
a template prints "PO No." instead of "PO Number", change
`contract_layout.purchase_order.fields.doc_no`.

To build or refresh the index by hand:

```bash
python -c "from ap_automation.config import load_config; \
from ap_automation.core.reference import load_reference; \
from ap_automation.core.po_index import sync_po_index; \
c = load_config('config/settings.yaml', 'config/rules.yaml'); \
print(sync_po_index(c, load_reference(c).data).counts)"
```

## Invoice extraction

`ap_automation.core.extract.extract_invoice(path, config, client, logger=...)` turns one
invoice PDF into an `ExtractionResult`: the `ExtractedInvoice` (or `None`), a list of
`issues`, `attempts`, token `usage`, `model` / `served_model`, `prompt_hash`, `input_mode`,
`cache_hit` and `duration_ms`. It is the only module that calls the LLM, and the LLM only
reads: it copies what is printed and decides nothing (no matching, rules or coding).
`extract_folder` does a whole inbox; `make_client(config)` builds the Anthropic client.

**Steps.**

1. **Text.** pdfplumber reads every page (lien waiver pages too) with the layout kept.
   Characters drawn at an angle (the REPRINT and PAST DUE stamps) would otherwise land
   inside other words ("SubtotTal"), so they are taken out of the page body and listed
   after the page under `--- Rotated text on page N (stamps, watermarks) ---`.
2. **Cache.** Results are saved in `outputs.cache_dir` (`cache/`, git-ignored), keyed by the
   file's SHA-256 + model + prompt hash + input mode + output schema. A matching entry is
   reused without calling the API. Its checks are run again, since checks are code. Change
   the prompt, model, mode or schema and the next run asks the model again. Only results
   with an invoice are cached; failures are retried on the next run. Delete `cache/` to
   start over.
3. **LLM.** The system prompt is `llm.prompt_file`. The user turn is the text
   (`llm.input_mode: text`, default) or the PDF as a base64 document block (`pdf`). The
   answer is constrained to the output schema (structured outputs, `output_config.format`)
   and validated with pydantic; `source_file` / `source_sha256` are added in code. An
   invalid answer (not JSON, fails validation, cut off at `max_tokens`) is asked again up to
   `llm.schema_retries` times with the errors and the previous answer
   (`llm.retry_prompt_file`). API errors (429, 5xx, connection) are retried by the SDK with
   exponential backoff, `llm.api_max_retries` times, each request limited to
   `llm.timeout_seconds`. The server-side refusal fallback (`llm.fallbacks`) is off
   (`null`): every document is answered by `llm.model` only, and a refusal is an
   `llm_error`. With `fallbacks: default` a declined request is rerun on a fallback model
   and `served_model` records it. The fixtures were all served by `llm.model`.
4. **Checks** (issues, not decisions):

   | Kind | Check |
   |---|---|
   | `missing` | invoice number and total read; an invoice or credit has lines, each with an amount |
   | `arithmetic` | line amounts sum to the subtotal; subtotal (or line sum) + tax = total |
   | `pay_app` | 1 + 2 = 3; completed to date − retainage = earned less retainage; earned − previous certificates = current payment due; this-period lines and their retainage sum to the printed totals; bill total = current payment due |
   | `lien_waiver` | an attached waiver's amount equals the current payment due |
   | `grounding` | invoice number, customer reference, replaced and original invoice numbers appear in the PDF text (spaces ignored, case kept); the total, sign included, is an amount printed in the text |

   Failures before an answer exists are `unreadable` (PDF text cannot be read, or no text
   layer in text mode), `llm_error` (API error after retries, or a refusal) and
   `invalid_answer` (no valid answer after the retries). **Any issue means the pipeline
   holds the document with OTHER and the issue as the reason.** `result.ok` is true when
   there is an invoice and no issue.
5. **Log.** One execution-log event per document (`step: extraction`, result `OK`, `WARN`
   with issues, or `ERROR` without an invoice): file, SHA-256, model, served model, prompt
   hash, input mode, cache hit, attempts, input / output / cache tokens, duration, issues.

**The output schema.** It is derived from `ExtractedInvoice.model_json_schema()` by
`llm_schema()`. Strict structured outputs compile the schema into a grammar, and the API
rejects ExtractedInvoice's schema as is, because every field is nullable. So text, amounts,
numbers and dates are sent as strings where `""` means "not shown", booleans as
`"true" / "false" / ""`, and only `pay_app` stays nullable. The models turn `""` into `None`,
so the validated `ExtractedInvoice` is the same (ASSUMPTIONS #58). A test keeps the number
of nullable fields at one.

**Settings (`settings.yaml llm`).** `model`, `max_tokens`, `effort`, `input_mode`
(`text | pdf`), `timeout_seconds`, `api_max_retries`, `schema_retries`, `fallbacks`
(`null` = off, the default; `default` = on) with `fallback_beta`, `prompt_file`, `retry_prompt_file`.
Outputs: `outputs.cache_dir`, `outputs.extract_dir`.

**Prompt.** `src/ap_automation/prompts/extract_invoice.md` is read at run time, never
inlined. `prompt_hash` is the SHA-256 over both prompt files; it is logged and is part of
the cache key. Editing the prompt therefore re-extracts on the next run, and the fixture
test fails until the fixtures are regenerated.

**Fixtures.** `tests/fixtures/extracted/` holds the live result for each of the 20 invoices
in Batch 01 and 02 (ExtractionResult JSON, `APINBOX_00NN.json`), so later tasks can test end
to end without the API. To regenerate them after a prompt change:

```bash
rm -rf cache runs/extracted
ap-extract --inbox input_batches/Invoice_Batch_01
ap-extract --inbox input_batches/Invoice_Batch_02_Rerun
cp runs/extracted/*/APINBOX_*.json tests/fixtures/extracted/
pytest tests/test_extract_fixtures.py
```

APINBOX_0019 has the same bytes as 0003, so it comes from the cache (`cache_hit: true`,
no tokens) with its own file name.

## Matching

`ap_automation.core.match.match_invoice(invoice, reference, po_index, config, logger=None)`
ties one `ExtractedInvoice` to the vendor master, the PO index and the master data and
returns a `MatchResult`. `match_all` does a list. No LLM: everything is deterministic
Python. Matching reports what it found and what is wrong as **issues**. Turning issues into
exception codes, holds and routes is the rules step (Task 7). A value that cannot be
determined is `None`, with an issue saying why. Nothing is guessed.

| Step | How | Issues |
|---|---|---|
| Reference | Purchase document numbers are pulled out of `reference_raw` with `matching.reference.purchase_doc_patterns` ("Subcontract SC2410315-03" → SC2410315-03, "PO 2410315-008" → PO2410315-008) and looked up with `get_purchase_doc`. Only an active entry is used, through `usable_purchase_doc`. A reference with no such number (LedgerLoop's "Order Form OF-2024-0332") is kept as `reference_no` | `no_reference`, `reference_not_found`, `reference_inactive` (with the index's `inactive_reason`), `reference_ambiguous` (two numbers), `reference_not_purchase_doc` (a non-indexed reference where the category needs a purchase document, or the category is unknown) |
| Vendor | With a purchase document: its vendor ID, confirmed by the printed name. Without one: the name against the vendor master, equal after normalizing (case, punctuation, `&` = `and`, `matching.legal_suffixes`), then rapidfuzz with `matching.vendor_name.threshold` and `margin` over the next vendor. Inactive vendors are never chosen. `vendor_match_method` is `purchase_doc`, `exact_name`, `normalized_name` or `fuzzy`, with `vendor_match_score` | `vendor_not_found`, `vendor_ambiguous`, `vendor_inactive` (e.g. V1092, with its "Merged into V1002" note), `vendor_mismatch` (the name clearly matches another vendor than the PO's), `vendor_unconfirmed` |
| Project, category, entity | The project comes only from the purchase document, never from the ship-to or bill-to text. The category comes from the project status (`rules.yaml categories`). Construction posts to `categories.construction.entity` / `department` (HPC / OPS). Stabilized posts to the project's owner entity, in Entrata. With no purchase document the document is corporate only if all `categories.corporate.vendor_fields` are filled for the vendor (LedgerLoop: Owner Dept IT, Default GL 66025): entity HCM, department = the vendor's Owner Dept | `project_unconfirmed`, `project_system_conflict` |
| Bill-to | Valid when the bill-to name or its c/o name (`matching.care_of_markers`) is a legal entity on the Entities tab, legal suffixes ignored. A valid bill-to that differs from the posting entity is `bill_to_corrected_from` (0014 "Hillpointe, LLC" → HLLC, posted to HPC: an INFO note for Task 7) | `bill_to_invalid` (0004 "Hillpointe Development"), `bill_to_missing` |
| Lines | A one-line PO or subcontract takes every line. On a multi-line PO or a service agreement with fee components, each invoice line is matched by word overlap: words that appear on every PO line do not count, so "Delivery and pickup, telehandler" goes to the telehandler line (`matching.invoice_lines` threshold and margin). A service agreement without components maps the whole invoice to the agreement. Pay application lines that name a change order are linked to it in the subcontract's log (`LineMatch.change_order_id`). Tax is not a line here | `line_unmapped`, `change_order_not_in_log` |
| Likely PO | Only with no usable purchase document and no category: the vendor's active documents are scored by unit rate, project text and cost code fit (`matching.likely_purchase_doc`). A clear winner is `likely_purchase_doc_no`, with the reason, for the exception log. It is never used for the project, lines or coding | none |

Every issue is a `MatchIssue` with a `kind` (the fixed list `MatchIssueKind` in
`models/types.py`) and a plain-English `message` with the values involved, e.g.
`line_unmapped: invoice line 2 'Delivery and pickup' cannot be tied to one line of
PO2410315-014 (scores: line 1 0, line 2 0; needs 60 and 30 ahead)`.
`MatchResult.issue_kinds` lists the kinds. Each `LineMatch.basis` says why the line went
where it did. With a logger, one execution-log event per document (`step: matching`,
result `OK` or `WARN` with issues) holds the whole match result and the issue kinds.

On Batch 01 and 02, 18 of 20 documents match with no issue. 0004 has `no_reference`,
`vendor_not_found`, `project_unconfirmed` and `bill_to_invalid`. 0012 has `no_reference`
and `project_unconfirmed`, with the suggestion PO241088-022 ($38.40 per ton, against
$41.10 on PO2410315-019). 0014 has no issue and `bill_to_corrected_from: HLLC`. 0009's
"Change Order 2" line is linked to CO2, which is pending; Task 7 checks that.

## Rule checks

`ap_automation.core.rules.run_checks(extraction, match, reference, po_index, prior, config,
logger=None)` applies the AP policy to one matched document and returns a `CheckResult` for
every check, so the exception log can give every reason, not just the first. A failed
check is `HOLD` (not entered) or `INFO` (entered and noted), with the exception purpose key
from `rules.yaml exception_codes` and a plain-English reason with the numbers. No LLM. A
check whose input is missing holds; it never assumes. Duplicates (DUP) are Task 8, coding
and posting dates Task 9, the decision Task 11.

| Check | Policy | Holds with | Settings |
|---|---|---|---|
| `extraction` | §1 | OTHER, one per extraction issue | (Task 5 issues) |
| `document_type` | §11 | OTHER: not a bill, pay application or credit memo (then nothing else runs) | |
| `matching` | §2 §6 §8 | per issue kind: NEWVEND, NOPO, UNAPPCO, OTHER (one result per exception) | `rules.yaml match_issue_exceptions` |
| `bill_to_correction` | §2 | INFO "addressed to X, posted to Y per <PO, subcontract or service agreement>"; OTHER when none identifies the project | |
| `payment_details` | §8 | BANKCHG: payment-instruction request; remit address (or letterhead), phone or bank last 4 differs; bank last 4 unknown on file. Never email | `rules.yaml bank_change.compare`, `settings.yaml payment_details` |
| `over_po` | §6 | OVERPO: PO total − billed (history, ledger, this run, credits included) − this invoice is over by more than the tolerance. POs only; credits never | `rules.yaml po_matching.over_po_tolerance` |
| `change_order_lines` | §5 | UNAPPCO: a line bills a change order that is not executed | |
| `contract_sum` | §5 | UNAPPCO: net change by COs / contract sum to date ≠ executed COs / revised contract | |
| `lien_waiver` | §5 | LIEN: required (vendor flag, unknown flag, or contract) and missing, not conditional, wrong amount, or ends before the period | `rules.yaml lien_waiver` |
| `insurance` | §5 | COI: expired before the bill date, blank or unreadable. N/A passes | `rules.yaml coi.applies_to` (`all` / `pay_applications`) |
| `pay_app_history` | §5 | OTHER: previous certificates ≠ earlier bills; retainage % or original contract ≠ subcontract | |
| `service_fee` | §6 | OTHER: total ≠ monthly fee, or a fee component billed wrong | `rules.yaml po_matching.service_agreement_fee_tolerance` |
| `bill_date_period` | §7 | OTHER: Future period (per `future_dated_action`), or no period on the Periods tab | `rules.yaml periods` |
| `vendor_coding_data` | §7 | OTHER: a vendor field coding needs is blank (terms) | `rules.yaml vendors.coding_fields` |
| `credit_original_number` | §9 | OTHER: a credit memo that does not name the original invoice | |
| `credit_original` | §9 | INFO "original invoice not found" (a printed number not in the history; still entered) | |

**Matching issues.** `match_issue_exceptions.default` maps every Task 6 issue kind to an
exception key. `by_category` overrides it for the known category, or the *likely* one when
there is no PO (the vendor's POs and history, then the bill-to entity; ASSUMPTIONS #80).
It is used for routing only. `unknown_category` covers documents where neither is known.
So 0012 (no PO, Harbor Point's POs are all construction) is NOPO to the Project Manager,
with the likely PO PO241088-022 in the reason. A stabilized invoice without its service
agreement is OTHER to the AP Manager. A new vendor with no PO (0004) is NEWVEND + OTHER.

**Prior billings.** Checks read earlier bills through the `PriorBillings` protocol in
`core/prior_billings.py`: `billed_against(doc_no)`, `bills_against(doc_no)` and
`bills_for(vendor_id, doc_no=None)`. `HistoryBillings.from_reference(ref)` is the bill
history; `.plus(from_invoice(invoice, match))` adds a bill entered earlier in the run
(0001 after the 0011 credit: over the PO by $1,392.07 instead of $3,552.07). The pipeline
uses Task 8's `PriorDocuments` instead, which adds the ledger behind the same interface
(see [Duplicates and the ledger](#duplicates-and-the-ledger)).

**Summary.** `summarize(checks, config.rules)` returns a `CheckSummary`: `held`, the
exception keys, codes and routes in `rules.yaml route_priority` order, the primary route,
the INFO notes, and a confidence with its reason. Confidence is `low` when an extraction
issue holds the document. It is `medium` for a judgment call: a future-dated hold, a fuzzy
vendor match, a suggested PO, or an inferred category. Otherwise it is `high`.

With a logger, one execution-log event per document (`step: rules`, result `OK` or `WARN`)
holds every check result and the summary.

On Batch 01 and 02 with the history only: 0001 OVERPO ($3,552.07 over), 0004 NEWVEND +
OTHER, 0006 BANKCHG, 0009 UNAPPCO + LIEN, 0012 NOPO, 0013 LIEN + COI, 0014 INFO only. The
other 13 pass every check here. Duplicates, resends and revisions among them are Task 8's
check.

## Duplicates and the ledger

The tool remembers every document it has processed, so a bill is never entered twice
(Policy §10), even across runs, and the OVERPO and pay application checks see every bill
already entered.

**The ledger.** `outputs.state_dir / outputs.ledger_file` (`state/ledger.json`,
git-ignored): one `LedgerRecord` per processed document, oldest first. A record holds the
vendor ID and printed name, the invoice number as printed and its key, doc type, bill
total, status `ENTERED` or `HELD` with the exception keys and codes, run ID, supdoc ID,
source file and SHA-256, `recorded_at`, and what it billed: the purchase document(s) with
the net amount per document, and for a pay application the gross work this period and the
retainage withheld (gross + retainage = bill total).

- **Append-only.** Records are never edited or removed. A status change is a new record. A
  key counts as entered when any of its records is `ENTERED`, so a later `HELD` record
  (e.g. the DUP hold of a resend) never undoes an entry.
- **Atomic.** `append_records(path, records)` writes a temp file in the same folder, then
  renames it over the ledger. A crash leaves the old ledger or the new one.
- **Missing** means empty (first run). **Unreadable** stops the run: it is never replaced
  silently.
- **Who writes it.** The pipeline (Task 11), after the run's outputs are saved, with
  `make_record(...)` for every document. Task 8 provides the functions only.

**Reset.** `reset_ledger(path, outputs)` renames the ledger to
`outputs.ledger_backup_name` in the same folder (`ledger.<UTC timestamp>.bak.json`) and
never deletes or overwrites a backup. The next run then starts from the bill history
only. From the command line: `ap-reset-state --confirm`.

To undo a reset, rename the backup back to `ledger.json`.

**The invoice number key.** Upper case, separators removed and generic prefixes dropped
from the start (`rules.yaml duplicates.invoice_number`): `INV-20417`, `inv 20417` and
`20417` are all `20417`; `PBS-604418` is `PBS604418`. A prefix is dropped only when a
separator or a digit follows it (`NOVA-12` keeps its `NO`). The **numeric core** (digits
only, leading zeros dropped: `CSS-088502` → `88502`) is a secondary check. Keys are
recomputed from the printed number with the current rules on every run, so changing the
prefixes also applies to old records.

**Merged vendors.** `rules.yaml vendors.merged_into` maps a retired vendor ID to the one it
was merged into (`V1092: V1002`, from the vendor master note). Bills under the old ID count
as the surviving vendor's. Each retired ID must be on the Vendors tab and not Active, each
surviving ID Active, or the run stops.

**The check.** `check_duplicate(extraction, match, prior, config, logger)` returns one
`CheckResult` (check `duplicate`) and writes one execution-log event (`step: dedupe`) with
the result, the key, the numeric core and the vendor. `prior` is a `PriorDocuments`: the
bill history, every ledger record, and the documents decided earlier in this run
(`prior.plus_run(record)` after each one).

| Earlier document, same vendor (after merges) | Result |
|---|---|
| entered, same invoice number key | HOLD `duplicate` (DUP, AP Manager): "already entered as AP-260917 in Sage Intacct" / "already entered in run R1 from APINBOX_0010" |
| entered, same file (SHA-256), any vendor or number | DUP |
| entered, same numeric core, other key, same amount | DUP |
| entered, same numeric core, other key, other amount | HOLD `other` "possible duplicate of X", confidence medium |
| a revised invoice whose original (`replaces_invoice_no`, else its own number) is entered | DUP "revision of an invoice already entered as X; AP Manager to decide whether an adjustment is needed", with both amounts when they differ |
| a revision whose original was only held, or never seen | not a duplicate: every other check runs |
| only held before | not a duplicate: every check runs again, INFO "previously held in run R1 for NOPO" |
| another vendor with the same number (Live Oak / Copperline 55388) | not a duplicate |
| the same amount with another number (monthly services) | not a duplicate |

A revision is recognised by the `revised` flag or `replaces_invoice_no`, never by the
stamps (REVISED is in the title; REPRINT and PAST DUE are stamps, and a reprint is a
duplicate like any resend). Credits and bills are not compared by numeric core.

**Prior billings.** `PriorDocuments` is also the real `PriorBillings` for the Task 7
checks (`billed_against`, `bills_against`, `bills_for`): entered bills only, from the
history, the ledger and this run, credits included, each bill counted once (the first of
history, ledger, run for a vendor and key). Pay application history compares previous
certificates with bill totals. Pass `prior.for_document(invoice, match)` to `run_checks`:
it leaves out the document's own earlier entry, so a resent bill is held as DUP only, not
also OVERPO against itself.

On the fixtures: run 1 (Batch 01, empty ledger) holds 0007 (AP-260922) and 0015
(`INV-20417` = history `20417`, AP-260917) as DUP; 0014, 0005 and 0008 are not duplicates.
Rerunning Batch 01 after its entries are in the ledger holds every entered document as DUP
from the ledger, and the held ones get their Task 7 holds again plus the "previously held"
note. Batch 02: 0017, 0019 and 0020 are DUP of 0010, 0003 and 0005; 0016 is new; the
REVISED 0018 HPA-31877 is not a duplicate because the original (0012) was only held.

## Coding and approvals

`ap_automation.core.coding.code_document(invoice, match, reference, po_index, config,
logger=None)` turns a document that passed every check into a `CodingResult`:
`bill_lines` (Sage Intacct, construction and corporate) or `entrata_rows` (stabilized),
the `approvers`, the `total` owed (negative for a credit), category and system. No LLM.
**Coding never decides holds.** If a document cannot be coded safely it raises
`CodingError` with a plain-English reason (an unmapped line, totals that do not tie, no
Entrata GL keyword match, unknown vendor terms, a missing approver, a line that fails
validation) and the pipeline (Task 11) holds it as OTHER.

**Header fields** (Policy §7, §9, Field_Guide). BILL_NO is the invoice or credit memo
number as printed; DOC_TYPE is `coding.doc_types.bill`, or `adjustment` for a credit memo.
GL_POSTING_DATE is the bill date when its period is Open, otherwise the first day of the
open period (a Future period only with `periods.future_dated_action: post_to_open`).
TERM_NAME comes from the vendor master, never the invoice; DUE_DATE is the bill date plus
the term's days (`coding.term_days`), and an adjustment is due on its bill date.
REFERENCE_NO is the purchase document number, or the corporate reference (OF-2024-0332).
SUPDOC_ID is the file name without its extension. Dates stay `date` objects;
`format_date` writes them as `coding.date_format` (MM/DD/YYYY).

| Document | Lines |
|---|---|
| construction invoice or credit (§3 §4 §9) | one line per PO line the invoice maps to; invoice lines on the same PO line are summed. ACCT_NO = the cost type's COGS account (Cost_Types tab); LOCATION / DEPARTMENT = `categories.construction` (HPC / OPS); PROJECT_ID, TASK_ID, COST_TYPE_ID from the PO line. A single tax total is split by taxable amount, rounded, the difference on the largest line. Credits are negative, coded like the bill |
| pay application (§5) | gross work this period to the COGS account, and retainage withheld as a negative line to `gl.retainage_account` (20500) with the same project, cost code and cost type. Retainage % × gross, rounded, must equal the printed retainage this period, and gross − retainage the current payment due and the bill total |
| corporate shared software (§2) | vendors whose Vendor Type is in `coding.shared_software_vendor_types`: the subscription split per the Allocation_Table on the vendor's Default GL, the rounding difference on `rounding.allocation_difference_to_entity`; lines naming a `coding.one_time_service_keywords` word 100% to `gl.one_time_services_entity` on `gl.one_time_services_account` |
| other corporate (§2 §3) | one line per invoice line, `categories.corporate.entity`, the vendor's Default GL. DEPARTMENT is the vendor's Owner Dept; PROJECT / TASK / COST_TYPE blank |
| stabilized (§2 §3) | Entrata rows: one per fee component the invoice bills (SA-PGSIM: grounds 6200-0055, pest 6200-0075), else one row (SA-PGATH pool → 6200-0085). The GL is the one entry of `coding.entrata_gl_keywords` whose words appear in the component or agreement scope. Post Month is the first day of the posting period (same rule as Intacct) |

**Text.** DESCRIPTION, LINE_MEMO and the Entrata description come from templates in
`settings.yaml coding.descriptions` (per category and document kind) and
`coding.line_memos` (per kind of line), e.g. `"{vendor_short} Pay App {application_no}
{project_name}"` gives "Gulfline Concrete Pay App 3 Pointe Grand Columbia". A credit memo's
description names the original invoice (`{original_invoice}`). Text over
`coding.max_text_length` (80) is shortened at a word boundary in `{item}`, then
`{project_name}`, then `{vendor_short}`; numbers and identifiers are never cut, and if it
still does not fit coding raises. A placeholder with no value raises too. (A credit that
prints no original invoice is held earlier by the rules check `credit_original_number`;
coding raises for it only as a safety net.)

**Validation before returning.** Lines add up to the amount owed or credited; ACCT_NO is
on GL_Intacct and never forbidden (`gl.forbidden_accounts`); TASK_ID has a COST_TYPE_ID
allowed for that cost code; job cost lines (retainage included) have project, cost code and
cost type, corporate lines none; LOCATION and DEPARTMENT exist; bill lines are positive
(retainage negative), adjustment lines negative; REFERENCE_NO is set for job cost; text fits.
Entrata rows: GL on GL_Entrata, owner entity on Entities, rows add up to the total.

**Approvals** (`core/approvals.py`, §13, `rules.yaml approvals`).
`required_approvers(invoice, match, reference, config, basis)` returns the primary approver
and any additional approver whose threshold the document exceeds (strictly greater):

| Document | Primary | Additional |
|---|---|---|
| credit memo (any category) | AP Manager review | none |
| construction | Projects tab Approver | VP Construction when gross work > 100,000 (pay application: gross before retainage; other bills: total with tax) |
| stabilized | Projects tab Approver (Community Manager) | Regional Property Manager when the invoice > 5,000 |
| corporate | `coding.department_head_format` of the vendor's Owner Dept ("Department head, IT") | CFO when the bill > 25,000 |

A missing approver raises `ApprovalError` (coding turns it into `CodingError`): an approver
is never guessed. On an Entrata row the approvers are joined with `coding.approver_separator`.

`approval_basis(invoice, match, config, basis)` says why each additional approver is
needed, as `settings.yaml coding.approval_basis_format` writes it: "VP Construction: gross
work $148,500.00 exceeds $100,000.00". Coding puts it in `CodingResult.approval_basis`; the
pipeline copies it to `Decision.approval_basis` for approvals.csv.

**Log.** With a logger, one execution-log event per document (`step: coding`): `OK` with
the lines or rows, the formatted dates, the approvers and their basis, or `ERROR` with the
reason.

On the fixtures: 0002 HCM 1,452.90 / HPC 1,271.29 / HPM 908.06 on 66025 and HCM 1,050.00 on
65010; 0003 51000 148,500.00 and 20500 −14,850.00, approvers Project Manager Pointe Grand
Columbia and VP Construction; 0010 5,616.00 and 1,452.60 (tax 416.00 / 107.60); 0011 an
Adjustment of −2,160.00 due on its bill date; 0008 one Entrata row on 6200-0085. 0004 and
0012 cannot be coded (no vendor, no category); they are held earlier anyway.

## Output files

`ap_automation.core.outputs.write_outputs(decisions, run_dir, config, reference,
logger=None)` writes the run's deliverables into the run folder and returns their paths.
It decides nothing: every value comes from the Decisions (Tasks 6-9 and the pipeline). It
only orders rows (by SUPDOC_ID), formats values and validates the import file.

| File (`outputs.files`) | What it is for | Rows | Columns |
|---|---|---|---|
| `intacct_import.csv` | Upload to Sage Intacct as is (AP bill import) | one per bill line of every entered construction or corporate bill; header fields repeated on every line, LINE_NO 1, 2, 3 per bill | the template's Import_Template header row, in order |
| `entrata_handoff.csv` | Property Accounting enters these in Entrata (stabilized communities) | one per Entrata row; a split invoice keeps one row per GL | the template's Entrata_Handoff header row |
| `exception_log.csv` | What a person must act on: every document not entered, and notes on entered ones | `HOLD`: one per held document with every code and reason (route-priority order), primary route, all routes, confidence and why. `INFO`: one per entered document with notes (0014's bill-to correction, "previously held"), code blank | `reports.exception_log_columns` |
| `approvals.csv` | Who must approve each bill entered (Policy §13) | one per entered document: vendor, invoice, doc type, system, category, amount, approvers, basis of any additional approver | `reports.approvals_columns` |
| `ap_import.xlsx` | The import template with Import_Template and Entrata_Handoff filled (same rows); other tabs untouched. Off with `reports.write_filled_template: false` | as the CSVs | as the template |

**Formats.** Dates `coding.date_format` (MM/DD/YYYY). Amounts plain with 2 decimals, no
thousands separator, `-` for negatives (`1271.29`, `-14850.00`). A value not used is
blank. CSVs are `reports.csv_encoding` (UTF-8). Lists in one cell (codes, reasons, routes,
approvers) are joined with `reports.list_separator` (`"; "`); a hold reason is written
`"{code}: {reason}"` (`reports.hold_reason_format`). In the xlsx, amounts and LINE_NO are
numbers (format `reports.xlsx_amount_format`), everything else the CSV text. The vendor
name is the vendor master name, or the name as printed when the vendor is unknown (NEWVEND).

**Validation first.** Intacct rejects the whole file if any row fails, so before anything
is written: every Field_Guide column marked Required is filled
(`inputs.import_template.field_guide`), each bill's lines add up to its amount owed, no
forbidden GL, a row with TASK_ID also has PROJECT_ID, COST_TYPE_ID and REFERENCE_NO
(retainage lines too) and a row with PROJECT_ID has TASK_ID, DESCRIPTION and LINE_MEMO within
`coding.max_text_length`, LINE_NO 1, 2, 3; Entrata rows add up to the amount. Any failure
raises `OutputValidationError` listing every one, e.g. `APINBOX_0003 (bill GCP-0303) line
1: ACCT_NO 20000 is a forbidden account`, and no file is written.

**All or nothing.** Files are written into a temporary folder inside the run folder
(`outputs.staging_prefix`) and moved into place only when all are written. Every file is
written even with no rows (header only): an empty Intacct file on a rerun is the evidence
that nothing was entered twice. One execution-log event (`step: outputs`) lists the files
and their row counts, or the validation errors.

On the Batch 01 fixtures (0001-0014 subset, history only): the Intacct file has 10 lines
(0002 four, 0003 148500.00 / -14850.00, 0010 two, 0011 Adjustment -2160.00, 0014 one), the
Entrata file 0008 on 6200-0085 for 1475.00, the exception log 0001 OVERPO, 0004 NEWVEND;
OTHER, 0006 BANKCHG, 0009 UNAPPCO; LIEN and an INFO row for 0014, and approvals.csv lists
0003 with "Project Manager, Pointe Grand Columbia; VP Construction".

## Running the pipeline

`ap-run --inbox FOLDER` calls `ap_automation.core.pipeline.run_pipeline(config, inbox,
files, label=..., offline=...)`, which wires the steps above into one run and returns a
`RunResult` (it prints nothing; the CLI prints the summary).

**Setup.** Any failure here stops the run with a clear message (exit `1`), and the run
folder keeps a `failed` manifest and the execution log.

1. Config is loaded and validated (exit `2` on an error). The run id is the start time in
   UTC (`outputs.run_timestamp_format`) and the label, as `outputs.run_id_format`:
   `20261128T043935Z_batch01`. `runs/<run id>/` is created. An existing folder is never
   reused.
2. The execution log (`execution_log.jsonl`) is written into the run folder from here on.
3. Reference data is loaded (Task 3) and the PO index synced (Task 4). Their warnings go to
   the log (`step: setup`).
4. The ledger is loaded (Task 8), and `PriorDocuments` is built: the bill history, the
   ledger, and the documents decided earlier in this run.

**Per document**, the inbox PDFs (`inputs.invoice_glob`, lock and hidden files skipped) in
file name order:

1. Extract (Task 5, cache first; `--offline` or no API key: cache only). With no invoice,
   the extraction issues are the holds.
2. Match (Task 6).
3. `run_checks` (Task 7) with `prior.for_document(invoice, match)`, so a resend is not
   checked against its own earlier entry. Then `check_duplicate` (Task 8), added to the
   checks, and `summarize`: hold codes, routes, primary route, confidence.
4. Nothing holds it: `code_document` (Task 9). A `CodingError` becomes an OTHER hold with
   its reason ("cannot be coded: ..."), and the checks are summarized again.
5. The `Decision` (ENTERED or HELD, with doc type and approval basis). Its ledger record joins
   the in-run documents at once, so later documents in the same run see it: an entered
   credit lowers the PO balance for a later invoice, and a second copy in the same batch
   is a duplicate.
6. If anything unexpected raises, that document is held OTHER ("processing error:
   RuntimeError: ...", confidence low), the traceback is logged (`step: processing`), and
   the run goes on.

**Finish.** `write_outputs` (Task 10) writes the files. If it fails (e.g. the import file
would be rejected), the run stops, no ledger records are written, and the manifest says
`failed`. Only after every file is saved are the ledger records appended: ENTERED (with what
each document billed against) and HELD (with the exception keys and codes). Then the
manifest is written.

**A run folder** (`runs/<run id>/`, git-ignored):

| File | What it is |
|---|---|
| `intacct_import.csv` | Sage Intacct bill import (header only when nothing was entered) |
| `entrata_handoff.csv` | Stabilized invoices for Property Accounting |
| `exception_log.csv` | Every held document (HOLD) and notes on entered ones (INFO) |
| `approvals.csv` | Required approvers of each entered document |
| `ap_import.xlsx` | The import template with both tabs filled |
| `manifest.json` | Run id, label, status (and error), start and end time, inbox path, every input file with its SHA-256, the SHA-256 of `settings.yaml` and `rules.yaml`, the prompt hash and each prompt file's SHA-256, model and input mode, code version (package version, git commit, uncommitted changes), counts (documents, entered, held, Intacct bills and lines, Entrata documents and rows, held by code, duplicates, INFO notes, processing errors), PO index and reference warnings, LLM calls, cache hits and tokens, ledger records before and added |
| `execution_log.jsonl` | One JSON line per step and document: `run`, `reference_load`, `po_index_sync`, `setup`, `extraction`, `matching`, `rules`, `dedupe`, `coding`, `decision`, `outputs`, `ledger` |

The names are `outputs.files`, `outputs.manifest_file` and `logging.execution_log_file`.

### The demo sequence

```bash
ap-reset-state --confirm                                                   # start from the bill history
ap-run --inbox input_batches/Invoice_Batch_01 --label batch01
ap-run --inbox input_batches/Invoice_Batch_01 --label batch01_rerun        # the same batch again
ap-run --inbox input_batches/Invoice_Batch_02_Rerun --label batch02
ap-runs
```

Add `--offline` to run from the extraction cache only. With the cache already filled (or
seeded from the fixtures) the results are the same, with no API calls.

| Run | Sage Intacct | Entrata | Held |
|---|---|---|---|
| 1 Batch 01 | 0002, 0003, 0005, 0010, 0011, 0014 (11 lines) | 0008 | 0001 OVERPO (over by $3,552.07), 0004 NEWVEND; OTHER, 0006 BANKCHG, 0007 DUP (AP-260922), 0009 UNAPPCO; LIEN, 0012 NOPO (suggests PO241088-022), 0013 LIEN; COI, 0015 DUP (AP-260917). INFO: 0014 bill-to correction |
| 2 Batch 01 again | header only | header only | DUP: 0002, 0003, 0005, 0007, 0008, 0010, 0011, 0014, 0015. Held again with "previously held in run ...": 0004, 0006, 0009, 0012, 0013, and 0001 now over by $1,392.07, because the 0011 credit entered in run 1 counts |
| 3 Batch 02 | 0016, 0018 (the REVISED HPA-31877: its original, 0012, was only held) | none | DUP: 0017 (of 0010), 0019 (of 0003, same file), 0020 (of 0005) |

`tests/test_pipeline.py` runs this sequence end to end with no API calls: a temporary
settings copy with temporary state, runs, cache and reference folders, the cache seeded from
`tests/fixtures/extracted/`, the real input batch folders, `--offline`.

**To start over**, run `ap-reset-state --confirm`. The ledger is renamed to a backup, so the
next run sees only the bill history. The extraction cache, input files and past run folders
are kept. To undo it, rename the backup back to `state/ledger.json`.

## Where configuration lives

| What | Where |
|---|---|
| File and folder paths (including the ledger and its backup name, run folder names and the manifest file), workbook sheet names and column headers, workbook value formats, purchase document template layout, matching patterns and tolerances, address and phone comparison (`payment_details`), output folders and file names (`outputs.files`), LLM model, input mode, retry limits and prompt files, log settings, import file text: DOC_TYPE values, date format, 80-character limit, description and memo templates, approver and approval basis text (`coding`), report formats and columns (`reports`) | `config/settings.yaml` |
| Business policy values that are not in the master data workbook, including coding: term days, shared software vendor types, one-time service keywords, the Entrata GL keyword map (`coding`) | `config/rules.yaml` |
| Vendors, projects, GL lists, cost codes, cost types, allocation %, period status | `Hillpointe_Master_Data.xlsx` (read at run time, never copied into YAML) |
| Secrets (`ANTHROPIC_API_KEY`) | `.env` (git-ignored; template in `.env.example`) |

Paths in `settings.yaml` are relative to `project_root`, which is relative to the folder
`settings.yaml` is in (`..` means the repo root). Every key is required. A missing, misspelled
or invalid key stops the run with a message such as:

```
config error: invalid config in rules.yaml:
  - po_matching.over_po_tolerance: missing required key
```

## How to change a rule

1. Find the value in `config/rules.yaml`. Each value has a comment naming the policy section
   it comes from (for example `# Policy §6`).
2. Edit it. Money is a **quoted** string with cents, e.g. `over_po_tolerance: "1000.00"`.
   Unquoted decimals are rejected because floats are not exact.
3. Run `ap-runs` (it loads and validates the config), then `pytest`.

Examples:

| Change | Edit |
|---|---|
| Raise the over-PO tolerance to $1,000 | `po_matching.over_po_tolerance: "1000.00"` |
| CFO approval above $50,000 | `approvals.corporate.additional[0].threshold: "50000.00"` |
| Route BANKCHG to someone else | `exception_codes.bank_change.route` |
| Rename an exception code | `exception_codes.<purpose>.code` (codes must stay unique) |
| Allocation rounding to a different entity | `rounding.allocation_difference_to_entity` |
| A workbook column was renamed | `inputs.master_data.columns.<sheet>.<field>` in `settings.yaml` |
| Round half-even instead of half-up | `rounding.mode: ROUND_HALF_EVEN` |
| Post Future-dated bills to the open period instead of holding them | `periods.future_dated_action: post_to_open` |
| A PO / contract template label changed | `inputs.contract_layout.<template>.fields.<field>` in `settings.yaml` |
| Treat another change-order status as not executed | `inputs.contract_layout.subcontract.change_orders.not_executed_markers` |
| Corporate invoices must also bill against a PO | `categories.corporate.requires_purchase_doc: true` |
| Mark corporate vendors by Owner Dept only | `categories.corporate.vendor_fields: [owner_dept]` |
| Stricter fuzzy vendor matching | `matching.vendor_name.threshold` / `margin` in `settings.yaml` |
| Recognise another purchase document number format | add a regex with `(?P<doc_no>...)` to `matching.reference.purchase_doc_patterns` |
| Send a stabilized invoice without its agreement to NOPO | remove the `match_issue_exceptions.by_category.stabilized` overrides |
| Make another issue raise a different code | `match_issue_exceptions.default.<issue kind>: <exception key>` |
| Pick a different primary route first | reorder `route_priority` |
| Check COI on pay applications only | `coi.applies_to: pay_applications` |
| Require lien waivers on invoices too | `lien_waiver.applies_to: all` |
| Stop holding for phone differences | remove `phone` from `bank_change.compare` |
| Treat another address abbreviation as equal | add it to `payment_details.address_abbreviations` in `settings.yaml` |
| Hold bills whose vendor has no W9 on file | `vendors.coding_fields: [terms, w9_on_file]` |
| Treat another word as a generic invoice number prefix | add it to `duplicates.invoice_number.generic_prefixes` |
| Treat another character as an invoice number separator | add it to `duplicates.invoice_number.separators` |
| Record another vendor merge | `vendors.merged_into: {<retired ID>: <surviving ID>}` |
| A new vendor term (Net 60) | add `Net 60: 60` to `coding.term_days` |
| Map another service to an Entrata GL | add keywords to (or an entry in) `coding.entrata_gl_keywords`, e.g. `{gl: "6300-0095", keywords: [irrigation]}` |
| Treat another word as a one-time service | add it to `coding.one_time_service_keywords` |
| Allocate another vendor type as shared software | add it to `coding.shared_software_vendor_types` |
| Move the retainage line to another GL | `gl.retainage_account` |
| Change the description or a line memo | `coding.descriptions.<category>.<kind>` / `coding.line_memos.<kind>` in `settings.yaml` |
| Rename an output file | `outputs.files.<file>` in `settings.yaml` |
| Name run folders differently (e.g. label first) | `outputs.run_id_format` / `run_timestamp_format` in `settings.yaml` |
| Allow other characters in run labels | `outputs.run_label_pattern` |
| Rename or reorder exception log / approvals columns | `reports.exception_log_columns` / `reports.approvals_columns` (header text and order) |
| Add a BOM so Excel opens the CSVs as UTF-8 | `reports.csv_encoding: utf-8-sig` |
| Skip the filled template workbook | `reports.write_filled_template: false` |
| Reword the approval basis | `coding.approval_basis_format` / `coding.approval_basis_labels` |

If the change is master data (a new vendor, an open period, a new cost code, an allocation
percentage), edit the master data workbook, not the YAML.

To process a new inbox without editing config: `ap-run --inbox path/to/folder`.

See `ASSUMPTIONS.md` for interpretation choices and `AI_USAGE_LOG.md` for how AI was used.
