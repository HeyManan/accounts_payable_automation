# Assumptions

Interpretation choices made where the policy, brief or data left room. "Policy §N" refers to
`AP_Coding_Rules_and_Approval_Matrix.docx`. Each entry names the task that added it.

## Configuration (Task 1)

1. **"Exceeds" means strictly greater than.** Approval thresholds (§13: "exceeds $100,000",
   "exceeds $5,000", "exceeds $25,000") and the over-PO tolerance (§6: "by more than $500")
   apply only when the amount is above the value. Exactly $500.00 over the PO is not held.

2. **Construction approval basis is gross work before retainage.** §13 says "gross work billed
   exceeds $100,000". For a pay application that is the gross work line before retainage. For
   a construction invoice that is not a pay application, "gross" is the bill total including
   tax (and any freight, delivery or surcharges on the bill).

3. **Service agreement fee match is exact.** §6 says stabilized service invoices "must match the
   monthly fee". Configured as `po_matching.service_agreement_fee_tolerance: "0.00"`, which can
   be changed without code.

4. **Some GL values in `rules.yaml` come from the workbook and Field_Guide, not the policy doc.**
   The policy text does not list forbidden accounts. `20000` (AP control) and `25000-25120`
   (Due To / Due From) come from the GL_Intacct usage notes and the import Field_Guide. They are
   in `rules.yaml` because the task asked for them there. Later tasks should check that
   `rules.yaml` and the workbook still agree, and fail loudly if they don't.

5. **Category comes from project status (§2), not the Projects tab "AP System" column.**
   `rules.yaml` maps `Active Construction` to Sage Intacct/HPC/OPS and `Stabilized Operations`
   to Entrata. The Projects tab also has an `AP System` column, which agrees today. If a later
   task finds a disagreement, the document should be held (OTHER) rather than guessed.

6. **Stabilized entity and corporate department are not in YAML.** The stabilized entity is the
   project's Owner Entity (Projects tab). The corporate department is the requesting department,
   or the vendor's Owner Dept (Vendors tab). Both are `null` in `rules.yaml` and are read from
   the workbook.

7. **Corporate primary approver is a title, not a person.** The master data has no named
   department heads, so the approver is recorded as "Department head" of the department
   (`approvals.corporate.primary.title`).

8. **Bill-to corrections have no exception code, but are logged as INFO.** §2 says an invoice
   addressed to the wrong Hillpointe entity is posted to the correct entity and noted in the
   exception log as *informational*, not a hold. §12 defines no code for this, so none is added
   to `exception_codes`. The bill is entered, and it still gets a row in `exception_log.csv`
   with status `INFO` (entered), a blank exception code, and a reason naming the addressed and
   the corrected entity. Held documents have status `HOLD` with their exception code and route.

9. **LLM temperature is not sent.** The task asked for `temperature: 0`, but the Claude API
   rejects sampling parameters on the configured model (`claude-opus-5-5` returns HTTP 400 for
   `temperature`). `llm.temperature` is `null`. Repeatable extraction comes from a strict JSON
   output schema and the extraction cache (`cache_dir`), so rerunning a document does not call
   the model again. `llm.effort: medium` is set explicitly.

10. **The API key is required only when extraction runs.** `load_config` does not fail if
    `ANTHROPIC_API_KEY` is unset, so validation and tests work without a key.
    `Config.require_api_key()` raises a clear error naming the variable when the LLM is needed.

11. **Bootstrap paths are the only path literals in code.** `cli.py` defaults to
    `config/settings.yaml` and `config/rules.yaml` relative to the current directory, because
    those files cannot locate themselves. Both can be overridden with `--settings` and `--rules`.
    Every other path comes from `settings.yaml`.

12. **Only PDFs are invoices.** `invoice_glob: "*.pdf"`. Office lock files (`~$...`) and
    `.DS_Store` in the source folders are ignored.

13. **Open periods are not in YAML.** §7 states September 2026 is closed and October 2026 is
    open. The same status is on the Periods tab, which is the source read at run time, so a
    period change is a workbook edit.

## Data models (Task 2)

14. **Money is whole cents; fractions of a cent are rejected, not rounded.** A model never
    rounds silently. Code that computes amounts (tax allocation, retainage, allocation splits)
    rounds with `rules.yaml rounding.quantum` first. The cent (`0.01`) in `models/types.py` is
    the currency's minor unit, a data-format fact. The rounding method and where rounding
    differences go stay policy in `rules.yaml`.

15. **Quantities and unit rates are not money.** They use `Number` (exact `Decimal`, floats
    rejected, any precision), because rates such as `$38.405` per unit can have more than 2
    decimals. Only amounts are `Money`.

