# Changing a rule

Every business rule is a value in a file, not in the code:

| What | Where |
|---|---|
| Policy values: tolerances, approval thresholds, exception codes and routes, which checks apply to what, coding keywords | `config/rules.yaml` |
| Master data: vendors, projects and approvers, GL lists, cost codes, the allocation %, which period is open | `ground_truth/Reference_Data/Hillpointe_Master_Data.xlsx` (read at every run) |
| How documents and files are read and written: paths, sheet and column names, templates, text formats | `config/settings.yaml` |

Every change below has a test in `tests/test_rule_changes.py`. The test applies the change
to a temporary copy of the file, runs the real pipeline on the invoices offline, and checks
the effect against a run with the committed config. The tests never touch the real files.

## How to make a change

1. **Edit the value.** In `rules.yaml`, money is a quoted string with cents
   (`"5000.00"`). An unquoted number is rejected, because decimals must be exact.
2. **Check it:** `ap-runs`. It loads and validates the config and prints the past runs. A
   mistake stops it with the key named, for example:
   ```
   config error: invalid config in rules.yaml:
     - po_matching.over_po_tolerance: Value error, money must be a quoted string such as '5000.00', not a float
   ```
3. **See the effect.** The ledger remembers what was already processed, so running the
   same batch again only shows DUP holds. To see what the rule change does, start over from
   the bill history and rerun:
   ```bash
   ap-reset-state --confirm                  # the ledger is renamed to a backup, not deleted
   ap-run --inbox input_batches/Invoice_Batch_01 --label batch01_newrule --offline
   diff evidence/20261128T162504Z_batch01/exception_log.csv runs/*_batch01_newrule/exception_log.csv
   ```
   A new inbox needs no reset: `ap-run --inbox path/to/new_batch` applies the new rule.
4. **Run the tests that must still pass:**
   ```bash
   pytest -m "not snapshot"      # must pass after any change on this page
   pytest                        # everything; the snapshot tests fail on purpose after a change
   ```
   Tests marked `snapshot` (registered in `pyproject.toml`) pin *today's* expected result on
   the 20 sample invoices under the committed `rules.yaml` and workbook: which documents
   are held and why, routes, approvers, splits, dates, and the committed evidence. After a
   real change they fail on purpose, and their messages name the documents and values that
   moved. That shows the change took effect. It does not mean something is broken. All the
   other tests (code behavior, validation, file formats, robustness) must still pass.
   **Checked:** each of the ten changes below was applied to the real files of a fresh
   clone, and `pytest -m "not snapshot"` passed every time (820 tests). With the tolerance
   at $5,000, the full `pytest` had 36 snapshot failures: 0001 is now entered, and every
   count, file and reason that included it moved. The rehearsal tests in `tests/test_rule_changes.py` are snapshot tests too,
   because each compares with the committed config, so run `pytest -m snapshot` *before*
   editing the real file. If the change is permanent, update the pinned expectations and
   regenerate `evidence/`.

To undo a reset, rename `state/ledger.<timestamp>.bak.json` back to `state/ledger.json`.

## The likely changes

The effects below are on the 20 invoices of Batch 01 and 02 (run 1 = Batch 01 on an
empty ledger). Everything not mentioned stays exactly the same.

### Over-PO tolerance $500 → $5,000

`config/rules.yaml`, `po_matching.over_po_tolerance`:

```yaml
over_po_tolerance: "500.00"    # before
over_po_tolerance: "5000.00"   # after
```

**Effect.** 0001 Pinecrest PBS-604418 ($15,102.07) is $3,552.07 over PO2410315-008, now
within the tolerance. It is **entered** (one Intacct line, 50000, 15102.07; approver
Project Manager, Pointe Grand Columbia) instead of held OVERPO. No other invoice is over a
PO. Test: `test_over_po_tolerance_5000_enters_0001`.

### VP Construction threshold $100,000 → $150,000

`config/rules.yaml`, `approvals.construction.additional[0].threshold` (the
`VP Construction` entry):

```yaml
- {title: VP Construction, threshold: "100000.00", basis: gross_work}   # before
- {title: VP Construction, threshold: "150000.00", basis: gross_work}   # after
```

**Effect.** 0003 Gulfline pay app GCP-0303 bills gross work of $148,500.00, which no
longer exceeds the threshold. In `approvals.csv` its approvers become "Project Manager,
Pointe Grand Columbia" only, and the Additional Approver Basis is blank. The import file
does not change (approvers are not an Intacct column). Test:
`test_vp_construction_threshold_150000_drops_the_vp_on_0003`.

