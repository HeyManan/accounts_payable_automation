# Hillpointe Accounts Payable Automation

A command-line tool that reads vendor invoice PDFs, matches them to POs and subcontracts,
applies the Hillpointe AP policy, catches duplicates, and writes:

- a Sage Intacct bill import file,
- an Entrata handoff list for stabilized communities,
- an exception log for documents that must not be entered.

It is rerunnable: a bill is never entered twice.

> Status: **Task 5**: configuration, shared data models, the reference data loader, the
> PO / contract index and LLM invoice extraction. `ap-run` loads and validates the
> configuration and prints `config OK`. `ap-extract` extracts one inbox folder with the LLM.
> The loader (`core/reference.py`), the PO index (`core/po_index.py`) and extraction
> (`core/extract.py`) are library steps; `ap-run` does not call them yet (the pipeline,
> Task 11, will).

## Setup

Requires Python 3.11+ (developed on 3.12; on macOS: `brew install python@3.12`).

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"     # or `pip install -e .` without the dev tools (pyflakes)
cp .env.example .env        # then set ANTHROPIC_API_KEY=... (only needed for invoice extraction)
```

Check it:

```bash
ap-run          # -> config OK
pytest          # run the tests (they never call the LLM)
ap-extract --inbox input_batches/Invoice_Batch_01   # LLM extraction; needs ANTHROPIC_API_KEY
python -m pyflakes src tests   # lint: unused imports and names (dev extra)
```

## Commands

```bash
ap-run [--settings PATH] [--rules PATH] [--inbox FOLDER ...]
```

| Option | Default | Meaning |
|---|---|---|
| `--settings` | `config/settings.yaml` | Locations, LLM and logging settings |
| `--rules` | `config/rules.yaml` | AP policy values |
| `--inbox` | the batches in `settings.yaml` | Process this folder instead (repeatable) |

Run from the project root, or pass `--settings` and `--rules` explicitly. Exit code is `2`
on a configuration error, and the message names the bad key.

```bash
ap-extract --inbox FOLDER [--settings PATH] [--rules PATH]
```

Extracts every invoice PDF in `FOLDER` with the LLM (see [Invoice extraction](#invoice-extraction))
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
  cli.py               `ap-run` entry point (thin layer)
  core/                pipeline steps, one module per step
    reference.py       master data + bill history workbooks -> ReferenceData (Task 3)
    po_index.py        PO / subcontract / service agreement PDFs -> PO index (Task 4)
    extract.py         invoice PDF -> ExtractedInvoice with the LLM, checks, cache (Task 5)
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
| `MatchResult` (+ `LineMatch`) | Vendor, purchase doc, project, category, entity, line mapping | Task 6 matching |
| `CheckResult` | Outcome of one rule check (HOLD or INFO, with the reason) | Task 7 rules, Task 8 dedupe |
| `BillLine` | One Sage Intacct import row (template columns in snake_case, same order) | Task 9 coding |
| `EntrataRow` | One Entrata handoff row | Task 9 coding |
| `Decision` | ENTERED or HELD for one document, with checks, routes, approvers and rows | Task 11 pipeline |
| `LedgerRecord`, `Ledger` | The persistent record of processed documents | Task 8 dedupe / ledger |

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

## Where configuration lives

| What | Where |
|---|---|
| File and folder paths, workbook sheet names and column headers, workbook value formats, purchase document template layout, output folders, LLM model, input mode, retry limits and prompt files, log settings | `config/settings.yaml` |
| Business policy values that are not in the master data workbook | `config/rules.yaml` |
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
3. Run `ap-run` to validate, then `pytest`.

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

If the change is master data (a new vendor, an open period, a new cost code, an allocation
percentage), edit the master data workbook, not the YAML.

To process a new inbox without editing config: `ap-run --inbox path/to/folder`.

See `ASSUMPTIONS.md` for interpretation choices and `AI_USAGE_LOG.md` for how AI was used.