16. **Percentages vs fractions.** Fields named `*_pct` hold the percentage as printed (`10`
    means 10%: retainage). `AllocationShare.fraction` holds the workbook's 0 to 1 value
    (`0.40`). The names say which one you have.

17. **Every LLM field is required but nullable in the JSON Schema.** The model must answer
    every field, with `null` when the document does not show it, so nothing is left out
    silently. In Python the same fields are optional and default to `None` (lists to `[]`).
    `title` and `default` are removed from the schema, and decimals are `type: string`
    (a JSON number would arrive as a float and be rejected). No `pattern`, length or number
    constraints are used: the Claude structured-output docs do not list them as supported, so
    formats are checked by the pydantic validators instead.

18. **`source_file` and `source_sha256` are not in the LLM schema.** The extraction code knows
    them and adds them when it validates the answer. The LLM cannot misreport which file it read.

19. **Extraction is "as printed".** Signs follow the document (parentheses = negative), so a
    credit memo's total is negative in `ExtractedInvoice`. Pay-app line retainage is positive
    as printed. Turning these into Adjustment lines and negative retainage lines is coding
    (Task 9), not extraction. Blank strings from the LLM become `None`.

20. **Lists default to empty, not `None`.** `lines`, `stamps`, `notes`, `change_orders`,
    `checks` and similar lists start as `[]`. "No lines printed" and "unknown" are treated the
    same; a rule that needs lines holds when the list is empty.

21. **Extra extraction fields beyond the brief's list.** Added because the real documents show
    them and a rule needs them: `document_title`, `bill_to_care_of` (stabilized invoices are
    addressed "Pointe Grand Simpsonville c/o Hillpointe Property Management, LLC"),
    `bill_to_attention`, `bill_to_address`, vendor `bank_name` and `bank_account_last4`
    (APINBOX_0006 prints a new account ending 9930; the vendor master has bank last 4),
    `lien_waiver_type` and `lien_waiver_through_date` (§5 requires a *conditional* waiver
    for the *current* payment), `original_invoice_date`, and per-line `taxable` (only when
    the document marks it).

22. **`CheckResult.passed` and `severity`.** `passed=True` means nothing to report. A failed
    check has `severity` `HOLD` (not entered; needs an `exception_key`) or `INFO` (entered and
    noted, e.g. a bill-to correction, which has no exception code per #8).

23. **Consistency checks in `Decision` and `LedgerRecord`.** A HELD decision has no bill lines
    or Entrata rows (§11), at least one failed HOLD check and a route. An ENTERED decision has
    output rows, approvers (§13 requires them; a missing approver must become a hold, never a
    guess) and no failed HOLD check. An ENTERED ledger record has a vendor ID, an invoice key
    and an amount. These keep records internally consistent. They make no policy decisions.

24. **Vendor master quirks.** The Vendors tab has no email column, so `Vendor.email` is `None`
    unless one is added. A COI cell that is not a date (`N/A` for software and office suppliers)
    gives `coi_expiration = None` with the text in `coi_note`, so a rule can tell "not
    applicable" from "missing". `bank_last4` is a 4-digit string, so the leading zero in
    `0918` cannot be lost. `lien_waiver_required` is `None` if the cell is blank, and a rule
    must then hold, not assume.

25. **Change order execution is a separate flag.** `ChangeOrder.status` keeps the printed text
    ("Pending, not executed"). `executed` is `True` only when the log clearly says executed,
    and `None` when unclear.

26. **Template columns are field names.** `BillLine` and `EntrataRow` fields are the template
    headers in snake_case, in template order. A test reads the real template, so a template
    change fails the tests and doesn't silently produce a wrong file. `openpyxl` was added
    as a dependency for this test; Task 3 needs it anyway.

27. **BANKCHG compares only what the vendor master has.** §8 holds a document whose remit
    address, bank account, phone or email differs from the vendor master. The Vendors tab has
    no email column, so the check (Task 7) compares only remit address, phone and bank last 4,
    plus any explicit request to change payment instructions. An email printed on an invoice
    is not by itself a payment-detail change, because there is nothing on file to compare it
    to. Example: Gulfline APINBOX_0003 prints `ar@gulflineconcrete.example` and must not be
    held for that. `ExtractedVendor.email` is still extracted, so the check can use it if an
    email column is added to the master. Sterling APINBOX_0006 is still held: its remit
    address, phone and bank last 4 all differ, and it asks to update payment instructions.

28. **An ENTERED decision may carry INFO checks.** INFO notes something in the exception log
    without stopping entry (e.g. a bill-to correction, #8). `Decision` rejects only failed
    HOLD checks on an ENTERED document. A test covers Copperline APINBOX_0014, addressed to
    Hillpointe, LLC and entered to HPC per PO241088-031.
