# AI Usage Log

How AI was used to build this project, one entry per task.
Tool: Claude Code (model: Claude Opus 5.5) in VS Code.

---

## Task 1: Project setup and configuration (2026-11-27)

**Prompt (summary).** "Read CLAUDE.md. Task 1: project setup and configuration. Keep it small and
stable; no pipeline logic. First look at `ground_truth/` and `input_batches/` and read the AP
policy so the config matches the real files and policy. Build `pyproject.toml` with an `ap-run`
placeholder, `.gitignore`, `.env.example`, `config/settings.yaml`, `config/rules.yaml` (policy values
not in the master data, each commented with its policy section), `config.py` (pydantic, loud
errors, inbox override), a JSON Lines logger, tests (including a scan of `src/` for hardcoded
names), and README / ASSUMPTIONS / this log."

**What the AI did.**
- Read the folder tree, the policy doc, the brief, and the sheet names and contents of all three
  workbooks before writing config. Sheet names in `settings.yaml` are the real ones (e.g. the
  template's Intacct sheet is `Import_Template`, the history sheet is `Bill_History`).
- Found that the forbidden GLs (20000, 25000-25120) are in the GL_Intacct usage notes and Field_Guide,
  not in the policy text, and recorded where they come from.
- Built strict pydantic models (`extra="forbid"`, frozen): unknown keys and typos are rejected, and
  error messages name the dotted key. Money is `Decimal`. Unquoted floats in money fields and
  unquoted GL numbers are rejected.
- Added tests: real config loads, every input path exists, missing keys are named (settings and
  rules), typos rejected, rule change picked up, inbox override, API key handling, logger output,
  and an AST scan of `src/` string literals for folder, file and sheet names from `settings.yaml`.
  The scan has its own test with a planted literal, so it can't pass by finding nothing.

**What was corrected or decided differently from the prompt.**
- The task asked for `temperature: 0`. The Claude API reference shows that current models reject
  sampling parameters (HTTP 400), so the key is kept but set to `null`, with the reason in
  ASSUMPTIONS #9.
- No Python 3.11+ was installed (system Python was 3.9). Installed `python@3.12` with Homebrew.
- `config.py` error messages first mentioned the CLI flag `--inbox`. Reworded to "inbox override"
  so the config module stays free of CLI concerns.
- `pytest` is a main dependency as the task asked, not a dev extra, so `pip install -e .` is enough
  to run the tests.

**Follow-up (reviewer feedback).**
- I flagged that exceptions keyed by code would force pipeline code to name codes like `DUP`
  directly. The reviewer asked to re-key them by purpose: `exception_codes.duplicate: {code: DUP,
  meaning, route}`. `config.py` now has an explicit `ExceptionCodes` model, so a missing or unknown
  purpose is named in the error and duplicate codes are rejected. Tests were updated and added.
- ASSUMPTIONS #8: bill-to corrections get no code but appear in `exception_log.csv` with status
  `INFO` (entered); held documents are `HOLD`.
- ASSUMPTIONS #2: for non-pay-app construction invoices, "gross" is the bill total including tax.