The other thresholds work the same way: `approvals.stabilized.additional[0].threshold`
(Regional Property Manager, $5,000) and `approvals.corporate.additional[0].threshold` (CFO,
$25,000). "Exceeds" means strictly greater.

### Future-dated bills: hold ↔ post to the open period

`config/rules.yaml`, `periods.future_dated_action`:

```yaml
future_dated_action: hold           # before (default): held OTHER, AP Manager, confidence medium
future_dated_action: post_to_open   # after: entered, posted on the first day of the open period
```

**Effect on the 20 invoices: none.** None is dated in a Future period (November 2026). On
a bill dated 11/02/2026: with `hold` it is held OTHER "bill date 11/02/2026 is in November
2026, a Future period ..."; with `post_to_open` it is entered with GL_POSTING_DATE
10/01/2026 and its due date counted from the bill date. Tests:
`test_future_dated_action_on_a_november_bill`,
`test_future_dated_action_alone_changes_nothing_on_the_20`.

### Allocation 40/35/25 → 50/30/20

Workbook, **Allocation_Table** tab, the `Allocation %` column:

| ENTITY_ID | before | after |
|---|---|---|
| HCM | 40% | 50% |
| HPC | 35% | 30% |
| HPM | 25% | 20% |

The shares must still add up to 100%, or the run stops with a message naming the tab.
Update the Total row too (a Total that disagrees is only a warning).

**Effect.** 0002 LedgerLoop LL-2026-1184: the subscription $3,632.25 is split HCM
$1,816.12, HPC $1,089.68, HPM $726.45 (was 1,452.90 / 1,271.29 / 908.06). The rounding
cent goes to HCM (`rounding.allocation_difference_to_entity`). The one-time
implementation line (HCM, 65010, $1,050.00) and the bill total $4,682.25 do not change. The
line memos say "50% HCM share: ...". Test:
`test_allocation_50_30_20_changes_the_0002_split_not_its_total`.

### Route change for an exception code (BANKCHG → "Treasury and AP Manager")

`config/rules.yaml`, `exception_codes.bank_change.route`:

```yaml
route: Treasury                   # before
route: Treasury and AP Manager    # after
```

**Effect.** 0006 Sterling SGP-11092 is still held BANKCHG, now with Primary Route and All
Routes "Treasury and AP Manager". Every exception code has a `route` (and a `code`, which
must stay unique). To change which route is *primary* for a document with several codes,
reorder `route_priority`. Test: `test_route_change_for_bankchg`.

### COI check: every bill ↔ pay applications only

`config/rules.yaml`, `coi.applies_to`:

```yaml
applies_to: all                # before: every bill and pay application (COI "N/A" passes)
applies_to: pay_applications   # after: subcontractor pay applications only (the §5 heading)
```

**Effect on the 20 invoices: none.** The only COI failure, 0013 Tri County (expired
09/15/2026), is a pay application, so it stays held LIEN + COI, and every other vendor's
COI is current. The switch matters for a supplier with an expired COI. With V1003
Coastal's COI set to 09/30/2026, its invoice 0005 (dated 10/01/2026) is held COI under
`all` and entered under `pay_applications`. Tests:
`test_coi_applies_to_pay_applications_changes_nothing_on_the_20`,
`test_coi_applies_to_with_an_expired_supplier_coi`.

(`lien_waiver.applies_to` works the same way: `pay_applications` today, `all` to require
waivers on invoices too.)

### October closed, November open

Workbook, **Periods** tab, the `Status` column:

| Period | before | after |
|---|---|---|
| October 2026 | Open | Closed |
| November 2026 | Future | Open |

Exactly one period must be Open.

**Effect.** Every entered bill is dated September or October, now closed periods, so
every GL_POSTING_DATE becomes **11/01/2026**, and so does the Entrata Post Month of 0008.
Bill dates, due dates (counted from the bill date), amounts, codes and holds do not
change. A bill dated in November would now post on its own date. A bill dated in December
would be held, because December is not on the Periods tab. Test:
`test_october_closed_november_open_moves_posting_dates`.

### A new Entrata GL keyword

`config/rules.yaml`, `coding.entrata_gl_keywords`: add an entry (or a word to an existing
entry):

```yaml
entrata_gl_keywords:
  - {gl: "6200-0055", keywords: [grounds, landscaping, lawn]}
  - {gl: "6200-0075", keywords: [pest]}
  - {gl: "6200-0085", keywords: [pool]}
  - {gl: "6300-0095", keywords: [irrigation]}     # added
```

The GL must be on the workbook's GL_Entrata tab. The keywords are matched against the
service agreement's fee component, or its scope, never against the invoice's own wording.

