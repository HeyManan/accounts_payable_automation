# Hillpointe Accounts Payable Automation

A command-line tool that does the first pass of AP for a folder of vendor invoices. For
each PDF it:

1. **reads** the document (an AI model copies what is printed: vendor, numbers, lines,
   totals, pay application figures, stamps, notes),
2. **matches** it to the vendor master and its PO, subcontract or service agreement,
3. **applies the AP policy** (over-PO, change orders, lien waivers, COI, bank changes,
   bill-to, periods, credits),
4. **checks for duplicates** against the bill history and everything processed before,
5. **codes** what may be entered (GL, entity, project, cost code, cost type, retainage,
   tax, allocation) and works out the required approvers.

Each run produces:

- a **Sage Intacct import file**, ready to upload,
- an **Entrata handoff list** for the stabilized communities,
- an **exception log**: every document that must not be entered, with the exception code,
  every reason, who it goes to and how confident the tool is,
- an **approvals list**: who must approve each bill that was entered.

The AI only reads documents. Every decision is made by plain code from the rules in
`config/rules.yaml` and the master data workbook, so the same inputs always give the same
result. When something is missing or unclear, the tool holds the document and says why. It
never guesses. A **ledger** of everything processed makes it safe to rerun: a bill is never
entered twice.

| Read next | For |
|---|---|
| [SUMMARY.md](SUMMARY.md) | One page: approach, controls, what still needs a person, time saved, next steps |
| [evidence/README.md](evidence/README.md) | The Batch 01 / rerun / Batch 02 results, and how duplicate detection works |
| [docs/RULE_CHANGES.md](docs/RULE_CHANGES.md) | How to change a rule, with the effect of each likely change |
| [ASSUMPTIONS.md](ASSUMPTIONS.md) | Every interpretation choice where the policy left room |
| [AI_USAGE_LOG.md](AI_USAGE_LOG.md) | How AI was used to build this, task by task ([prompts](docs/ai_prompts/)) |
| [docs/TECHNICAL.md](docs/TECHNICAL.md) | How each step works, for developers and auditors |

**The brief's deliverables:**

| Deliverable | Where |
|---|---|
| Import file (Sage Intacct template) and Entrata handoff | [`evidence/20261128T162504Z_batch01/`](evidence/20261128T162504Z_batch01/): `intacct_import.csv`, `entrata_handoff.csv` (both also in `ap_import.xlsx`) |
| Exception log, with the approvers of every bill entered | the same folder: `exception_log.csv`, `approvals.csv` |
| Rerun evidence, duplicate logic, where the record lives | [`evidence/`](evidence/README.md): the Batch 01 rerun and Batch 02 runs, ledger snapshots |
| The workflow: prompts, code, configuration, README | `src/` (prompts in `src/ap_automation/prompts/`), `config/`, this README |
| AI usage log | [AI_USAGE_LOG.md](AI_USAGE_LOG.md), [docs/ai_prompts/](docs/ai_prompts/README.md) |
| One-page summary | [SUMMARY.md](SUMMARY.md) |

## Setup (once)

You need Python 3.11 or newer (`python3 --version`; on a Mac: `brew install python@3.12`).
From the project folder:

```bash
python3.12 -m venv .venv          # or any python 3.11+
source .venv/bin/activate         # do this in every new terminal
pip install -e ".[dev]"
pytest                            # about a minute; never calls the AI
```

To process **new** invoices you also need an Anthropic API key:

```bash
cp .env.example .env              # then edit .env: ANTHROPIC_API_KEY=sk-ant-...
```

`.env` is never committed. Reproducing the evidence needs no key.

## Reproduce the evidence (offline, no API key)

The extractions of the 20 sample invoices are committed in `cache/`, so the three
evidence runs can be replayed without the AI:

```bash
ap-reset-state --confirm          # start from the bill history (the old ledger is kept as a backup)
ap-run --inbox input_batches/Invoice_Batch_01       --label batch01       --offline
ap-run --inbox input_batches/Invoice_Batch_01       --label batch01_rerun --offline
ap-run --inbox input_batches/Invoice_Batch_02_Rerun --label batch02       --offline
ap-runs                           # list the runs
```

Each run prints a summary and writes a folder under `runs/`. Its four CSVs are identical to
the ones in [`evidence/`](evidence/README.md), apart from the run IDs (they contain the
start time). To check one run (here the rerun; `NEW` is the folder the run printed):

