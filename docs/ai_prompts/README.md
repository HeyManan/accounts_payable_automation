# AI prompts

The prompts used to build this project, one file per task, plus the brainstorming chat in
which the tasks were planned and the prompts drafted. What the AI did with each prompt, and
what was corrected, is in [AI_USAGE_LOG.md](../../AI_USAGE_LOG.md).

Tasks 1 to 12 were taken verbatim from the Claude Code session transcripts: every prompt
typed or pasted in that task's session, with its time (UTC), and a one-line summary of
Claude's reply after each follow-up. Left out: system reminders, tool calls and their
output, file contents. A scan for keys, tokens, email addresses and absolute paths found
none to remove. One session per task, except Task 3, whose prompt was sent twice (the first
session stopped after one line). The session before Task 1, which drafted CLAUDE.md, is not
a task and has no file here. The brainstorming chat is a separate tool, so it is still a
placeholder.

The extraction prompts the tool itself sends to the model at run time are not here. They
are code, in [`src/ap_automation/prompts/`](../../src/ap_automation/prompts/).

| Task | Prompt file | Branch |
|---|---|---|
| (planning) | [Brainstorming and prompt drafting](brainstorming.md) | |
| 1 | [Project setup and configuration](task-01-config.md) | `task-01-config` |
| 2 | [Shared data models](task-02-models.md) | `task-02-models` |
| 3 | [Reference data loader](task-03-reference.md) | `task-03-reference` |
| 4 | [PO and contract index](task-04-po-index.md) | `task-04-po-index` |
| 5 | [LLM invoice extraction](task-05-extraction.md) | `task-05-extraction` |
| 6 | [Invoice matching](task-06-matching.md) | `task-06-matching` |
| 7 | [Rule checks](task-07-rules.md) | `task-07-rules` |
| 8 | [Duplicate check and ledger](task-08-dedupe-ledger.md) | `task-08-dedupe-ledger` |
| 9 | [Bill coding and approvals](task-09-coding.md) | `task-09-coding` |
| 10 | [Deliverable file writers](task-10-outputs.md) | `task-10-outputs` |
| 11 | [End-to-end pipeline and CLI](task-11-pipeline.md) | `task-11-pipeline` |
| 12 | [Submission package and live-session readiness](task-12-submission.md) | `task-12-submission` |

Standing instructions given to Claude Code in every session: [CLAUDE.md](../../CLAUDE.md).
