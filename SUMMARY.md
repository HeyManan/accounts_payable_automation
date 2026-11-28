# Summary: AP automation for Hillpointe

**Approach.** AI reads the documents, and plain code makes the decisions. An LLM (Claude)
turns each invoice PDF into a strict JSON record of what is printed, and that is its only
job. Matching, every policy check, duplicates, coding, approvals and routing are
deterministic Python, driven by `config/rules.yaml` and the master data workbook, so a rule
change is a config edit and the same inputs always give the same output. An append-only
ledger records every processed document, so reruns never enter a bill twice. Batch 01 gives
7 documents entered, 8 held. The rerun gives 0 entered, 9 DUP. Batch 02 gives 2 entered
(one is the revised 0018) and 3 DUP ([evidence](evidence/README.md)).

**Checks that keep it accurate.**
- *Extraction is verified, not trusted.* Lines add up to the subtotal, and subtotal + tax
  = total. The pay application math (1 + 2 = 3, retainage, previous certificates, payment
  due) and the lien waiver amount are checked. The invoice number, references and total
  must actually appear in the PDF text. Any failure holds the document (confidence low).
  Scans and unreadable files are held with the reason.
- *Reference data is validated before use.* PO lines must sum to the total, change orders
  to the revised contract, and allocations to 100%. Vendors, projects and cost codes must
  exist. A failing PO is marked unusable, and the hold names the reason.
- *Every policy check reports, with its numbers.* The exception log lists every reason
  ("over the PO by $3,552.07, more than the $500.00 tolerance"), the route, and a
  confidence that names any judgment call.
- *The whole import file is validated before anything is written*: required fields, lines
  tie to totals, no forbidden GL, job-cost fields complete. Any failure stops the run, and
  nothing reaches the ledger.
- *Reproducible.* Each manifest records file, config, prompt and code hashes. A rerun from
  the cache gives the same files, identical apart from the run IDs, and a test replays the
  evidence and compares it. 973 tests, none of which calls the AI.

**What still needs a person.**
- *Every hold*, at its route: Project Manager (NOPO, OVERPO, UNAPPCO), Construction
  Compliance (LIEN, COI), Vendor Master team (NEWVEND), Treasury (BANKCHG, a call-back to
  the number on file), AP Manager (DUP, OTHER).
- *The judgment calls* ([ASSUMPTIONS.md](ASSUMPTIONS.md)), each flagged in the log:
  a PO suggested for a no-PO invoice (0012, #78); a category inferred for routing (#80);
  fuzzy vendor-name matches (#73); a near-duplicate with the same digits and another amount
  (#99); a revision of an entered invoice, where an adjustment may be needed (#103);
  future-dated bills, held rather than posted to October (#43); COI checked on every bill,
  not only pay applications (#84); bill-to corrections, entered with an INFO note (#83);
  scanned PDFs, held for comparison with the image (#143).
- *The approvals.* The tool names the approvers per the matrix and why. People approve.

**Time comparison (an estimate, not measured).** Per-invoice manual effort, as assumed:

| Step | Manual (min) | With the tool |
|---|---|---|
| Read the invoice, find vendor, numbers, lines | 2 | AI, ~6 s per document (measured, Task 5) |
| Find and check the PO or subcontract, balance, change orders | 3 | code, under a second per batch |
| Code GL, entity, project, cost code, tax, retainage, allocation | 3 | code |
| Duplicate check in Intacct / Entrata | 1.5 | code (history + ledger) |
| Key the bill into Intacct / Entrata | 3 | upload one file (~5 min per batch) |
| **Total per invoice** | **~12.5** | |

For Batch 01 (15 documents), doing it by hand takes about 3 hours. With the tool, the run
takes about 2 minutes. A person then reads the 8 holds and forwards them (~2 min each),
spot-checks the 7 entered bills (~1 min each) and uploads the import (~5 min): about **30
minutes, roughly 80% less**. Pay applications and allocated invoices take longer by hand,
so the saving is larger there. **AI cost**, measured in the Task 5 live run: $1.03 for
the 20 invoices (19 API calls), about **$0.05 per invoice**. Reruns cost nothing.

**What I'd build next.**
1. Pre-LLM duplicate checks (file hash, text fingerprint): catch a resent PDF before an AI call.
2. Prompt caching, and a cheaper model for clean text-layer invoices.
3. An LLM fallback for unfamiliar PO and contract layouts, validated by the same checks.
4. Read the bill history from Intacct and Entrata directly instead of an export.
5. Mailbox intake: pull invoices from the AP inbox into batch folders.
6. A review screen or API over the exception log: approve, reroute, release a hold.
7. A shared database for the ledger, so several people can run it safely.
