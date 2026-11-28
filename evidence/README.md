# Rerun evidence

Three runs, from a clean start, showing that nothing is entered twice:

| Run | Folder | Inbox | What it shows |
|---|---|---|---|
| 1 | [`20261128T162504Z_batch01/`](20261128T162504Z_batch01/) | Batch 01 (15 documents) | The first processing: import file, Entrata handoff, exception log, approvals |
| 2 | [`20261128T162507Z_batch01_rerun/`](20261128T162507Z_batch01_rerun/) | Batch 01 again | Nothing is entered a second time |
| 3 | [`20261128T162509Z_batch02/`](20261128T162509Z_batch02/) | Batch 02 (5 documents) | Resent copies and a reprint are caught; new and revised invoices are entered |

[`ledger/`](ledger/) holds a copy of the ledger (the record of processed documents) after
each run.

**How they were made.** On commit `4683dac`, with a clean working tree (every manifest says
`git_dirty: false`), using the committed extraction cache and no API key:

```bash
ap-reset-state --confirm
ap-run --inbox input_batches/Invoice_Batch_01       --label batch01       --offline
ap-run --inbox input_batches/Invoice_Batch_01       --label batch01_rerun --offline
ap-run --inbox input_batches/Invoice_Batch_02_Rerun --label batch02       --offline
```

