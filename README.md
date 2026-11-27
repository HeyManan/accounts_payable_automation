# Hillpointe Accounts Payable Automation

A command-line tool that reads vendor invoice PDFs, matches them to POs and subcontracts,
applies the Hillpointe AP policy, catches duplicates, and writes:

- a Sage Intacct bill import file,
- an Entrata handoff list for stabilized communities,
- an exception log for documents that must not be entered.

It is rerunnable: a bill is never entered twice.

> Status: **Task 1**: project setup and configuration only. `ap-run` loads and validates the
> configuration and prints `config OK`. No pipeline steps yet.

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
  cli.py               `ap-run` entry point (thin layer)
  core/                pipeline steps, one module per step (later tasks)
  prompts/             LLM extraction prompts (later tasks)
tests/                 pytest suite
ground_truth/          source of truth, read only: brief, policy, master data, POs, history
input_batches/         invoice PDFs to process, one folder per batch, read only
reference/ state/ cache/ runs/   generated at run time, git-ignored
```

## Where configuration lives

| What | Where |
|---|---|
| File and folder paths, workbook sheet names, output folders, LLM model, log settings | `config/settings.yaml` |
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

If the change is master data (a new vendor, an open period, a new cost code, an allocation
percentage), edit the master data workbook, not the YAML.

To process a new inbox without editing config: `ap-run --inbox path/to/folder`.

See `ASSUMPTIONS.md` for interpretation choices and `AI_USAGE_LOG.md` for how AI was used.
