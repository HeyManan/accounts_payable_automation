# Task 1: Project setup and configuration

Branch `task-01-config`. What was built and corrected: [AI_USAGE_LOG.md, Task 1](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `1a77cc8d`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-27 17:11 UTC)

```text
Read CLAUDE.md first. This is Task 1: project setup and configuration. Other sessions will build
on this, so keep it small, clean and stable. Do not build any pipeline logic yet.

Before writing code, look at the folder structure of ground_truth/ and input_batches/ and read
ground_truth/AP_Policy/AP_Coding_Rules_and_Approval_Matrix.docx so the config matches the real
files and the real policy.

Build:

1. Project setup
   - pyproject.toml (Python 3.11+, package name ap_automation, src/ layout). Dependencies for now:
     pydantic, pyyaml, python-dotenv, pytest. Add a console script entry `ap-run` pointing to a
     placeholder in src/ap_automation/cli.py that only loads config and prints "config OK".
   - .gitignore: .env, .venv/, __pycache__/, .pytest_cache/, state/, runs/, cache/
   - .env.example with ANTHROPIC_API_KEY=
   - Empty folders the later tasks will use: src/ap_automation/core/, src/ap_automation/prompts/, tests/

2. config/settings.yaml: everything about locations and the environment
   - All input paths, relative to the project root: brief, policy doc, master data workbook,
     history workbook, import template workbook, PO/subcontract folder, invoice batch folders
   - Sheet names used in each workbook (read the real names from the files)
   - Output locations: runs_dir, state_dir (ledger file name), reference_dir
   - LLM: provider, model name, max_tokens, temperature (0)
   - Logging: execution log file name, log level

3. config/rules.yaml: policy values from the AP policy doc that are NOT already in the master
   data workbook
   - Systems and entities: which project status goes to which system, construction posting
     entity and department, corporate entity
   - GL rules: retainage GL, one-time services GL, forbidden GLs (AP control, the due-to/due-from range)
   - PO matching: over-PO tolerance
   - Approval matrix: approver roles and dollar thresholds per category
   - Exception codes: code → meaning → route
   - Rounding: where tax and allocation rounding differences go
   Do not copy vendors, projects, GL lists, cost codes, allocation % or period status into YAML;
   those are read from the workbook in a later task. Add a comment next to each value saying
   which policy section it comes from.

4. src/ap_automation/config.py
   - Pydantic models for Settings and Rules
   - load_config(settings_path, rules_path) -> Config; resolves paths relative to the project root,
     loads .env, and validates
   - Missing or invalid keys raise a clear error naming the key. No silent defaults.
   - Allow input folder overrides (used later by the CLI's --inbox)

5. src/ap_automation/log.py
   - A JSON Lines execution logger: log_event(doc_id, step, result, details: dict)
   - Each line contains timestamp, run_id, doc_id, step, result, details
   - Writes to a file path passed in by the caller (no hardcoded paths)

6. Tests (tests/test_config.py, tests/test_log.py)
   - The real config files load successfully
   - A missing required key raises an error that names the key
   - Every configured input path exists
   - Logger writes valid JSON lines with the expected fields
   - A test that scans src/ for hardcoded folder names from settings.yaml and fails if any are found

7. Docs
   - README.md: setup (venv, install, .env), project layout, where config lives,
     how to change a rule
   - ASSUMPTIONS.md: create it, and record any assumption you made reading the policy
   - AI_USAGE_LOG.md: create it, with the first entry for this task

Done when: `pip install -e .` works, `ap-run` prints "config OK", and `pytest` passes.
Then commit following the commit rules in CLAUDE.md.
```

## Follow-up 1 (2026-11-27 21:54 UTC)

```text
Two follow-ups on Task 1:
1. Re-key exceptions in rules.yaml by purpose (e.g. duplicate: {code: DUP, meaning, route}) and
   update config.py and its tests to match.
2. Update ASSUMPTIONS.md #8: bill-to corrections get no exception code, but they still appear in
   exception_log.csv with status INFO (entered), while held documents have status HOLD.
   Also add to #2: for non-pay-app construction invoices, "gross" means the bill total including tax.
Run pytest and commit.
```

**Claude's reply, in one line:** Re-keyed the exception codes by purpose (a fixed list in config.py that names a missing purpose), updated ASSUMPTIONS #8 and #2 (adding freight and surcharges to "gross", flagged for review); two commits, 51 tests pass.
