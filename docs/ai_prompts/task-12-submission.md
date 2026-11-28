# Task 12: Submission package and live-session readiness

Branch `task-12-submission`. What was built and corrected: [AI_USAGE_LOG.md, Task 12](../../AI_USAGE_LOG.md).

## Task prompt (to Claude Code, 2026-11-28 15:19 UTC)

From the Claude Code session `58e91c44`. The message there holds this text twice (it was pasted twice in one message); it is given once here.

```text
Read CLAUDE.md, README.md, ASSUMPTIONS.md and AI_USAGE_LOG.md, and look at the whole codebase
before starting. Work on a new branch `task-12-submission` from main.

This is Task 12: submission package and live-session readiness. The brief
(ground_truth/READ_ME_FIRST/Candidate_Brief.docx) asks for: the import file and Entrata handoff,
the exception log with approvers, rerun evidence, the workflow with a README, an AI usage log,
and a one-page summary. In the live session the tool is run unchanged on unseen invoices and a
rule is changed on the spot. Re-read the brief before starting, and make sure every deliverable
is covered.

1. Narrow the hardcoded-values test
   It has forced three workarounds (the "withhold retainage" keyword, the new `reports` config
   section, and the ap-extract timestamp). Make it check only values that matter: folder and file
   paths, sheet names, dollar thresholds, dates and periods, exception codes, GL accounts, entity
   and vendor IDs. Generic strings (encodings, separators, common words) are allowed. Keep the
   planted-value tests proving it still catches a real hardcoded path, threshold and exception
   code. Don't move existing config around unless that makes it clearly simpler.

2. Robustness for unseen invoices
   - A PDF with no text layer (a scan) → send that document as a PDF (input_mode pdf) instead of
     empty text, and log it.
   - A non-PDF file, an empty or corrupt PDF, or a password-protected PDF → hold OTHER with a
     clear reason; the run continues.
   - Run the pipeline on a temporary folder containing such files plus a few real invoices to
     prove it, using --offline or a fake client (no real API calls in tests).

3. Rerun evidence (evidence/ folder, committed)
   - From a clean state, using the committed cache and --offline: ap-reset-state --confirm, then
     Batch 01, Batch 01 again, then Batch 02. Copy the three run folders into evidence/, plus a
     snapshot of the ledger after each run.
   - evidence/README.md: a table per run (entered, Entrata, held with codes, duplicates) and a
     short plain-English explanation of how duplicate detection works (history file + ledger +
     same run; vendor + normalized invoice number; revised and resent documents) and where the
     ledger lives.
   - Make the extraction cache available in the repo so anyone can reproduce the runs offline
     without an API key (commit cache/, or add a command that seeds it from
     tests/fixtures/extracted/; pick the simpler one). runs/ and state/ stay git-ignored.

4. Live rule-change rehearsal (docs/RULE_CHANGES.md + tests)
   For each likely change, write the exact edit (file, key, before → after) and the effect on
   the 20 invoices, and add a test that applies it to a temporary copy of the config or workbook
   and checks the effect:
   - Over-PO tolerance $500 → $5,000: 0001 is no longer held for OVERPO
   - VP Construction threshold $100,000 → $150,000: 0003 loses the VP Construction approver
   - future_dated_action hold ↔ post_to_open
   - Allocation 40/35/25 → 50/30/20 (workbook): 0002's split changes, total unchanged
   - A route change for an exception code (e.g. BANKCHG → "Treasury and AP Manager")
   - coi.applies_to all ↔ pay_applications
   - October closed, November open (workbook): posting dates move to 11/01/2026
   - A new Entrata GL keyword
   - Adding a vendor to the vendor master: a NEWVEND invoice from that vendor is no longer held
     for NEWVEND
   Also add a section "A new kind of rule": where a new check goes in rules.py, how to add its
   exception key and route in rules.yaml, and a worked example with a test (e.g. "hold any bill
   over $X from a vendor type Y").

5. README.md (final)
   What the tool does, setup, how to reproduce the evidence offline with no API key, how to run a
   new batch (with the key), the commands, the output files, how to change a rule (link to
   RULE_CHANGES.md), the ledger and duplicate logic, the project layout, and links to
   ASSUMPTIONS.md, SUMMARY.md and AI_USAGE_LOG.md. Written for an AP team member, not only for
   developers.

6. SUMMARY.md (one page)
   - Approach: the LLM reads documents only; everything else is deterministic code driven by
     config; the ledger makes runs repeatable.
   - Checks that keep it accurate: arithmetic and grounding checks on extraction, validation of
     the PO index, every policy check with its reason, whole-file validation before writing,
     byte-identical reruns.
   - What still needs a person: every hold and its route, the judgment calls (list them from
     ASSUMPTIONS), and the approvals.
   - Time comparison: a rough estimate of manual effort per invoice (reading, PO lookup, coding,
     duplicate check, keying) against the tool's run time plus review of the exception log.
     Mark it clearly as an estimate and show the assumptions. Include the measured LLM cost per
     invoice from the Task 5 run.
   - What I'd build next: pre-LLM duplicate checks (file hash, text fingerprint), prompt caching
     and a cheaper model, LLM fallback for unfamiliar PO layouts, reading the ERP directly instead
     of a history export, mailbox intake, a review screen / API, and a shared database for the
     ledger.

7. AI_USAGE_LOG.md (final)
   Which AI tools were used and how: Claude Code for building, a separate Claude chat for
   brainstorming and writing task prompts, CLAUDE.md as standing instructions, one branch per
   task with review and follow-up rounds. Keep the per-task entries. Add a folder
   docs/ai_prompts/ with one file per task for the task prompts; leave clearly marked
   placeholders where I need to paste the prompts and the brainstorming transcript, and tell me
   which ones to fill.

Final check before committing:
- In a fresh temporary clone: follow the README setup, run pytest, and reproduce the three runs
  offline with no API key. The CSVs must be identical to evidence/ apart from run IDs.
- pyflakes is clean, and no file contains a secret.
Commit following the commit rules in CLAUDE.md. Don't merge, and list anything you couldn't do.
```