```bash
NEW=runs/<run id>_batch01_rerun
for f in intacct_import entrata_handoff exception_log approvals; do
  diff <(sed -E 's/[0-9]{8}T[0-9]{6}Z_[a-z0-9_]+/RUN/g' evidence/20261128T162507Z_batch01_rerun/$f.csv) \
       <(sed -E 's/[0-9]{8}T[0-9]{6}Z_[a-z0-9_]+/RUN/g' $NEW/$f.csv) && echo "$f: same"
done
```

`pytest tests/test_evidence.py` makes the same comparison for all three runs.

## Process a new batch (with the API key)

1. Put the invoice PDFs in a folder, for example `inbox/2026-11-30/`. One folder per batch.
2. Run:
   ```bash
   ap-run --inbox inbox/2026-11-30
   ```
   The run label is the folder name; use `--label NAME` for another one (letters, digits,
   `-`, `_`).
3. Open the run folder it prints (`runs/<UTC time>_<label>/`):
   - **Upload** `intacct_import.csv` to Sage Intacct (AP bill import).
   - **Send** `entrata_handoff.csv` to Property Accounting.
   - **Work** `exception_log.csv`: each HOLD row goes to its Primary Route.
   - **Route** the entered bills for approval with `approvals.csv`.

The model is asked only about documents it has not read before. Results are cached, so
running a folder again costs nothing and gives the same answer. Without a key, documents
already in the cache are processed normally, and a new one is held OTHER ("not extracted:
ANTHROPIC_API_KEY not set").

**Anything in the inbox that is not a readable PDF does not stop the run.** A Word file, an
image, an empty or damaged PDF, or a password-protected PDF is held OTHER with a reason
that says what to do ("AP to ask the vendor for an unprotected copy"). A scanned PDF
without a text layer is read from its image, but held OTHER for a person to compare the
values with the PDF. Office lock files (`~$...`), hidden files and subfolders are skipped
and listed in the manifest.

## Commands

Run them from the project folder with the virtual environment active.

| Command | What it does |
|---|---|
| `ap-run --inbox FOLDER [--label NAME] [--offline]` | Process every document in `FOLDER` into a new run folder, then add them to the ledger. `--offline`: use cached extractions only, never the API (a document not in the cache is held OTHER) |
| `ap-runs` | List past runs: time, run ID, label, status, Intacct bills, Entrata documents, held, duplicates. Also checks the config: use it after editing a rule |
| `ap-reset-state --confirm` | Start over from the bill history: the ledger is renamed to a dated backup (never deleted). Without `--confirm` it explains and changes nothing |
| `ap-extract --inbox FOLDER` | Only read the documents with the AI and save the JSON (no decisions). For checking extraction |

Every command takes `--settings PATH` and `--rules PATH` (defaults: `config/settings.yaml`,
`config/rules.yaml`).

Exit codes: `0` the run finished. Holds are normal results, so a run that holds every
document still exits `0`. `1` the run stopped: reference data, PO index or ledger could
not be used, the import file would fail validation, or the run folder exists. The message
says why, and nothing was added to the ledger. `2` a configuration error, with the bad key
named.

## The output files

One folder per run, `runs/<UTC time>_<label>/`:

| File | Who uses it | What is in it |
|---|---|---|
| `intacct_import.csv` | AP: upload to Sage Intacct | One row per bill line of every entered construction or corporate bill, in the template's columns. Header only when nothing was entered |
| `entrata_handoff.csv` | Property Accounting | One row per Entrata GL of every entered stabilized-community invoice |
| `exception_log.csv` | AP Manager and each route | `HOLD`: a document not entered, with all its codes, every reason, primary route, all routes, confidence and why. `INFO`: an entered document with a note (e.g. the bill-to was corrected) |
| `approvals.csv` | AP: approval routing | Each entered document's required approvers, and the reason for any additional one ("VP Construction: gross work $148,500.00 exceeds $100,000.00") |
| `ap_import.xlsx` | Anyone who prefers Excel | The import template with both tabs filled, the same rows as the CSVs |
| `manifest.json` | Audit | Every input file and its fingerprint (SHA-256), the config, prompt and code versions, the counts |
| `execution_log.jsonl` | Audit, troubleshooting | One line per step per document: what was read, matched, checked and decided |

### Reading the exception log

**Exception codes** (`config/rules.yaml exception_codes`, Policy §12):

| Code | Meaning | Route |
|---|---|---|
| DUP | Already entered in Intacct or Entrata, or in a prior run | AP Manager |
| NOPO | No PO or subcontract reference, or the project cannot be confirmed | Project Manager |
| OVERPO | Over the remaining PO balance by more than the tolerance ($500) | Project Manager and Supply Chain |
| UNAPPCO | Bills a change order that is not executed | Project Manager; return to subcontractor |
| LIEN | Required lien waiver missing | Construction Compliance |
| COI | Vendor insurance certificate expired | Construction Compliance |
| NEWVEND | Vendor not in the vendor master | Vendor Master team |
| BANKCHG | Payment instructions or contact details differ from the vendor master | Treasury |
| OTHER | Anything else that needs a person; the reason explains it | AP Manager |

A document can have several codes. The **Primary Route** is the route of the first code in
`route_priority` order, and **All Routes** lists everyone involved.

**Confidence** says how much to trust the decision itself:

- **high**: a clear rule failed (or everything passed). Act on it.
- **medium**: a judgment call was involved, and the reason names it: a suggested PO, a
  category inferred from the vendor's history, a fuzzy vendor-name match, a future-dated
  bill.
- **low**: the document could not be read reliably (unreadable file, scan, arithmetic that
  does not add up, a value not found in the document). Look at the PDF first.

## Changing a rule

Business rules are values in `config/rules.yaml` and the master data workbook, never in the
code. For example:

| Change | Edit |
|---|---|
| Over-PO tolerance to $5,000 | `po_matching.over_po_tolerance: "5000.00"` |
| VP Construction above $150,000 | `approvals.construction.additional[0].threshold: "150000.00"` |
| BANKCHG to another team | `exception_codes.bank_change.route` |
| New vendor, open period, allocation % | the master data workbook |

After editing, run `ap-runs` to check the config, and `pytest -m "not snapshot"` (the
tests that must pass after any rule change). The ledger remembers earlier runs, so to see
a rule's effect on a batch already processed, `ap-reset-state --confirm` first.
**[docs/RULE_CHANGES.md](docs/RULE_CHANGES.md)** has the exact edit and the effect on the
20 sample invoices for each likely change, and how to add a new kind of rule.

## The ledger and duplicates

The record of processed documents is **`state/ledger.json`**: one record per document
(entered or held) with the vendor, invoice number, amount, status, codes, run and file
fingerprint. It is append-only and written only after a run's files are saved.

A document is a duplicate when an entered bill, in the **bill history**, the **ledger** or
**earlier in the same run**, has the same vendor and the same invoice number after
normalizing (`INV-20417` = `20417`), or is the same file. A reprint or past-due copy is a
duplicate. A revised invoice is a duplicate only if its original was entered. A document
that was only held before is checked again. Full explanation, with the three runs:
[evidence/README.md](evidence/README.md#how-duplicate-detection-works).

## Project layout

```
config/
  settings.yaml        where things are: input files, sheet and column names, outputs, AI settings
  rules.yaml           the AP policy values: tolerances, approvals, exception codes and routes, ...
src/ap_automation/
  cli.py               the commands (thin layer)
  config.py            loads and validates all config (the only place config is read)
  core/                one module per step: reference, po_index, extract, match, rules,
                       dedupe, ledger, coding, approvals, outputs, pipeline
  models/              the shared data models
  prompts/             the AI extraction prompts (read at run time)
tests/                 pytest suite (never calls the AI); fixtures/extracted/ = the 20 live extractions
docs/                  RULE_CHANGES.md, TECHNICAL.md, ai_prompts/
evidence/              the committed rerun evidence (three run folders + ledger snapshots)
cache/                 AI extraction cache (committed; new entries appear as you process new invoices)
ground_truth/          the source documents: brief, policy, master data, POs, template, history (read only)
input_batches/         the sample invoice batches (read only)
runs/ state/ reference/   created by runs, not committed: run folders, the ledger, the PO index
```

## For developers

```bash
pytest                         # all tests, no API calls (about a minute)
pytest -m "not snapshot"       # what must pass after a rule change (see below)
python -m pyflakes src tests   # lint
```

Tests marked `snapshot` pin today's expected result on the 20 sample invoices (who is held
and why, routes, approvers, amounts, the committed evidence). After a rule change they fail
on purpose and show what moved; `pytest -m "not snapshot"` must still pass
([docs/RULE_CHANGES.md](docs/RULE_CHANGES.md#how-to-make-a-change)).

- [docs/TECHNICAL.md](docs/TECHNICAL.md): each step in detail (models, reference loader,
  PO index, extraction, matching, rules, duplicates, coding, outputs, pipeline, where each
  setting lives).
- Rules for working on the code (no hardcoded values, AI only for reading, money as
  `Decimal`, a test for every rule) are in [CLAUDE.md](CLAUDE.md).
- To regenerate the extraction fixtures after a prompt change, see
  [Invoice extraction](docs/TECHNICAL.md#invoice-extraction), then rerun the evidence
  sequence and copy the run folders into `evidence/`.
