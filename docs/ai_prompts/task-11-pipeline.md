# Task 11: End-to-end pipeline and CLI

Branch `task-11-pipeline`. What was built and corrected: [AI_USAGE_LOG.md, Task 11](../../AI_USAGE_LOG.md).

Taken from the Claude Code session transcript (session `b3539f3c`): the prompts as sent, verbatim. Times are UTC. The summaries of Claude's replies are one line each.

## Task prompt (2026-11-28 04:29 UTC)

```text
Read CLAUDE.md, README.md and ASSUMPTIONS.md, and look at all of src/ap_automation/core/ before
starting. Work on a new branch `task-11-pipeline` from main.

This is Task 11: the pipeline and CLI. Wire the existing modules into one run that takes an inbox
folder and produces the run folder, then updates the ledger. Use the existing functions as they
are. If one truly needs a change, keep it small and explain it in ASSUMPTIONS.

Build src/ap_automation/core/pipeline.py (no printing; returns a RunResult) and the CLI in
src/ap_automation/cli.py (thin: parses arguments, calls the pipeline, prints a summary).

1. Commands
   - ap-run --inbox <folder> [--label <name>] [--settings] [--rules] [--offline]
       --offline: use only cached extractions; a document with no cache entry is held OTHER
       ("not extracted: offline run") instead of calling the API.
   - ap-reset-state --confirm: reset the ledger with a backup (Task 8's reset). Without
     --confirm, refuse and explain. It never deletes the extraction cache, input files or past
     run folders.
   - ap-runs: list past runs from their manifests (date, label, inbox, entered / Entrata /
     held / duplicate counts).
   - Exit code 0 when the run completes (holds are normal results). Non-zero only when the run
     stops (bad config, structural reference data error, output validation failure).

2. Run setup (stop the run with a clear message if any of these fail)
   - Load and validate config. run_id = timestamp + label. Create runs/<run_id>/; never
     overwrite an existing folder.
   - Execution logger writing to the run folder.
   - Load reference data (Task 3); log the warnings.
   - Sync the PO index (Task 4); log the counts and warnings.
   - Load the ledger and build PriorBillings (Task 8): history + ledger + an in-run list.

3. Per document: PDFs from the inbox (invoice_glob, lock files ignored), sorted by file name
   - Extract (Task 5, cache first). No extraction → the issues become a hold.
   - Match (Task 6).
   - run_checks (Task 7) with prior.for_document(invoice, match), so a resend isn't checked
     against its own earlier entry.
   - check_duplicate (Task 8), added to the check list before summarize.
   - summarize → hold codes, routes, primary route, confidence.
   - No HOLD → code_document (Task 9). A CodingError becomes a HOLD check (OTHER, with its
     reason), then summarize again.
   - Build the Decision, including doc_type and approval_basis (Task 10 added these).
   - If entered, add it to PriorBillings' in-run list immediately, so later documents in the
     same run see it (OVERPO balances, duplicates within one batch).
   - An unexpected exception for one document must not stop the run: hold it OTHER
     ("processing error: <message>"), log the traceback, and continue.

4. Finish
   - write_outputs (Task 10). If it fails, stop: write no ledger records and mark the run
     failed in the manifest.
   - Only after the outputs are saved, append ledger records: ENTERED for entered documents
     (with what they billed against), HELD for held ones.
   - manifest.json in the run folder: run_id, label, start and end time, inbox path, every input
     file with its SHA-256, hashes of settings.yaml, rules.yaml and the extraction prompt, model
     name, code version (git commit if available), counts (Intacct bills and lines, Entrata rows,
     held by code, duplicates, INFO notes), LLM calls, cache hits and tokens, ledger records added.
   - The CLI prints a short summary: counts, the run folder path and the files written.

5. End-to-end test with no API calls (tests/test_pipeline.py)
   Seed a temporary cache from tests/fixtures/extracted/, use temporary state and runs folders,
   and run the demo sequence with --offline. Point the inbox at the real input batch folders.
   - Run 1, Batch 01:
     Intacct: 0002, 0003, 0005, 0010, 0011, 0014 (11 lines) · Entrata: 0008
     Held: 0001 OVERPO (over by $3,552.07), 0004 NEWVEND; OTHER, 0006 BANKCHG, 0007 DUP,
     0009 UNAPPCO; LIEN, 0012 NOPO (suggests PO241088-022), 0013 LIEN; COI, 0015 DUP
     INFO: 0014 bill-to correction
   - Run 2, Batch 01 again:
     intacct_import.csv and entrata_handoff.csv have headers only.
     DUP: 0002, 0003, 0005, 0007, 0008, 0010, 0011, 0014, 0015.
     Still held, with a "previously held" note: 0004, 0006, 0009, 0012, 0013, and 0001, now over
     by $1,392.07 because the 0011 credit from run 1 counts.
   - Run 3, Batch 02:
     Intacct: 0016, 0018 · DUP: 0017 (of 0010), 0019 (of 0003), 0020 (of 0005).
   - Also: the ledger after each run has the expected ENTERED and HELD records; each manifest has
     correct counts and hashes; a run whose output validation fails writes no ledger records; a
     document that raises an unexpected error is held and the others still process; ap-reset-state
     without --confirm does nothing.

6. Real run (once, after the tests pass)
   Using the project's real state folder and the existing extraction cache: ap-reset-state
   --confirm, then ap-run Batch 01 (label batch01), ap-run Batch 01 again (label batch01_rerun),
   ap-run Batch 02 (label batch02). Confirm the results match the test, and report the three run
   folders and anything that differs. Don't commit the runs or state folders. Task 12 handles the
   evidence.

Done when: pytest passes and the real demo sequence gives the expected results. Update README.md
(how to run, the three commands, the demo sequence, what each run folder contains, how to reset),
add assumptions under "Pipeline (Task 11)" in ASSUMPTIONS.md, add an AI_USAGE_LOG.md entry, and
commit following the commit rules in CLAUDE.md. Don't merge.
```

## Follow-up 1 (2026-11-28 04:46 UTC)

```text
Small follow-up before merging task-11-pipeline: require ANTHROPIC_API_KEY only when an
extraction actually needs the API (the first cache miss), not at run start. A fully cached run
without --offline must succeed with no key. A cache miss with no key holds that document OTHER
("not extracted: ANTHROPIC_API_KEY not set") and the run continues, like an offline miss. Add
tests for both cases, update ASSUMPTIONS, run pytest and commit. Don't merge.
```

**Claude's reply, in one line:** The API key is now needed only at the first cache miss: a fully cached run works without it, and a miss with no key holds that document OTHER; three tests; ASSUMPTIONS #134 rewritten; 905 tests pass.
