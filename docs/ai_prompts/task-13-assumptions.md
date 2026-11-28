# Task 13: Final ASSUMPTIONS.md edits

Branch `task-13-assumptions`. What was done and corrected: [AI_USAGE_LOG.md, Task 13](../../AI_USAGE_LOG.md).

## Task prompt (to Claude Code, 2026-11-28 17:08 UTC)

Saved at the start of the session. The message was pasted as two parts; both are given here, in order.

```text
Final ASSUMPTIONS.md edits (no code changes):
1. #146: remove the sentence saying evidence manifests and logs contain absolute paths; #147
   replaced that behaviour. Make sure evidence/ was regenerated after #147 and say so.
2. #43 heading: "decided in Task 3, built in Tasks 7 and 9" (the hold is #91, the posting date
   is #114).
3. #92: remove "Task 8's duplicate key may replace this comparison." (#110 says it wasn't).
4. Add a new entry under Pipeline: documents are processed in file-name order, and each
   entered document counts for the ones after it. Consequence: in run 1, 0001 is checked
   before the 0011 credit, so it is over the PO by $3,552.07; on the rerun the credit is in
   the ledger and it is over by $1,392.07. Explain why file-name order was chosen
   (deterministic, reproducible) and that another order would change only these in-run
   balances, never which documents are held.
5. Add a "Read this first" section at the top: about 12 one-line items, the decisions that
   change results, each linking to its entry number: #1, #2, #8/#83, #27, #43, #80/#81, #84,
   #99, #103, #113, #115, #143/#144 and the new processing-order entry.
Check that every "#N" cross-reference still points to the right entry. Commit, don't merge.
```

```text
Do not renumber any existing entry. Give the new processing-order entry the next free number
(#149) and place it at the end of the Pipeline section or the end of the file; numbers don't
need to be in order. Don't change any file other than ASSUMPTIONS.md, AI_USAGE_LOG.md,
docs/ai_prompts/ and, only if the evidence turns out stale, evidence/. List every file you
changed.
```

## Follow-up 1 (2026-11-28 17:14 UTC)

```text
merge it to main and push, delete this branch
```

**Claude's reply, in one line:** Logged this follow-up, merged `task-13-assumptions` into `main` with a merge commit, pushed `main`, and deleted the branch (it was never pushed, so only the local copy existed).