**Effect on the 20 invoices: none.** No agreement mentions irrigation. An agreement fee
component that says "Irrigation ..." now codes to 6300-0095 instead of being held "no
Entrata GL keyword". **Watch for overlaps.** A keyword that also appears in another
service's text makes that service match two GLs, and the invoice is held. For example,
adding `maintenance` to 6300-0160 holds 0008 OTHER: "SA-PGATH-2026 scope 'Pool and spa
maintenance ...' matches several Entrata GLs". To move pool service to another GL, change
that entry's `gl` instead. Tests: `test_new_entrata_gl_keyword`,
`test_entrata_keyword_that_overlaps_holds_the_invoice`.

### Adding a vendor to the vendor master

Workbook, **Vendors** tab: add a row, with the details as the vendor's own documents print
them. For 0004:

| Column | Value |
|---|---|
| VENDOR_ID | V1015 |
| Vendor Name | Brightline Landscape Design LLC |
| Status | Active |
| Vendor Type | Service: Site |
| Terms | Net 30 |
| Remit Address | 77 Gloucester St, Brunswick, GA 31520 |
| Phone of Record | (912) 555-0131 |
| Bank Acct Last 4 | the 4 digits Treasury verified |
| COI Expiration | the certificate's date (or N/A where insurance does not apply) |
| 1099, W9 on File, Lien Waiver Required | Y / N |

**Effect.** 0004 BLD-1007 is matched to V1015 and is **no longer held NEWVEND**. It is
still held OTHER (AP Manager): it prints no PO, and it is addressed to "Hillpointe
Development", which is not a Hillpointe legal entity. Every field matters. A remit
address, phone or bank last 4 that differs from the invoice, or is blank, is a BANKCHG
hold. Blank Terms is an OTHER hold. A blank COI is a COI hold. Tests:
`test_adding_the_vendor_clears_newvend_on_0004`,
`test_adding_a_vendor_with_other_contact_details_holds_bankchg`.

## Other changes (quick reference)

| Change | Edit |
|---|---|
| Rename an exception code | `exception_codes.<purpose>.code` (codes must stay unique) |
| Service agreement fee tolerance | `po_matching.service_agreement_fee_tolerance` (`"0.00"` = exact) |
| Allocation rounding to another entity | `rounding.allocation_difference_to_entity` |
| Round half-even instead of half-up | `rounding.mode: ROUND_HALF_EVEN` |
| Corporate invoices must also have a PO | `categories.corporate.requires_purchase_doc: true` |
| Pick a different primary route first | reorder `route_priority` |
| Require lien waivers on invoices too | `lien_waiver.applies_to: all` |
| Stop holding for phone differences | remove `phone` from `bank_change.compare` |
| Hold bills whose vendor has no W9 on file | `vendors.coding_fields: [terms, w9_on_file]` |
| Another generic invoice number prefix or separator | `duplicates.invoice_number.generic_prefixes` / `separators` |
| Record another vendor merge | `vendors.merged_into: {<retired ID>: <surviving ID>}` |
| A new vendor term (Net 60) | add `Net 60: 60` to `coding.term_days` |
| Another one-time service word (shared software) | `coding.one_time_service_keywords` |
| Another shared-software vendor type | `coding.shared_software_vendor_types` |
| Move the retainage line to another GL | `gl.retainage_account` |
| Send a matching issue to another exception | `match_issue_exceptions.default.<issue kind>: <exception key>` |
| A workbook column was renamed | `inputs.master_data.columns.<sheet>.<field>` in `settings.yaml` |
| A PO / contract template label changed | `inputs.contract_layout.<template>.fields.<field>` in `settings.yaml` |
| Change a description or line memo | `coding.descriptions` / `coding.line_memos` in `settings.yaml` |
| Rename an output file or report column | `outputs.files` / `reports.*_columns` in `settings.yaml` |
| Add a BOM so Excel opens the CSVs as UTF-8 | `reports.csv_encoding: utf-8-sig` in `settings.yaml` |
| New project, cost code, GL account, approver | the master data workbook |

## A new kind of rule

When the request is a check that does not exist yet, it takes three edits: the check in
`src/ap_automation/core/rules.py`, its settings in `config/rules.yaml` (validated in
`src/ap_automation/config.py`), and a test. Worked example, already built and **off** as
committed: *"hold any bill over $X from a vendor of type Y"*.

### 1. The settings (`config/rules.yaml` + `config.py`)

```yaml
# config/rules.yaml
vendor_type_limits: []        # off; to turn it on:
# vendor_type_limits:
#   - {vendor_types: ["Supplier: Equipment"], threshold: "5000.00", exception: other}
```

