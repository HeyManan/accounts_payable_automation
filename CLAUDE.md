# CLAUDE.md — Accounts Payable Automation

## Project overview

A Python command-line tool that automates Accounts Payable for Hillpointe (a real-estate company).
It reads vendor invoice PDFs, matches them to POs/subcontracts, applies the AP policy, catches
duplicates, and outputs a Sage Intacct import file, an Entrata handoff list, and an exception log for
documents that must not be entered. It must be rerunnable without ever entering a bill twice.

In the live review the tool is run unchanged on unseen invoices and a business rule is changed
on the spot, so it must be config-driven and robust.

Source of truth (read-only, never modify anything in folders ground_truth and input_batches):
- `ground_truth/READ_ME_FIRST/Candidate_Brief.docx` — the task and deliverables
- `ground_truth/AP_Policy/AP_Coding_Rules_and_Approval_Matrix.docx` — **the business rules; follow them exactly**
- `ground_truth/Reference_Data/` master data, POs/subcontracts, output template (ERP_Import_template), bills already entered (ERP_History)
- `input_batches/` — invoice PDFs to process, one subfolder per batch (e.g. `Invoice_Batch_01`, `Invoice_Batch_02_Rerun`)

These paths are for orientation only. Code must read every path from `config/settings.yaml`.

## Code rules

1. **No hardcoded values.** Folder names, file paths, sheet names, thresholds, dates, exception codes,
   routes, model names and limits never appear as literals in code.
   - `config/settings.yaml` — paths, folder/file/sheet names, output locations, LLM settings
   - `config/rules.yaml` — business policy values (tolerances, open periods, exception codes and routes,
     approval thresholds, etc.)
   - `.env` — secrets (`ANTHROPIC_API_KEY`); never commit it
   - All config is loaded and validated in one place (`src/ap_automation/config.py`). Missing keys fail
     loudly; no silent defaults. Data already in the master data workbook is read from the workbook,
     not copied into YAML.
2. **LLM only for reading documents.** It extracts invoice PDFs into a strict JSON schema. All
   decisions (matching, rules, duplicates, coding, approvals) are deterministic Python.
3. **Never guess.** Missing or uncertain data → `null` → hold the document. Never invent a vendor ID,
   PO, cost code or approver. If the policy is silent, hold with `OTHER` and record the assumption in
   `ASSUMPTIONS.md`.
4. **Money is `decimal.Decimal`**, never float; round to the cent.
5. **Keep `core/` logic free of CLI/printing** so it can be wrapped by an API later. The CLI is a thin layer.
6. Python 3.11+, `.venv`, dependencies in `pyproject.toml`, type hints, pydantic models for data,
   small pure functions, `pytest` tests for every rule. Tests must not call the LLM.
7. `.env` and `.venv/` must be git-ignored.

## Layout

```
config/            settings.yaml, rules.yaml
src/ap_automation/ config.py, cli.py, core/ (one module per pipeline step), prompts/
tests/
cache/             LLM extraction cache: committed, so the evidence can be reproduced offline
reference/ state/ runs/   generated at runtime, git-ignored (PO index, ledger, per-run outputs)
evidence/          committed rerun evidence (copies of real run folders + ledger snapshots)
docs/ai_prompts/   the task prompts, verbatim (see "Working across sessions")
```

## Working across sessions

This project is built over several independent sessions. At the start of each session:
- Save the task prompt verbatim to `docs/ai_prompts/task-<NN>-<short-name>.md` (with its date),
  before starting the work. Append each follow-up prompt to the same file as it comes, verbatim
  and dated, with a one-line summary of the reply. Leave out keys, tokens, email addresses and
  absolute paths.
- Read `README.md` and `ASSUMPTIONS.md` (create them if missing), and look at the existing code first.
- Reuse existing config keys, models and module interfaces; don't rename or restructure them unless
  the task asks for it.

Before ending a session:
- Run `pytest` and make sure everything passes.
- Update `README.md` if setup, commands or config changed, and `ASSUMPTIONS.md` for any new assumption.
- Append a short entry to `AI_USAGE_LOG.md` (required deliverable): the task, what was built, what was
  corrected.

## Commit rules

- One branch per task: `task-<NN>-<short-name>` (e.g. `task-01-config`), created from `main`.
  Merge to `main` only after tests pass and I've reviewed it.
- Commit only when `pytest` passes. Never commit broken code.
- Small, logical commits; one concern per commit (e.g. config files, then loader, then tests).
- Message format (Conventional Commits):
  `<type>(<scope>): <short summary in present tense, ≤ 72 chars>`
  types: feat, fix, test, docs, refactor, chore
  scope: the module or area, e.g. config, extract, rules, dedupe
  Add a body (blank line after the summary) explaining what and why when it isn't obvious.
- Never commit: `.env`, `.venv/`, API keys, `state/`, `runs/`, `reference/`.
  `cache/` IS committed (since Task 12) so the evidence can be reproduced offline with no API
  key; commit new cache entries only when they should join the reproducible record. `evidence/`
  is committed, and only ever replaced by a fresh offline run, never edited by hand.
- Never modify or commit changes to `ground_truth/` or `input_batches/`.
- Don't rewrite history on `main` (no force push, no amending pushed commits).
- Ask before committing if the change touches modules outside the current task.