Each run made 0 LLM calls (every document came from `cache/`) and took about 1.5 seconds.
Every path in the manifests and execution logs is relative to the project root
(`input_batches/Invoice_Batch_01`, `state/ledger.json`), so nothing names the machine they
ran on.
To reproduce them, see [Reproducing the evidence](../README.md#reproduce-the-evidence-offline-no-api-key)
in the main README. The CSVs come out identical, apart from the run IDs, which contain the
start time.

## Files in each run folder

| File | What it is |
|---|---|
| `intacct_import.csv` | The Sage Intacct bill import, in the template's column order. Upload as is |
| `entrata_handoff.csv` | Stabilized-community invoices for Property Accounting to enter in Entrata |
| `exception_log.csv` | One `HOLD` row per document not entered (codes, every reason, route, confidence) and one `INFO` row per entered document with a note |
| `approvals.csv` | The required approvers of every document entered, and why any additional approver is needed |
| `ap_import.xlsx` | The import template with both tabs filled (same rows as the CSVs) |
| `manifest.json` | What went in (each file's SHA-256), under which config and code (hashes, git commit), and the counts |
| `execution_log.jsonl` | One line per step per document: extraction, matching, rules, duplicates, coding, decision |

## Run 1: Batch 01 (empty ledger)

**Entered: 7.** Sage Intacct: 6 bills, 11 lines. Entrata: 1 row.

| File | Vendor | Invoice | Amount | Where |
|---|---|---|---|---|
| 0002 | LedgerLoop Software | LL-2026-1184 | 4,682.25 | Intacct, split 40/35/25 across HCM / HPC / HPM, plus a one-time service line to HCM 65010 |
| 0003 | Gulfline Concrete | GCP-0303 (pay app 3) | 133,650.00 | Intacct: gross 148,500.00 and retainage −14,850.00 to 20500. Needs VP Construction too |
| 0005 | Coastal Site Services | CSS-88502 | 1,240.00 | Intacct |
| 0008 | Magnolia Pool Services | MPS-4471 | 1,475.00 | Entrata, Pointe Grand Athens, GL 6200-0085 |
| 0010 | Ridgeway Equipment | RER-77310 | 7,068.60 | Intacct, 2 lines (tax split by line) |
| 0011 | Pinecrest Building Supply | CM-PBS-604102 (credit) | −2,160.00 | Intacct Adjustment. AP Manager review |
| 0014 | Copperline Plumbing | 55388 | 8,081.71 | Intacct. INFO: addressed to Hillpointe, LLC, posted to HPC per its PO |

**Held: 8.**

| File | Codes | Why (short) | Route |
|---|---|---|---|
| 0001 | OVERPO | $3,552.07 over PO2410315-008, more than the $500 tolerance | Project Manager and Supply Chain |
| 0004 | NEWVEND, OTHER | Brightline is not in the vendor master; no PO; bill-to "Hillpointe Development" is not a Hillpointe entity | Vendor Master team |
| 0006 | BANKCHG | Asks to change bank details; remit address, phone and account differ from the vendor master | Treasury |
| 0007 | DUP | Already in Sage Intacct as AP-260922 | AP Manager |
| 0009 | UNAPPCO, LIEN | Bills change order 2, still pending; no lien waiver | Project Manager; return to subcontractor |
| 0012 | NOPO | No PO printed; suggests PO241088-022 for the PM to confirm (confidence medium) | Project Manager |
| 0013 | LIEN, COI | Lien waiver "to follow"; COI expired 09/15/2026 | Construction Compliance |
| 0015 | DUP | INV-20417 is history bill 20417 (AP-260917) | AP Manager |

**Duplicates: 2** (0007, 0015, both against the bill history).

## Run 2: Batch 01 again

**Entered: 0.** The Intacct and Entrata files have a header and no rows: that empty import
file is the evidence that nothing was entered twice.

**Held: 15.**

| Files | Codes | Why |
|---|---|---|
| 0002, 0003, 0005, 0008, 0010, 0011, 0014 | DUP | Entered in run 1 (found in the ledger; same file, same vendor and invoice number) |
| 0007, 0015 | DUP | Still in the bill history, as in run 1 |
| 0001 | OVERPO | Now over by $1,392.07, not $3,552.07: the 0011 credit entered in run 1 lowered the PO's billed total |
| 0004, 0006, 0009, 0012, 0013 | as in run 1 | Every check runs again; each reason also says "previously held in run 20261128T162504Z_batch01 for ..." |

**Duplicates: 9.**

## Run 3: Batch 02

**Entered: 2** (Sage Intacct, 2 bills, 2 lines). **Held: 3. Duplicates: 3.**

| File | Vendor / invoice | Result | Why |
|---|---|---|---|
| 0016 | Coastal CSS-88611, $2,180.00 | Entered | A new invoice, on PO241088-009 |
| 0017 | Ridgeway RER-77310, $7,068.60 | DUP | A REPRINT of 0010 (entered in run 1). Different file, same vendor and invoice number |
| 0018 | Harbor Point HPA-31877 (REVISED), $16,948.80 | Entered | The revision of 0012, now on PO241088-022. Not a duplicate, because the original was only held, never entered. INFO row says so |
| 0019 | Gulfline GCP-0303 | DUP | Byte-for-byte the same file as 0003 |
| 0020 | Coastal CSS-88502, $1,240.00 | DUP | A PAST DUE copy of 0005 |

## How duplicate detection works

Before anything is entered, every document is compared with three lists of bills already
processed:

1. **The bill history**: `Previously_Entered_Bills.xlsx`, what is already in Sage Intacct
   and Entrata.
2. **The ledger**: every document this tool has processed in earlier runs, entered or held
   (below).
3. **This run**: documents decided earlier in the same run, so a second copy in the same
   inbox is caught too.

A document is a **duplicate (DUP, to the AP Manager)** when an entered bill has:

- **The same vendor and the same invoice number, after normalizing.** Normalizing ignores
  case, spaces and separators (`-`, `/`, `.`, `#`, `_`) and drops generic prefixes such as
  `INV` or `INVOICE`, so `INV-20417`, `inv 20417` and `20417` are the same number. Merged
  vendors count as one (V1092 bills count as V1002's). Another vendor with the same number
  is not a duplicate.
- **Or the exact same file** (same SHA-256 fingerprint), whatever was read from it.
- **Or the same digits** (`CSS-088502` and `CSS-88502`) **and the same amount.** Same digits
  with a different amount is held OTHER as a "possible duplicate", for a person to decide.

Resent and revised documents:

- A **resent copy, REPRINT or PAST DUE notice** is an ordinary duplicate. Stamps never make
  a document new.
- A **REVISED invoice** (it says so, or names the invoice it replaces) is a duplicate only
  if its original was entered. The AP Manager then decides whether an adjustment is needed.
  If the original was only held or never seen, the revision is checked as a new document
  (0018 above).
- A document that was **only held** before is not a duplicate: every check runs again, and
  the exception log notes "previously held in run ... for ...".

Rules that are config: the separators and prefixes are in `config/rules.yaml`
`duplicates.invoice_number`, and the vendor merges are in `vendors.merged_into`.

## Where the record of processed invoices lives

**`state/ledger.json`** in the project folder (`settings.yaml`: `outputs.state_dir` +
`outputs.ledger_file`).

- One record per processed document: vendor, invoice number as printed and normalized,
  amount, status (ENTERED or HELD), exception codes, run ID, file name and SHA-256, and
  what it billed against (PO or subcontract, with the amount).
- It is append-only. A record is never edited or removed. A later DUP hold of a resend
  never undoes the earlier entry.
- It is written atomically, and only after a run's output files are saved. A run that
  fails writes nothing to it.
- `ap-reset-state --confirm` starts over by renaming it to a dated backup in the same
  folder. It is never deleted.

The snapshots in [`ledger/`](ledger/) show it growing: 15 records after run 1 (7 entered,
8 held), 30 after run 2 (15 more, all held), 35 after run 3 (2 entered, 3 held).