```python
# src/ap_automation/config.py
class VendorTypeLimit(_StrictModel):
    vendor_types: Keywords     # Vendors tab Vendor Type values, case ignored
    threshold: Money           # held when the bill total is strictly greater
    exception: Annotated[str, AfterValidator(_exception_key)]   # an exception_codes key

class Rules(_StrictModel):
    ...
    vendor_type_limits: list[VendorTypeLimit]
```

Every key is required and validated. A typo, a float, an empty list of types or an
unknown exception key stops `ap-runs` with the key named.

### 2. The check (`src/ap_automation/core/rules.py`)

A check is a function that takes the `CheckContext` (the invoice, the match, the vendor
master record, the purchase document, prior billings, the config) and returns one
`CheckResult` or a list. Use the helpers so the exception log reads like the other
checks:

| Helper | Meaning |
|---|---|
| `passed(check, reason)` | nothing to report |
| `hold(check, key, reason, **numbers)` | not entered; `key` is an `exception_codes` purpose key |
| `info(check, reason)` | entered, with a note in the exception log |
| `not_applicable(check, why)` / `not_checked(check, why)` | does not apply / another check already holds it |

```python
VENDOR_TYPE_LIMIT = "vendor_type_limit"          # the check's name, at the top of rules.py

def check_vendor_type_limit(ctx: CheckContext) -> CheckResult | list[CheckResult]:
    limits, inv, v = ctx.rules.vendor_type_limits, ctx.invoice, ctx.vendor
    if not limits:
        return not_applicable(VENDOR_TYPE_LIMIT, "no vendor_type_limits in rules.yaml")
    if inv.doc_type == CREDIT_MEMO:
        return not_applicable(VENDOR_TYPE_LIMIT, "credit memo")
    if v is None:
        return not_checked(VENDOR_TYPE_LIMIT, "vendor not identified")   # NEWVEND holds it
    ...                                       # blank Vendor Type or no total read: hold OTHER
    over = [lim for lim in applying if inv.total > lim.threshold]
    return [hold(VENDOR_TYPE_LIMIT, lim.exception,
                 f"bill total {usd(inv.total)} exceeds {usd(lim.threshold)} for ...")
            for lim in over] or passed(...)
```

Then add the function to the `CHECKS` tuple at the end of `rules.py`. `run_checks` calls
every check in that order, and the summary turns the holds into codes and routes (in
`route_priority` order) and the confidence. The pipeline, the exception log, the ledger
and the manifest need no change.

Never guess: when a value the check needs is missing, hold (usually `other`) and say what
is missing.

### 3. The exception key and route

- **Use an existing key** (as above: `exception: other`). The code and route come from
  `exception_codes.other`.
- **Or give the rule its own code.** Add the purpose to `config/rules.yaml`:
  ```yaml
  exception_codes:
    vendor_limit:
      code: VLIMIT
      meaning: Bill over the limit set for the vendor's type
      route: AP Manager
  route_priority: [new_vendor, bank_change, duplicate, ..., vendor_limit, other]
  ```
  Then add the line `vendor_limit: ExceptionCode` to `class ExceptionCodes` in
  `config.py`. The purposes are a fixed list, so that a misspelled key fails at load
  instead of being ignored. `route_priority` must name every purpose exactly once. Update
  `test_exception_codes_match_policy` in `tests/test_config.py`, which pins the nine codes
  of Policy §12.

### 4. The test (`tests/test_rule_changes.py`)

```python
def test_vendor_type_limit_holds_bills_over_the_limit(base1, tmp_path) -> None:
    (after,) = run_change(tmp_path, rules=limit(["Supplier: Equipment"], "5000.00"))
    assert after.held()["APINBOX_0010"] == [code(after.config, "other")]
    assert after.reasons("APINBOX_0010") == (
        "OTHER: bill total $7,068.60 exceeds $5,000.00 for V1002's Vendor Type "
        "'Supplier: Equipment' (rules.yaml vendor_type_limits)")
    assert without(after.held(), "APINBOX_0010") == base1.held()   # nothing else moved
```

`run_change` copies the config (and the workbook, with `sheets=`), applies the edit, runs
Batch 01 offline and returns the four output files. `base1` is the same run with the
committed config.

**Effect on the 20 invoices** with `{vendor_types: ["Supplier: Equipment"], threshold:
"5000.00", exception: other}`: 0010 Ridgeway RER-77310 ($7,068.60) is held OTHER with the
reason above, and nothing else changes (0015 Ridgeway, $3,240.00, is under the limit and
a DUP anyway). Other tests: the configured exception is used (`over_po`), credits are not
held, a blank Vendor Type holds, bad settings are rejected.

Last, add an entry to `ASSUMPTIONS.md` if the rule interprets the policy, and a line to
this file.