## Follow-up 1 (2026-11-28 16:19 UTC)

```text
Final follow-ups before merging task-12-submission. Do them in this order and commit each part
separately.

1. Relative paths in outputs
   Make every path written into manifests, execution logs and reports relative to the project
   root (no absolute machine paths). Regenerate evidence/ offline from cache/ and confirm the CSVs
   are unchanged apart from run IDs. Add a test that fails if a manifest or log contains an
   absolute path.

2. Untrack junk files
   Stop tracking Office lock files (~$*) and .DS_Store anywhere in the repo (git rm --cached) and
   add them to .gitignore. Don't touch any other file in ground_truth/ or input_batches/.

3. Snapshot tests
   Mark the tests that pin today's expected results on the 20 invoices with a `snapshot` pytest
   marker (registered in pyproject.toml). `pytest -m "not snapshot"` must pass after any rule
   change in RULE_CHANGES.md; verify that with the over-PO tolerance at $5,000 in a temporary
   copy. Document both commands in RULE_CHANGES.md and README.

4. Fill docs/ai_prompts/ from the Claude Code transcripts (don't ask me)
   - Find this project's session transcripts under ~/.claude/projects/ (the folder named after
     this project's path, .jsonl files). Read them only; don't modify or move them.
   - For each task session, identify the task from its first user message ("This is Task N: ...")
     and write docs/ai_prompts/task-NN-<name>.md containing, in order, my messages from that
     session: the task prompt and every follow-up prompt, verbatim, each with its date, plus a
     one-line summary of Claude's reply after each follow-up.
   - Include only my typed messages and pasted prompts. Leave out system reminders, tool calls,
     tool output, file contents, and anything that looks like a key, token, email address or
     absolute path under /Users/.
   - If a task's session can't be found, or one session covered two tasks, say so instead of
     guessing. Keep the existing task-12 file's content and add its follow-ups.
   - Leave docs/ai_prompts/brainstorming.md as a placeholder; I'll add it from another chat.

5. CLAUDE.md updates
   - cache/ is committed so the evidence can be reproduced offline; runs/ and state/ stay ignored.
   - New rule for future sessions: at the start of a session, save the task prompt verbatim to
     docs/ai_prompts/, and append follow-up prompts as they come.

Finally: run the full pytest, `pytest -m "not snapshot"` and pyflakes. Show me the list of
docs/ai_prompts/ files written and anything you couldn't find. Don't merge.
```

**Claude's reply, in one line:** Made every path in manifests, execution logs and reports relative to the project root and regenerated evidence/ (CSVs unchanged apart from run IDs), with a test against absolute paths; untracked the Office lock files and .DS_Store; marked the tests that pin today's results `snapshot` (measured under the ten RULE_CHANGES.md changes, `pytest -m "not snapshot"` passes under each); filled docs/ai_prompts/ from the session transcripts; updated CLAUDE.md.
