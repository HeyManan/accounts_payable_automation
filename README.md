# Hillpointe Accounts Payable Automation

A command-line tool that reads vendor invoice PDFs, matches them to POs and subcontracts,
applies the Hillpointe AP policy, catches duplicates, and writes:

- a Sage Intacct bill import file,
- an Entrata handoff list for stabilized communities,
- an exception log for documents that must not be entered.

It is rerunnable: a bill is never entered twice.

> Status: **Task 3**: configuration, shared data models and the reference data loader.
> `ap-run` loads and validates the configuration and prints `config OK`. The loader
> (`core/reference.py`) is a library step; the CLI does not call it yet.

## Setup

Requires Python 3.11+ (developed on 3.12; on macOS: `brew install python@3.12`).

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env        # then set ANTHROPIC_API_KEY=... (only needed for invoice extraction)
```

Check it:

```bash
ap-run          # -> config OK
pytest          # run the tests (they never call the LLM)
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
  prompts/             LLM extraction prompts (later tasks)
tests/                 pytest suite
ground_truth/          source of truth, read only: brief, policy, master data, POs, history
input_batches/         invoice PDFs to process, one folder per batch, read only
reference/ state/ cache/ runs/   generated at run time, git-ignored
```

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
| `ExtractedInvoice` (+ vendor, line and pay-app parts) | What the LLM read from one PDF; its JSON Schema is the LLM output schema | Task 5 extraction |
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

## Where configuration lives

| What | Where |
|---|---|
| File and folder paths, workbook sheet names and column headers, workbook value formats, output folders, LLM model, log settings | `config/settings.yaml` |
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

If the change is master data (a new vendor, an open period, a new cost code, an allocation
percentage), edit the master data workbook, not the YAML.

To process a new inbox without editing config: `ap-run --inbox path/to/folder`.

See `ASSUMPTIONS.md` for interpretation choices and `AI_USAGE_LOG.md` for how AI was used.
