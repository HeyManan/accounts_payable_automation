# Assumptions

Interpretation choices made where the policy, brief or data left room. "Policy §N" refers to
`AP_Coding_Rules_and_Approval_Matrix.docx`. Each entry names the task that added it.

## Read this first

The decisions that change results on the invoices. Each points to its numbered entry below.

- **#1** "Exceeds" means strictly greater: exactly $500.00 over a PO, or exactly $100,000 gross, does not trigger.
- **#2** The VP Construction threshold is tested on gross work before retainage (pay applications), else the total with tax.
- **#8, #83** A bill addressed to the wrong Hillpointe entity is entered to the right one with an INFO row, only when a PO, subcontract or service agreement identifies the project. Otherwise it is held OTHER.
- **#27** BANKCHG compares remit address, phone and bank last 4 only. An email on the invoice is never compared, because the vendor master has no email column.
- **#43** A bill dated in a Future period is held OTHER by default (`periods.future_dated_action: hold`), not posted to the open period.
- **#80, #81** Without a PO, the vendor's other POs and bill history, or else the bill-to, decide NOPO or OTHER (routing only). If neither tells the category, it is OTHER (0004).
- **#84** The COI is checked on every bill (`coi.applies_to: all`). The lien waiver is checked on pay applications only.
- **#99** Same vendor and same digits in the invoice number, but a different amount: held OTHER "possible duplicate", not DUP.
- **#103** A revision of an entered invoice is DUP for the AP Manager. A revision of a held or unseen invoice is checked as a new document.
- **#113** Shared software (LedgerLoop): the subscription is split per the Allocation_Table, one-time services go 100% to HCM 65010.
- **#115** The Entrata post month follows the Sage Intacct periods, because the master data has no Entrata periods.
- **#143, #144** A scanned PDF is read but held OTHER for a person to compare. A non-PDF, empty, damaged or password-protected file is held OTHER, not skipped.
- **#149** Documents are processed in file-name order, so in-run PO balances (0001's OVERPO amount) depend on it. Which documents are held does not.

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
    `.DS_Store` in the source folders are ignored. (Task 12, #144: any other file in an
    inbox is held OTHER as "not a PDF" rather than skipped, and the glob ignores case.)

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

## Reference data (Task 3)

29. **Header row and column matching.** The header row is the first non-blank row of a sheet.
    Headers match the configured text ignoring case and extra spaces. Column position never
    matters. A header that appears twice in a sheet stops the load.

30. **Where a table ends.** A table ends at its first blank row, or at the Allocation_Table
    `Total` row (`workbook_format.allocation_total_label`). Rows below it must be notes with
    a single filled cell (the three history footnotes, the allocation note). They are skipped
    and logged with their text. A row below the table with more than one value stops the load,
    because it may be real data that would otherwise be lost. A blank row inside a table
    therefore fails loudly instead of cutting the table short without notice.

31. **Numbers in ID cells.** A whole number becomes text without `.0`. If the cell's number
    format is zero-padded (`00000`, `0000`), the leading zeros are restored from it. That is
    the only way the loader adds zeros, and it never pads to a guessed width. A history
    `VENDOR_ID`, `PROJECT_ID`, `TASK_ID` or `COST_TYPE_ID` that came in as a number and does
    not match the master data stops the load (leading zeros lost). The same ID typed as text
    and not matching is only a warning, because old bills may use a retired code. A numeric
    bank last 4 without a zero-padded format (`918`) fails the 4-digit check on `Vendor`. It
    is then left unknown (`None`) with a warning, never padded to `0918` (see #38).

32. **Rounding mode is configured.** The policy says "rounded to the cent" without a method.
    `rules.yaml rounding.mode: ROUND_HALF_UP` was added (usual accounting rounding). Money
    cells are converted cell value → `Decimal` (shortest float text, so `9697.59` stays exact)
    and quantized with `rounding.quantum` and `rounding.mode`. A cell with fractions of a cent
    is rounded and reported as an `amount_rounded` warning.

33. **How forbidden GLs are checked against the workbook (ASSUMPTIONS #4).** An account is
    "system controlled" when its GL_Intacct usage note contains
    `rules.yaml gl.forbidden_note_marker` ("System controlled"). Today that is 20000 and
    25000-25120. Those accounts must equal `gl.forbidden_accounts` exactly, or the load stops.
    GL ranges are written "low-high" with the same number of digits. An account is inside a
    range only if it has that many digits.

34. **Vendor and period status values are in `rules.yaml`.** `vendors.active_status: Active`
    (Policy §8) and `periods.open_status: Open` (Policy §7) are compared ignoring case.
    Inactive vendors stay loaded (so a merged vendor such as V1092 can be explained) but are
    excluded from `active_vendors` and reported as `inactive_vendor` warnings.

35. **Periods are calendar months.** A Periods label ("October 2026") is parsed with
    `workbook_format.period_label_format` into the first and last day of that month. A label
    cell that Excel turned into a date is accepted. The policy speaks of *the* current open
    period. If not exactly one period is open, the load warns, and `current_open_period`
    raises instead of picking one.

36. **AP System disagreement (ASSUMPTIONS #5) is a warning, and matching must hold.** The
    category comes from project status. A project whose AP System column differs from the
    system of that category, is blank, or whose status matches no category, gets a
    `project_system_conflict` warning. `project_system_conflict(ref, categories, project_id)`
    returns the same message, so Task 6 can hold the document (OTHER) without
    re-reading the load warnings.

37. **History columns not validated against master lists.** History `Entity` is stored as
    written: "Multiple" marks an allocated bill and is not an entity ID. `Doc Type` is stored
    as written ("Bill" in Intacct, "Invoice" in Entrata). `Primary GL` can be an Intacct or
    an Entrata account and is not checked. Footnotes such as "LL-2026-1059 was allocated
    across HCM, HPC and HPM" are logged as skipped notes. They are not turned into data.

38. **A problem in one vendor's data does not stop the load.** If an optional Vendors cell
    cannot be read, the field is left unknown (`None`) and a `vendor_data_unreadable` warning
    names the vendor, field and row. Examples are "pending" in COI Expiration, "maybe" in Lien
    Waiver Required, or `918` in Bank Acct Last 4. Later rules then hold only that vendor's
    documents. Nothing is guessed. The COI has four states, given by `coi_status(vendor, fmt)`:
    - `date`: a valid date, compared with the bill date (Policy §5).
    - `not_applicable`: the cell holds a `workbook_format.not_applicable_values` marker
      (`N/A`, e.g. LedgerLoop). The marker is kept in `coi_note`.
    - `unreadable`: other text, kept in `coi_note`. The rules task (Task 7) holds that
      vendor's documents with COI, reason "COI date unreadable".
    - `missing`: the cell is blank. Task 7 also holds these and must not treat them as not
      applicable.
    The load still stops for structural or whole-table problems: a missing sheet or column,
    allocation shares not summing to 1, duplicate IDs, a vendor row without its required ID,
    name or status, and every other check listed in #40. Outside the Vendors tab a bad cell
    still stops the load (for example `N/A` or "soon" in a history date), because a history
    bill with an unreadable date or amount cannot be checked safely for duplicates.

39. **Lookups are functions, not model methods.** The Task 2 models are unchanged: lookup
    helpers are pure functions in `core/reference.py` that take a `ReferenceData`, and load
    warnings travel in a `ReferenceLoad` wrapper defined in `core/`. `models/` stays data only.

40. **Extra load checks beyond the task list.** These stop the load: duplicate IDs in a
    sheet (a dict would silently keep only one), allocation entities not on Entities, no
    allocation share for `rounding.allocation_difference_to_entity`, `rules.yaml` entities,
    departments and GL accounts that are not in the master data, GL_Intacct accounts that are
    neither a number nor a range. These are warnings: a cost code allowing an unknown cost
    type, a vendor default GL or owner dept that is not in the master data, and an Allocation
    Total row that disagrees with the shares.

41. **History by reference is an exact match.** `history_for_reference` compares PO /
    subcontract numbers ignoring case and surrounding spaces only. Matching differently
    formatted numbers ("PO 2410315-008") belongs to matching and dedupe (Tasks 6, 8).

42. **Allocation % may be text.** "40%" is read as 0.40. A number is read as the fraction
    Excel stores (0.4).

43. **Bills dated in a Future period are held by default (decided in Task 3, built in Tasks 7 and 9).**
    The loader itself only gives `period_status(date)` and `first_day_of_open_period()`
    (09/30/2026 is Closed; the open period starts 10/01/2026). Choosing GL_POSTING_DATE is
    coding (Task 9). It follows `rules.yaml periods.future_dated_action`:
    - `hold` (default): a bill dated in a period whose status is `periods.future_status`
      ("Future", e.g. November 2026) is held with OTHER, routed to the AP Manager, with
      confidence medium. Policy §7 says "the bill date if it falls in an open period.
      Otherwise, the first day of the current open period". That "otherwise" was written for
      closed periods ("September 2026 is closed"). Policy §1 says to hold a document that does
      not fit the rules rather than guess. Posting a November bill into October would date it
      before the vendor issued it.
    - `post_to_open`: follows §7 literally and posts it on the first day of the open period.
    A bill dated in a period that is not on the Periods tab at all is always held (OTHER),
    whichever value is set. The decision uses only the period's status on the Periods tab,
    never today's date, so rerunning the same documents gives the same result.

## PO index (Task 4)

44. **Template layout is configuration.** Template titles, field labels, table headers,
    end-of-table labels, clause numbers, the label font (`Bold`) and the note font
    (`Oblique`) are in `settings.yaml inputs.contract_layout`, like the workbook column
    headers. A document's template is the one whose title is printed as a line by itself.
    No title, or more than one, means it cannot be parsed. A field is a line that starts with
    its label in the label font. Matching ignores case and extra spaces.

45. **Wrapped text and notes.** A table row starts with text in its first column (Ln / CO).
    A line with that column empty continues the row above: its text joins the same cells.
    Only description, pricing and change-order status may wrap. A continuation line with
    text under an amount, cost code, cost type or date stops the parse instead of guessing
    which row it belongs to. A line printed entirely in the note font is the note of the
    change order above (`ChangeOrder.note`), not part of its description. The real files
    print "Submitted 09/28/2026. Under review by PM. Not approved." and "No cost change" in
    Helvetica-Oblique. An italic line under a PO line stops the parse, because
    `PurchaseDocLine` has no note field.

46. **Columns by word centre.** A word belongs to the column whose header starts at or left
    of the word's centre (within `line_tolerance`). Right-aligned amounts can start left of
    their header and still land under it.

47. **Fields added to the models (all optional, nothing changed or removed).**
    - `PurchaseDocLine.unit_rate` and `unit`: parsed from the pricing text when it states
      exactly one "$rate per unit" ("$38.40 per ton plus tax" → 38.40, ton). This is needed
      to suggest a likely PO for an invoice without a PO reference. "Lump sum", "Rate per
      rental agreement" and "Per quote Q-88310" give none. `pricing` stays as printed.
    - `PurchaseDoc.lien_waiver_required` and `lien_waiver_clause`: the subcontract itself
      requires a waiver (Article 5.3), and the clause text names the type ("conditional ...
      for the current payment amount", Policy §5). `Vendor.lien_waiver_required` is the
      vendor master's view. Task 7 can use either.
    - `PurchaseDocIndexEntry.parse_error` (added after review, #51): set when the file could
      not be fully parsed. `doc` then holds only the number and type.
    - `PurchaseDocIndexEntry` and `PurchaseDocIndex` are new models in `models/purchase.py`.
      They are persistent data, like `Ledger`. Each entry stores `source_file` (file name in
      the contracts folder, also the entry key), `source_sha256`, `indexed_at`, `active`,
      and `deactivated_at` and `inactive_reason` for inactive entries.

48. **How each template fills `lines`.** A PO has one line per table row. A subcontract has
    one line: its header cost code / type, the scope as description, and the revised
    contract as amount, so every document's lines carry its coding. A service agreement has
    one line per fee component listed in the scope, without cost codes. With no components
    (SA-PGATH-2026) the lines are empty rather than one invented line. The whole monthly
    fee is then the one amount to match. `doc_date` is None for service agreements (only a
    term is printed). `total` is set only for POs (as the Task 2 model says).

49. **Change-order executed flag.** `executed` is False if the status contains a
    `not_executed_markers` word (pending, not executed, proposed, rejected, void). It is True
    only if the status *equals* an `executed_statuses` value ("Executed"). Otherwise it is
    None. A subcontract with an unrecognised status is not indexed, because original +
    executed COs = revised contract cannot be checked (and Policy §1: hold, don't guess).

50. **Retainage and lien waiver from the contract text.** Retainage % is the single
    percentage printed in clause `retainage_clause` (5.2), if that clause contains
    `retainage_keyword` ("ten percent (10%)" → 10). A clause with no digits, or two
    different percentages, gives None. `lien_waiver_required` is True when clause 5.3
    mentions a lien waiver. It is never set to False from absence, only None. Both Nones are
    warnings, not failures: the subcontract is still indexed and the rules (Task 7) hold
    what they cannot check. The retainage keyword is `retainage` (case ignored). Tasks 4-11
    used "withhold retainage", because the Task 1 literal scanner flagged the bare word (it
    is also a `HistoryBill` field name). The scanner was narrowed in Task 12 (#142) and the
    keyword went back to the plain word, which is more tolerant of an unseen subcontract's
    wording. The three real subcontracts give the same 10%.

51. **A document that is read but may not be used is stored inactive (decided after
    review).** Every sync validates every document against the master data loaded for that
    run. Unchanged files are not parsed again (same SHA-256), but they are validated again.
    Whether an entry is active therefore depends only on the current folder and master data.
    - **Parsed, number known, validation fails** (new file, changed file, unchanged file, or
      a rebuild from scratch): the document is stored as an **inactive** entry with the
      failure as `inactive_reason`, e.g. "vendor V1002 is Inactive in the vendor master".
      The warning says `indexed as inactive` (first time) or `made inactive` (it was active).
      A changed file's entry holds the *current* file's document, as a rebuild would.
    - **Parse fails after the template and number were read** (e.g. a malformed line
      table): inactive entry whose `doc` holds only the number and type, `parse_error` set,
      reason "cannot be parsed: ...". Such files are parsed again on every sync. The
      decision only said what to do when the number is known (store) and when it is not
      (no entry). A known number with a failed parse was treated as known.
    - **Parse fails before the number is known** (not a PDF, no template title, number
      label missing): no entry, a file-level warning in the result and the log (unchanged).
    - `get_purchase_doc` returns inactive entries, flagged (`active: false`, with the
      reason), so matching (Task 6) holds the invoice with the real reason, not "PO not
      found". `None` means no file with that number could be read.
    - **Inactive entries explain holds only.** No code may use their lines or amounts for
      coding or PO balance checks. `usable_purchase_doc(entry)` is the only accessor to an
      entry's document and raises `InactivePurchaseDocError` for inactive entries.
      `active_purchase_docs` excludes them. A test rejects any `entry.doc` access outside
      `core/po_index.py` and `models/purchase.py`.
    - While a failure lasts, the entry stays as it is. If the reason changes, it is updated
      and `deactivated_at` is kept. Once the document passes again (vendor reactivated),
      the saved entry is reused without parsing and becomes active (counted as `added`).
    - **Rebuild = incremental.** Deleting the index and syncing again gives the same entries
      (timestamps aside) as the incremental sync. A test covers changed, new, invalid,
      unparseable and master-data cases. Two kinds of history exist only in the incremental
      index: entries of removed files, and an earlier entry for a file that is now
      unreadable before its number, or now a duplicate (kept inactive so past decisions stay
      explainable).

52. **Sync bookkeeping.**
    - `failed` lists every file in the folder that is not active (invalid, unparseable,
      duplicate). `deactivated` counts only previously active entries whose file was
      removed.
    - A file whose inactive entry comes back with the same SHA-256 (restored) is reused
      without parsing and counted as `added`.
    - Two files with the same document number (case and spaces ignored): neither is
      indexed (no new entry). One `duplicate_doc_no` warning names both files (`files`). An
      earlier entry for either file is kept, inactive, with reason "document number ... is
      also in ...". The index cannot know which one is right. Only documents that would
      otherwise be active are compared, so an invalid copy (stored inactive) does not block
      a valid document with the same number.
    - Every warning has `files`: the file names it concerns, which are also the start of
      its message.
    - A `parser_fingerprint` (code `PARSER_VERSION` + `contract_layout`) is saved. If it
      differs, every file is parsed again. Documents that come out identical count as
      `unchanged` and keep their `indexed_at`.
    - The file is rewritten only when its content changes, so an unchanged rerun leaves
      it byte-for-byte the same. A corrupt index stops the run, since deleting it silently
      would lose the inactive history.

53. **Vendor name match is exact after normalising.** Case, punctuation, spacing and
    `inputs.name_equivalents` (`&` = `and`) are ignored. Legal suffixes (LLC, Inc) are *not*
    dropped: these are Hillpointe's own documents and should use the vendor master name.
    "Ridgeway Equipment Rentals" therefore does not match V1002. Suffix-tolerant matching of
    vendor invoices belongs to Task 6.

54. **Warnings that still index.** The project in the document number
    (`project_in_doc_no`, e.g. `^PO(?P<project>\d+)-`) disagrees with the project field. The
    check runs only when the pattern matches; service agreements have none. The project
    name differs from the Projects tab (an extra check, not in the task list). A
    subcontract's retainage or lien waiver is unknown (#50).

55. **Amounts are exact.** Money with fractions of a cent makes the document fail (the
    `Money` model rejects it) instead of being rounded. A purchase document's printed
    amounts are the contract, so rounding them would be a guess.

56. **Skipped files.** Names starting with `inputs.ignore_file_prefixes` (`~$`, `.`) and
    files not matching `contract_glob` are skipped and listed under `skipped` in the log
    event. The glob is case-sensitive, so a `.PDF` file shows up there rather than vanishing
    silently. `ignore_file_prefixes` is meant for the invoice inboxes too (Task 5).

57. **Punctuation between fee components is not configured.** `component_joiners` holds only
    words (`and`). Commas, semicolons and colons around a component are always removed.
    (Written when the literal scanner flagged a configured comma; since Task 12 (#142) it
    would not, but nothing needed changing.)

## Extraction (Task 5)

58. **The schema sent to the API uses "" for null (deviation from the task).** The task
    asked to send ExtractedInvoice's Task 2 schema as a strict schema. The API rejected it
    twice. First: "too many parameters with union types (limit: 16)", because every field
    is nullable (#17). After the text fields were made plain strings: "the compiled
    grammar is too large". Probing showed that even 4 nullable booleans or 5 nullable
    dates are too many, and one nullable object is fine. So `llm_schema()` derives a wire
    schema from the Task 2 schema. Nullable text, amount, number and date fields become
    strings where `""` means "not shown". Nullable booleans become `"true"` / `"false"` /
    `""`. Only `pay_app` keeps null. Every field is still required, so nothing can be left
    out silently. The Task 2 models already turn blank strings into `None` (#19) and parse
    `"true"` and ISO dates, so the validated `ExtractedInvoice` is unchanged. `format: date`
    is no longer enforced by the grammar: the description asks for YYYY-MM-DD, and pydantic
    rejects anything else (then the retry runs). Strict outputs were kept instead of a
    non-strict tool, because the grammar guarantees the structure.

59. **Rotated text is separated from the page text.** The REPRINT and PAST DUE stamps are
    characters drawn at 30°. In layout text their letters land inside other words
    ("SubtotTal", "IRnc"), which would garble the model's input and the grounding check. A
    character whose text matrix has a rotation or shear component is left out of the body
    and listed after the page in drawing order, one run per orientation. This reads the
    same printed text, only in a different place. Trailing spaces and runs of blank lines
    in the layout text are removed (a page fell from about 5,100 to 1,700 characters).

60. **What counts as a stamp, a revision and an attached waiver.** `stamps` holds stamped or
    watermarked words (REPRINT, PAST DUE, COPY), not words of the document title: a
    "REVISED INVOICE" title sets `revised: true` and leaves `stamps` empty (APINBOX_0018). A
    reprint or past-due notice is not a revision. `lien_waiver_attached` is true only when
    the waiver itself (its text) is in the document. "To follow under separate cover" is
    false, and a document that does not mention a waiver is false, not null. Waiver type,
    amount and through date are read from the waiver itself, and are empty when it is not
    attached.

61. **Grounding: what must appear in the text, and how it is compared.** Besides the invoice
    number, the customer reference and the total (from the task), the replaced invoice
    number and a credit's original invoice number are checked, because dedupe (Task 8)
    relies on them. Identifiers are compared with all whitespace removed (layout extraction
    adds and drops spaces) but with case kept. The total must equal, sign included, an
    amount printed in the text. An amount is a number with decimals or a `$`, negative in
    parentheses or with a minus sign. A credit read as +2160.00 when the document prints
    ($2,160.00) therefore fails. In `pdf` input mode grounding still uses the pdfplumber
    text. A scanned PDF with no text layer is sent as a PDF and gets one `scanned` issue
    instead of the grounding checks (Task 12, #143).

62. **Extra checks beyond the task list.** Line 1 + line 2 = line 3 on a pay application
    (the form prints "(1+2)"). The bill total equals the current payment due. Invoice
    number and total must be read. An invoice or credit memo must have lines, each with an
    amount. A value a check needs but was not read is itself an issue ("cannot check ...:
    previous certificates not read"), never a pass. Not checked: qty × rate = amount, and
    this-period work − retainage = payment due. A legitimate document can break those
    (rounded unit prices, stored materials, retainage release), and a hold on a correct
    document would be a false alarm.

63. **Cache key and what is cached.** Besides file SHA-256, model and prompt hash (from the
    task), the key includes the input mode and a hash of the output schema, because both
    change what the model is asked. The prompt hash covers both prompt files (system and
    retry). Only results with an invoice are cached. API errors, refusals and invalid
    answers are tried again on the next run. A cache hit runs the checks again with the
    current code, and reports 0 attempts and 0 tokens, because no request was made.
    Identical bytes under another file name (APINBOX_0019 = 0003) is a cache hit. The
    invoice then carries the new file name, so the duplicate stays traceable, and Task 8
    sees two documents with the same SHA-256.

64. **Retries.** API errors (429, 5xx, connection, timeout) are retried by the Anthropic SDK
    with its exponential backoff (`llm.api_max_retries`), not by our own loop, so
    `attempts` counts answers asked for, not HTTP retries. An invalid answer is asked again
    in a fresh single-turn request with the document, the previous answer and the
    validation errors (`llm.schema_retries`, default 1), not as a multi-turn reply. That
    avoids replaying thinking blocks. A refusal is not retried. A cut-off answer
    (`max_tokens`) is treated as invalid and retried.

65. **Refusal fallback is off (changed in Task 6).** `llm.fallbacks: null`, so every
    extraction is answered by the configured model (`llm.model`) only. A refusal is then a
    plain `llm_error` and the document is held. Set `fallbacks: default` (beta
    `server-side-fallback-2026-07-01`, `llm.fallback_beta`) to let the API rerun a declined
    request on a fallback model in the same call; `served_model` then records who answered.
    The setting is not part of the extraction cache key, because it does not change what the
    configured model is asked. The committed fixtures stay valid: none used a fallback
    (`served_model` is `claude-opus-5-5` in all 20), and the fixture test now checks that
    `served_model` equals `llm.model`. They were not regenerated.

66. **Notes and boilerplate.** `notes` keeps reviewer-relevant remarks verbatim, one per
    printed sentence or line. It leaves out text with its own field (REMIT TO, a payment
    instruction change), signature lines, courtesies ("Thank you!") and the small print
    repeated on every page (the "FICTIONAL DATA" footer). Waiver page remarks are kept
    ("Exceptions: Retainage withheld to date $35,250.00" on APINBOX_0003).

67. **Credit memo number.** The credit memo's "Credit Memo No." (`CM-PBS-604102`) goes in
    `invoice_no`, as the field description says ("invoice, credit memo or application
    number"). The original invoice it credits is in `original_invoice_ref`.

## Matching (Task 6)

68. **What was added to the Task 2 match models.** `MatchResult.issues` was `list[str]` and
    is now `list[MatchIssue]` (`kind` from the fixed `MatchIssueKind` list, plus a
    plain-English `message`), because Task 7 needs the kind to choose a code. Nothing read
    `issues` before. Added, all optional: `MatchResult.vendor_match_score` (0-100 name
    similarity), `reference_no` (the number pulled out of the reference, indexed or not,
    e.g. `OF-2024-0332`), `likely_purchase_doc_reason` (why the hint was given), and
    `LineMatch.change_order_id` (the CO a pay application line bills). `VendorMatchMethod`
    gained `fuzzy`. `purchase_doc_no` is set only for an active index entry. The issue kinds
    beyond the task's list are `reference_ambiguous`, `reference_not_purchase_doc`,
    `vendor_inactive`, `vendor_unconfirmed` and `bill_to_missing`.

69. **Where matching config lives.** Reading tolerances and patterns are in `settings.yaml
    matching` (reference patterns, legal suffixes, c/o markers, fuzzy thresholds and margins,
    the change-order pattern, likely-PO weights). Policy is in `rules.yaml categories`:
    `requires_purchase_doc` per category and `corporate.vendor_fields`. The thresholds were
    set from the real data: true vendor matches score 92 to 100 and the closest wrong vendor
    below 60; every real invoice line scores 100 on its PO line and 0 on the other.

70. **Which categories need a purchase document.** Construction does (Policy §6). Stabilized
    does too: §6 says its invoices must match the service agreement's monthly fee, and without
    the agreement the property cannot be identified. Corporate does not (§2 "No project").
    `requires_purchase_doc` only decides whether a reference that is not an indexed
    document (an order form, a quote) is reported. `no_reference` is always reported, and
    Task 7 decides what it means per category.

71. **How a corporate vendor is known.** With no purchase document, a document is corporate
    only if every Vendors tab field in `categories.corporate.vendor_fields` is filled for its
    vendor (`owner_dept` and `default_gl`; LedgerLoop V1008 has IT and 66025). Otherwise the
    category is unknown and `project_unconfirmed` is reported. Invoices do not name a
    requesting department, so the corporate department is the vendor's Owner Dept (§2). The
    entity is `categories.corporate.entity` (HCM); splitting shared software across entities
    is coding (Task 9).

72. **Reading the reference.** Purchase document numbers are found with the configured
    patterns, case ignored, spaces inside removed ("PO 2410315-008" and "Customer PO:
    po2410315-008" both find PO2410315-008), and looked up with `get_purchase_doc`. Two
    different numbers in one reference are `reference_ambiguous`: none is picked. A
    reference with no purchase document number is kept as its first word with a digit
    (`number_pattern`), else as printed. Only `reference_raw` is read: numbers inside notes
    or line descriptions (e.g. "per quote Q-88310") are not references.

73. **Vendor matching.** Names are compared after `normalize_name` (case, punctuation,
    `&` = `and`) with `matching.legal_suffixes` dropped from the end. Fuzzy is rapidfuzz
    `token_sort_ratio`, threshold 90, margin 5 over the next vendor. Inactive vendors are
    scored too, so a name closest to an inactive record is reported (`vendor_inactive`, with
    the vendor master note, e.g. "Merged into V1002") rather than silently matched to the
    next active vendor. An active vendor with exactly the same normalized name as an inactive
    record is used, and the note names the inactive one.
    With a purchase document, its vendor ID is used. The printed name confirms it when it is
    equal, or scores at least the threshold and no other active vendor clearly matches.
    V1092's old name "Ridgeway Equipment Rentals" on a V1002 PO is therefore confirmed. A
    name that clearly matches another active vendor is `vendor_mismatch`, and one that
    matches nothing well (or no name read) is `vendor_unconfirmed`. In both cases `vendor_id`
    stays the PO's, since the document is held anyway.

74. **A category that is None always comes with an issue saying why.** Either
    `project_unconfirmed` (no usable purchase document and the vendor is not corporate or not
    identified) or `project_system_conflict`. On a conflict the project ID is kept and
    category, system, entity and department are None (ASSUMPTIONS #5, #36). So 0004
    (unknown vendor, no reference) also gets `project_unconfirmed`. The ship-to and bill-to
    text are never used for the project.

75. **Bill-to.** The bill-to name is tried first, then its c/o name. The text is also split
    at `matching.care_of_markers` in case the whole line was read as the name. Each is
    compared with the Entities tab legal names using the vendor-name normalizing (legal
    suffixes ignored), so "Hillpointe, LLC" is HLLC and "Hillpointe Development" is no
    entity. `bill_to_corrected_from` is set whenever a valid bill-to differs from the posting
    entity, whatever the category. Policy §2 ties the correction to a PO or subcontract
    identifying the project, and Task 7 can apply that condition. No bill-to name read is
    `bill_to_missing` with `bill_to_valid` None.

76. **Invoice line to PO line.** A document with one line takes every invoice line (credit
    lines included). A service agreement without fee components maps the whole invoice to
    the agreement (`purchase_doc_line_no` None). With several lines, each content word of the
    invoice line weighs (n - lines that have it) / (n - 1): a word on every PO line
    ("delivery", "pickup") counts 0 and cannot decide. Words on no PO line (dates, unit
    numbers, "October") carry no evidence and are left out, so "Telehandler fuel surcharge"
    still goes to the telehandler line, as §4 asks ("surcharges follow the line they relate
    to"). Words with digits, stopwords and 1-letter words are ignored. Two words count as the
    same at rapidfuzz ratio 85 ("lift" / "lifts"). A line maps when its score is at least 60
    and 30 ahead of the next line. Otherwise it is `line_unmapped` and its `LineMatch` has no
    PO line and the reason. A bare "Delivery and pickup" or "Freight" is therefore never
    guessed.

77. **Change orders.** Only pay application lines are checked. The change order is read from
    `change_order_ref`, else from the description, with `matching.change_order_pattern`, and
    compared by number with the log's CO IDs ("Change Order 2" = CO2). A linked CO is
    recorded whatever its status. Whether it is executed is Task 7's check (UNAPPCO). A CO
    number that is not in the log is `change_order_not_in_log`.

78. **Likely purchase document.** Suggested only when there is no usable purchase document,
    the category is unknown and the vendor is identified (a corporate document needs none).
    Every active purchase document of that vendor is scored. Unit rate (3): an invoice line
    rate equals a PO line's parsed unit rate, with the same unit when both print one. Project
    text (2): the ship-to or bill-to address names the PO's project name or ID. Cost code
    fit (1): an invoice line fits the PO line description or its cost code description
    (token_set_ratio 90 or more). The best is suggested only with a score of 2 or more and 2
    ahead of the next. So a description fit alone is not enough, and a tie gives nothing.
    0012 gets PO241088-022 (4 against 1). The suggestion never sets the project, lines or
    coding (§6).

## Rules (Task 7)

79. **Existing exception keys are reused, and issue kinds map to them in config.** The task
    proposed `missing_po`, `lien_waiver` and `insurance`. `rules.yaml exception_codes`
    already names them `no_po`, `lien_waiver_missing` and `coi_expired`, so those are used
    (CLAUDE.md: don't rename). Each matching issue kind is mapped to an exception in
    `rules.yaml match_issue_exceptions`: `default` must list every `MatchIssueKind` (the
    load fails otherwise), and `by_category` / `unknown_category` override it. Issues that
    raise the same exception share one CheckResult, with their messages joined, so the
    exception log has one reason per code.

80. **A likely category picks the exception when matching has none (routing only).**
    Matching sets the category only from a purchase document or a corporate vendor, so a
    document without a PO always has `category: None`. Yet NOPO goes to the Project Manager,
    and stabilized communities have a Community Manager instead. The likely category is
    the first of these that gives exactly one category:
    1. The vendor's active purchase documents and history bills. A history bill with a
       project counts as that project's category. A bill without a project, in the
       corporate system, counts as corporate. 0012 Harbor Point is construction: its two
       POs and two history bills are all construction. Bluewater V1014's only bill has no
       project, so it is corporate.
    2. The bill-to entity: a category's fixed entity (HPC construction, HCM corporate), or
       the owner or posting entity of projects of one category (PGSIM is stabilized).
    It only chooses between exceptions (NOPO or OTHER), and the reason says what it was
    inferred from. It never sets the project, entity or coding. Confidence is then medium.

81. **Unknown category: a missing PO is OTHER, not NOPO.** When neither the vendor nor the
    bill-to tells the category (0004: new vendor, bill-to "Hillpointe Development"), it is
    unknown whether a PO is required at all (corporate bills need none). So `no_reference`,
    `reference_not_found`, `reference_not_purchase_doc` and `project_unconfirmed` raise
    OTHER (AP Manager), next to NEWVEND. 0004 is NEWVEND + OTHER, primary route Vendor
    Master team.

82. **Corporate documents.** A `no_reference` issue is not a hold when the known or likely
    category has `requires_purchase_doc: false` (corporate). A likely corporate document
    whose vendor lacks the `categories.corporate.vendor_fields` (Bluewater: Owner Dept and
    Default GL blank) is held OTHER with "Corporate vendor with no owner department or
    default GL on file; AP to assign department and GL", naming the blank columns.

83. **A bill-to correction needs a purchase document that identifies the project.**
    Policy §2 allows posting to the correct entity "if ... the PO or subcontract clearly
    identifies the project". A matched service agreement is treated the same way (decided
    after review): it names the property, so a stabilized invoice addressed to the wrong
    Hillpointe entity but matched to its agreement is corrected too. With a usable PO,
    subcontract or service agreement that names a project, it is INFO, not a hold. 0014
    reads "addressed to Hillpointe, LLC (HLLC), posted to HPC per purchase order
    PO241088-031". 0008 addressed to HCM would read "posted to PGATH per service agreement
    SA-PGATH-2026". Without one (e.g. a corporate invoice addressed to HPC) the policy is
    silent, so it is held OTHER.

84. **COI is checked on every bill by default; the lien waiver on pay applications.**
    `coi.applies_to: all` (default) or `pay_applications`. §5 sits under "Subcontractor pay
    applications", but it says "the vendor's COI", and the vendor master keeps COI dates
    for suppliers and equipment vendors too, with `N/A` where insurance does not apply
    (software, office supplies). Those N/A markers only mean something if other vendors'
    invoices are checked. `lien_waiver.applies_to: pay_applications` (default) follows §5
    ("include a conditional lien waiver for the current payment"), and `all` extends it to
    invoices. Credit memos are never checked for either, because nothing is paid to the
    vendor.

85. **What a valid lien waiver is.** A waiver is required when the vendor master marks the
    vendor Lien Waiver Required, when that flag is blank or unreadable (the reason says the
    waiver is treated as required), or when the subcontract's clause requires one. It must
    be attached (not "to follow"; the note is quoted in the reason). Its title must contain
    the whole word "conditional" and not "unconditional" (`lien_waiver.required_type_words`
    and `rejected_type_words`). Its amount must equal the current payment due (the invoice
    total for a non-pay-application). Its through date must be on or after the end of the
    application period, because a later date covers more, not less. Anything not read holds.

86. **BANKCHG compares one address, the phone and the bank last 4.** The address is the
    printed remit-to. If no remit-to is printed, or it only says the address is on file
    (`payment_details.remit_on_file_phrases`, 0003 "Remit to address on file"), the
    letterhead address is compared instead. A vendor name at the start of the remit-to is
    removed. Addresses are compared ignoring case and punctuation, with `&` = `and` and the
    `payment_details.address_abbreviations` (Street = St, Suite = Ste, P.O. Box = PO Box,
    South = S). Phones are compared as digits, without a leading `phone_country_code`. The
    bank last 4 is compared only when the invoice prints one. A bank last 4 that is unknown
    in the vendor master always holds ("bank details on file unreadable; Treasury to
    verify"), since no payment can then be verified. Email is never compared (#27). Which
    fields are compared is `rules.yaml bank_change.compare`. A request to change payment
    instructions always holds. The reason names only the phone number on file for
    Treasury's call-back, never the invoice's contact details.

87. **Over PO.** Applies to POs only: subcontracts are checked by the pay application math,
    and service agreements by the fee. The invoice amount is its printed total, tax
    included (§4 tax follows the line). Billed to date is the net total of every earlier
    bill against the PO from the history, the ledger and this run, credits included (§6),
    and the reason shows each source. A credit memo is never OVERPO. A PO without a total,
    or an invoice whose total was not read, is held OTHER.

88. **Unapproved change orders.** A pay application line linked to a change order (Task 6)
    holds the whole application unless the log says Executed (`executed: True`). An unclear
    status holds too. The application's net change by change orders must equal the
    executed change orders' total, and its contract sum to date must equal the
    subcontract's revised contract. A difference means unexecuted change orders are
    included, so it is UNAPPCO. A value that was not read is OTHER. A line naming a change
    order that is not in the log is UNAPPCO.

89. **Pay application history.** Previous certificates must equal the total of the
    vendor's earlier net bill totals (after retainage) against that subcontract (0003:
    $86,400 + $97,200 = $183,600; 0009: four bills = $460,800). Retainage % must equal the
    subcontract's. An extra check: the original contract sum must equal the subcontract's.
    Mismatch is OTHER with both numbers. A pay application that bills a PO or service
    agreement instead of a subcontract is OTHER.

90. **Service agreement fee.** The invoice total must equal the monthly fee within
    `service_agreement_fee_tolerance`. When the agreement lists fee components, the invoice
    lines matched to each component must add up to it. A credit memo against an agreement
    is not fee-checked. Whether the bill date falls inside the agreement term is not
    checked: the policy does not ask for it.

91. **Bill date periods (#43 applied).** A bill date in an Open period passes. A Closed
    period passes too, because Task 9 posts it on the first day of the open period. A
    Future period follows `periods.future_dated_action`: `hold` (OTHER, confidence medium)
    or `post_to_open` (pass). A date in no period on the Periods tab, or a date outside an
    open period when there is not exactly one open period, always holds.

92. **A credit's original invoice: two separate cases (updated in Task 9).**
    - **No original invoice number printed → HOLD, OTHER.** Check `credit_original_number`:
      "credit memo does not name the original invoice (§9)". §9 says a credit is coded like
      the original bill and its description references the original invoice number, so
      without the number neither can be done. The lookup check below then reports "not
      checked", so the gap is listed once.
    - **Original number printed but not found → INFO, entered.** Check `credit_original`
      looks the printed `original_invoice_ref` up among all of the vendor's earlier bills
      (history, ledger, run), comparing letters and digits only, case ignored. Not found is
      INFO "original invoice not found"; the credit is still entered, and §13 routes credits
      to AP Manager review anyway.

93. **Documents that are not bills get two checks only.** A document of type `other` (e.g.
    a standalone lien waiver) gets the extraction and document type checks, held OTHER
    (§11). Matching issues would otherwise add NOPO or NEWVEND and route a stray document
    away from AP. Without an invoice (unreadable PDF) only the extraction issues are
    reported.

94. **"Not checked" when matching already holds.** A check that needs a vendor or a usable
    purchase document passes with "not checked: ..." when matching could not give one,
    because that matching issue already holds the document. If matching reported nothing
    and the input is still missing (e.g. a pay application with no subcontract), the check
    holds by itself.

95. **Vendor data coding needs.** `rules.yaml vendors.coding_fields` lists the Vendor fields
    that must be filled on every bill (`terms`, Policy §7: terms come from the vendor
    master, never the invoice). A blank one is OTHER naming the Vendors tab column.

96. **Summary, primary route and confidence.** `summarize(checks, rules)` lists the
    exception codes and routes in `rules.yaml route_priority` order, and the primary route
    is the first one's route. The list must name every exception key once. Confidence is
    low when an extraction issue holds the document. It is medium when a check flags a
    judgment call: a future-dated hold, a fuzzy vendor match, a suggested PO, or an
    inferred category (#80). It is high otherwise, whether a clear rule failed or
    everything passed. INFO reasons are listed separately. The pipeline (Task 11) builds the
    Decision.

97. **The prior billings interface.** `PriorBillings` has `billed_against(doc_no)`,
    `bills_for(vendor_id, doc_no=None)` (all the vendor's bills when doc_no is None, for
    the credit lookup) and `bills_against(doc_no)`, which was added so the OVERPO reason
    can show history and run amounts separately. `HistoryBillings` is the simple version:
    the bill history plus bills added with `plus()`. `from_invoice` turns an entered
    document into a bill (printed total, negative for credits). Task 8 adds the ledger
    behind the same interface.

## Duplicates and ledger (Task 8)

98. **The invoice number key.** Upper case, every `duplicates.invoice_number.separators`
    character removed (`" "` covers any whitespace), and `generic_prefixes` dropped from the
    start, longest first and repeatedly ("Invoice No. 123" → `123`). A prefix is dropped
    only when a separator or a digit follows it and something is left, so `NOVA-12` and
    `INVENTORY-7` keep their letters and `INV` alone stays `INV`. Keys are recomputed from
    the printed number (`invoice_no_raw`) with the current rules every run; the stored
    `invoice_key` is the key at the time and is used only when no printed number was kept.
    `NO` is quoted in `rules.yaml` because YAML reads a bare NO as false.

99. **Numeric core.** Digits only, leading zeros dropped. It is compared only when the keys
    differ, for the same vendor. The same amount is DUP (confidence high). A different
    amount is held OTHER "possible duplicate of X" for the AP Manager, with confidence
    medium, because the policy does not say what to do with near-matches and §1 says hold
    rather than guess. A credit memo and a bill are never compared by numeric core (a credit
    "CM-604102" against invoice "604102" is not a resend). The exact key is compared
    whatever the document type.

100. **Same file is a duplicate.** A document whose SHA-256 equals that of an entered
     document (ledger or this run) is DUP whatever vendor or number was read, even when the
     vendor is not identified. APINBOX_0019 has the same bytes as 0003.

101. **Merged vendors are in `rules.yaml` (as the task asked), checked against the
     workbook.** The vendor master only has the note "Merged into V1002". `vendors.merged_into`
     maps V1092 → V1002. When the duplicate sources are built, each retired ID must be on
     the Vendors tab and not Active and each surviving ID Active, or the run stops naming
     the key. Chains are followed (A → B → C); a cycle fails at config load. The check sits
     in `core/dedupe.py` so the Task 3 loader is unchanged. The mapping is used for
     duplicates and prior billings only; matching still never chooses an inactive vendor.

102. **Every bill history row counts as entered**, whatever its status (Paid, Posted): it is
     in Sage Intacct or Entrata. The history keeps one row per bill, so it has no HELD rows.

103. **Revisions.** A document is a revision when `revised` is true or `replaces_invoice_no`
     is printed. Stamps are never used (REVISED is in the title; a REPRINT or PAST DUE copy
     is a plain resend). Its original is `replaces_invoice_no`, and its own number is
     checked too. If either is entered for the vendor → DUP (high, AP Manager): "revision of
     an invoice already entered ...; AP Manager to decide whether an adjustment is needed",
     with both amounts and the difference when they differ. If only held or never seen →
     not a duplicate; every other check runs (§10, §11). A revision whose original matches
     only by numeric core is OTHER "possible duplicate" (medium) whatever the amounts,
     because a revision is expected to change the amount.

104. **"Previously held" note.** A held earlier document is the same document when it has
     the same SHA-256, or the same vendor (after merges) and key. When either vendor is
     unknown (a NEWVEND hold), the same normalized printed name and key count, so a resend
     after the vendor is set up is recognised. The note is an INFO result (no exception
     key): "previously held in run R1 for NOPO and in run R2 for NOPO", with the codes as
     they were recorded (`hold_codes`). Documents held earlier in the same run are noted
     too ("earlier in this run (R2)"). A document with no vendor or no number is "not
     checked" (matching or extraction holds it), except for the same-file DUP and the note.

105. **A document's own earlier entry is not counted against it.** `for_document(invoice,
     match)` leaves out entries with the same vendor and key (or the key a revision
     replaces) from the billings the Task 7 checks see. Those documents are DUP anyway, so
     a resend gets one clear reason (DUP) instead of DUP plus an OVERPO or previous
     certificates mismatch caused by itself. No document that is not a duplicate is
     affected.

106. **Each entered bill is counted once** in the prior billings: for a vendor and key, the
     first of history, ledger, this run wins. This covers a bill that is in the history and
     was also entered by the tool, and a key with two ENTERED records. HELD records are never
     billings.

107. **Fields added to the ledger models (all optional).** `LedgerRecord.doc_type`,
     `gross_amount`, `retainage`, `billed_against` (new model `LedgerBilling`: document
     number + net amount), `hold_codes`. `amount` stays the bill total (net of retainage,
     negative for a credit). For a pay application `gross_amount` is the work completed
     this period and `retainage` the retainage withheld this period, negative, as in the
     bill history (148,500 − 14,850 = 133,650 on 0003). An ENTERED record must have
     `billed_against` adding up to `amount`, gross + retainage = amount, and no hold codes.
     A HELD record keeps the printed values unchecked. Today a document bills at most one
     purchase document; the list allows a split later. `PriorBill` gained optional
     `gross_amount`, `retainage`, `record_id`, `run_id` and `supdoc_id` for the reasons.

108. **The ledger file.** JSON of the `Ledger` model. Each append rewrites the whole file
     atomically (temp file in the same folder, fsync, rename) with the earlier records copied
     unchanged: append-only in content, atomic on disk. A missing file is an empty ledger;
     an unreadable one stops the run and is left as it is. `reset_ledger` renames the file
     to `outputs.ledger_backup_name` with a UTC timestamp (`ledger_backup_timestamp`,
     microseconds included) in the same folder, and refuses to overwrite an existing backup.
     The backup name and format are in `settings.yaml` because they are file names.

109. **The in-run list holds every decided document, entered and held**, as the same
     `LedgerRecord`s the pipeline will append at the end. So a document that appears twice
     in one inbox is DUP the second time if the first was entered, and gets the
     "previously held" note if it was held. The run's records reach the ledger only after
     the outputs are saved (Task 11).

110. **The duplicate check runs next to `run_checks`, not inside it.** The pipeline adds the
     `duplicate` CheckResult to the Task 7 results before `summarize`. DUP sorts by
     `route_priority` like any other code. Task 7's credit memo lookup (`credit_original`)
     still compares letters and digits; it was not switched to the new key.

## Coding and approvals (Task 9)

111. **One bill line per PO line.** Invoice lines mapped to the same PO line (Task 6) are
     summed into one bill line, with their tax. Lines are ordered by PO line number. The
     memo's `{item}` is the invoice line's text when one invoice line maps to the PO line,
     otherwise the PO line description (0010: "Telehandler, 10,000 lb class, ..." for the
     rental and its delivery). Delivery, freight and surcharges are invoice lines and follow
     their PO line through the mapping (§4).

112. **Tax.** A single tax total is split across the bill lines in proportion to their
     taxable amounts, rounded to the cent, with the rounding difference on the line with the
     largest taxable amount (by size, so credits work; the first on a tie). A line is
     taxable when the document marks it taxable; when the document marks no line either way,
     every line is taxable. The tax is part of the bill line amount ("follows the line") and
     the memo shows it ("incl. tax $416.00"). Printed tax with no taxable line, or lines +
     tax not equal to the total, cannot be coded (hold OTHER).

113. **Shared corporate software.** A vendor is shared software when its Vendor Type is in
     `coding.shared_software_vendor_types` (LedgerLoop: "Software"). On its invoices, a line
     whose description contains a `coding.one_time_service_keywords` word (whole word, case
     ignored) is a one-time service: one bill line per such invoice line, 100% to
     `gl.one_time_services_entity` on `gl.one_time_services_account`. Every other line is
     the subscription: their total (tax included) is split per the Allocation_Table in its
     row order, rounded, with the difference on `rounding.allocation_difference_to_entity`.
     A share that rounds to 0.00 gives no line. The one-time rule applies only to shared
     software: other corporate bills are one line per invoice line to the corporate entity
     on the vendor's Default GL (§3 "Vendor Default GL"; picking "the GL_Intacct account that
     fits" is a judgment the tool does not make). DEPARTMENT is the vendor's Owner Dept on
     every line (#71: invoices do not name a requesting department).

114. **Posting date by period status.** Open: the bill date. Future: the first day of the
     open period with `post_to_open`; with `hold` coding raises (Task 7 holds it first). Any
     other status (Closed) before the open period: the first day of the open period. A
     non-open, non-future period after the open period, a date in no period, or not exactly
     one open period cannot be coded. Only the Periods tab is used, never today's date.

115. **Entrata post month uses the same rule.** The master data has only Sage Intacct
     periods, so the Entrata Post Month is the first day of the period the posting date
     falls in: the bill date's month when it is open, otherwise the current open period
     (October 2026). Property Accounting may close Entrata months on another schedule; the
     handoff then needs a person.

116. **Due date and terms.** Due date = bill date + `coding.term_days[vendor terms]`,
     counted from the bill date even when the posting date moves (0007: bill 09/18, posted
     10/01, due 10/18). Terms are compared ignoring case and spacing; a term not in the map
     cannot be coded (no guessed number of days). A credit memo is due on its bill date, in
     Intacct (Adjustment) and in the Entrata handoff alike. TERM_NAME is the vendor master
     text.

117. **Entrata GL by keyword, from the agreement only.** The text searched is the fee
     component the invoice lines map to, or the agreement scope when it lists no components;
     the invoice's own wording is not used, so a vendor cannot change the GL by rewording.
     Keywords match as whole words or phrases. Exactly one `coding.entrata_gl_keywords` entry
     must match, and its GL must be on the GL_Entrata tab; none, or two different GLs
     ("pool and pest"), cannot be coded. One row per fee component the invoice bills, in the
     agreement's order; a component the invoice does not bill gets no row (Task 7's fee check
     holds a wrong fee). The GL list is in `rules.yaml`, as the task asked; it is not derived
     from the GL_Entrata account names, which overlap ("Pool & Spa Service" and "Pool & Spa
     Repairs").

118. **Credit memos in coding.** The two cases of #92 are decided by the rules (Task 7),
     not by coding: no original invoice number printed → held OTHER by
     `credit_original_number`; a printed number not found in the history → INFO, entered,
     and the description names the printed number. Coding keeps a `CodingError` for a
     credit with no original number only as a safety net, in case it is called on a
     document the rules did not pass. A credit memo whose total is not negative cannot be
     coded: signs are never flipped.

119. **Pay applications.** Gross = work completed this period, which must equal the sum of
     the continuation sheet lines. Retainage = gross × retainage % / 100 (#16), rounded, and
     must equal the printed retainage this period. Gross − retainage must equal the current
     payment due and the bill total. Any difference cannot be coded (retainage release or
     stored materials need a person). All pay application lines must map to one cost code
     and cost type (§5 codes one gross line). Zero retainage gives no retainage line. A pay
     application outside construction cannot be coded. The memo's `{item}` joins the
     continuation sheet descriptions ("Pay App 3 Building 2 slab on grade; Building 3 slab
     on grade").

120. **Text templates and shortening.** Descriptions and memos are `settings.yaml coding`
     templates, because they are output text, not policy. `{vendor_short}` is the vendor
     master name without `matching.legal_suffixes`, first `coding.vendor_short_words` (2)
     words ("Summit Framing", as in Example_Completed). Text over 80 characters is shortened
     at a word boundary in `{item}`, then `{project_name}`, then `{vendor_short}`, dropping
     trailing punctuation, an unclosed "(" and trailing stopwords (`matching.invoice_lines
     .stopwords`); invoice numbers, amounts and other placeholders are never cut. If the
     text still does not fit, or a placeholder has no value, coding raises. Corporate
     descriptions use no project name ("LedgerLoop Software Inv LL-2026-1184").

121. **Coding checks again what it writes.** Coding does not trust that earlier steps
     passed: it raises for an inactive vendor, an unknown project, an inactive purchase
     document, a GL that is unknown or forbidden, a cost type not allowed for its cost code,
     a job cost line (retainage included) without project, cost code and cost type, a
     corporate line with any of them, a bill line that is not positive (retainage and
     adjustment lines must be negative), a missing REFERENCE_NO on job cost, and lines that
     do not add up to the bill total. Construction lines always post to
     `categories.construction` entity and department (HPC / OPS), never the bill-to.

122. **Approvals.** A credit memo goes to `approvals.vendor_credit` (AP Manager review) in
     every category, Entrata included. The construction approval basis is the pay
     application's gross before retainage, otherwise the bill total with tax (#2); the other
     categories use the bill total. Thresholds are strictly greater (#1). The corporate
     approver is `coding.department_head_format` with the department ID ("Department head,
     IT", #7). The Entrata_Handoff has one Approver column, so several approvers are joined
     with `coding.approver_separator` ("; "). An approver that cannot be determined (no
     project approver, no department) cannot be coded: approvers are never guessed.

123. **Where the coding results live.** `CodingResult` is defined in `core/coding.py`, like
     `ReferenceLoad` (#39), so `models/` keeps only data shared across steps. BillLine and
     EntrataRow keep dates as `date`; `format_date` (settings `coding.date_format`) writes
     them for the import file (Task 10) and the log. `ApprovalError` is separate from
     `CodingError` so `approvals.py` does not import `coding.py`.

## Outputs (Task 10)

124. **The approval basis is decided by coding, not by the writer (decided with the user).**
     approvals.csv must give the basis for an additional approver, but `Decision` had
     neither the document type nor the gross work, and recomputing them in the writer
     would be business logic. So `approvals.approval_basis()` writes one text per
     additional approver ("VP Construction: gross work $148,500.00 exceeds $100,000.00",
     `settings.yaml coding.approval_basis_format` and `approval_basis_labels`), coding puts
     it in `CodingResult.approval_basis`, and `Decision` gained two optional fields,
     `doc_type` and `approval_basis`, for the pipeline (Task 11) to fill. Nothing else
     changed in Tasks 2 and 9.

125. **Column order comes from the template; text formats from settings.** The Intacct and
     Entrata headers are read from the template's header rows every run, and each header
     maps to the model field with the same name in snake_case. A header with no field, or a
     field with no header, stops the writer. The exception log and approvals columns are
     `settings.yaml reports.*_columns` (name → header, in the order written). Amounts are
     written as `1271.29` / `-14850.00` (2 decimals, no separator, never `-0.00`); dates use
     `coding.date_format`; a value not used is blank. CSVs are `reports.csv_encoding`
     (`utf-8`, no BOM; `utf-8-sig` adds one for Excel) with the csv module's quoting.

126. **What the writer validates.** Before anything is written, as the task listed: every
     Field_Guide column marked `Required: Yes` is filled, each bill's lines add up to the
     decision's amount owed, no line uses a forbidden GL (`gl.forbidden_accounts`), and
     DESCRIPTION and LINE_MEMO fit `coding.max_text_length`. Also LINE_NO runs 1, 2, 3
     within each bill, rows belong to entered decisions, and each document's Entrata rows
     add up to its amount with descriptions that fit. Every failure is collected (bill,
     line, field) and the whole set is raised in document order, so one run shows all of
     them.
     **Job cost fields (updated before merge).** The Field_Guide's "Conditional" fields are
     checked row by row for consistency, without deciding which lines are job cost: a row
     with a TASK_ID (cost code) must also have PROJECT_ID, COST_TYPE_ID and REFERENCE_NO
     ("required for HPC job cost lines, including retainage lines"), and a row with a
     PROJECT_ID must have a TASK_ID. A corporate row with none of them passes. Whether a
     construction line is missing all of them at once is coding's check (#121), because
     only coding knows the category.

127. **Exception log rows.** A held document is one row, status `HOLD`: codes in
     `route_priority` order; one reason per failed HOLD check, in the same order (check
     order within a code), each written as `reports.hold_reason_format` ("NEWVEND: ...")
     so a reason can be told apart even when it contains the separator itself. Any INFO
     notes of a held document (e.g. "previously held in run R1 for NOPO") follow its hold
     reasons in the same cell. Primary route and all routes are the decision's routes. An
     entered document with INFO notes (INFO checks, then any other `info_notes`, without
     repeats) is one row with status `INFO` and the code and routes blank (#8). Entered
     documents with no notes get no row. Status is the Severity value (`HOLD` / `INFO`).

128. **Vendor name and amounts in the reports.** The vendor name is the vendor master name
     when the vendor is identified, otherwise the name as printed (`Decision.vendor_name`),
     so a NEWVEND row still says who sent it. The invoice number and amount are as printed
     (`Decision.invoice_no`, `Decision.amount`: the total, net of retainage on a pay
     application, negative for a credit). approvals.csv uses labels from
     `reports.doc_type_labels` and `category_labels` ("Pay Application", "Construction").

129. **Rows are in document order.** Every file is sorted by SUPDOC_ID, whatever order the
     decisions come in; lines keep their LINE_NO order within a bill, and split Entrata rows
     stay separate in coding's order.

130. **The filled template.** `ap_import.xlsx` is the template workbook opened and saved
     with openpyxl, Import_Template and Entrata_Handoff filled from row 2 with the same rows
     as the CSVs. Amounts and LINE_NO are numbers (amounts with `reports.xlsx_amount_format`
     "0.00"), as in Example_Completed, so Excel can total them; dates and IDs are the CSV
     text, so `03300` keeps its zero and dates read MM/DD/YYYY. The Entrata_Handoff notes
     under the header are pushed down below the data rather than overwritten, and the
     autofilter range is extended. Field_Guide and Example_Completed are not touched.
     `reports.write_filled_template: false` turns it off. The CSVs are the files to upload.

131. **Writing is all or nothing.** Validation runs before any file exists. The files are
     then written into a temporary folder inside the run folder (`outputs.staging_prefix`),
     and renamed into the run folder only when all are written; a failure while moving
     removes the files already moved, and the temporary folder is always removed. Every
     file is written even with no rows (header only), so a rerun that enters nothing leaves
     an empty Intacct file as evidence. One execution-log event (`step: outputs`) lists the
     files and row counts (the xlsx counts both tabs), or the validation errors (`ERROR`).

## Pipeline (Task 11)

132. **Every decided document joins the in-run list, not only entered ones.** The task says
     an entered document is added to PriorBillings' in-run list at once. The pipeline adds
     every document's ledger record (`prior.plus_run`), entered or held, as Task 8's design
     says. Only ENTERED records count as billings or duplicates. A HELD one only gives a
     later copy in the same batch its "previously held earlier in this run" note. The
     in-run list is the same list of records appended to the ledger at the end.

133. **Offline mode is a small change to extraction (Task 5).** `extract_invoice` gained
     `offline=False` and the issue kind `offline`. With `--offline` the cache is used as
     usual, and a miss returns no invoice with the issue "not extracted: offline run, ...".
     The client is never called, so no API key is needed. The issue holds the document
     OTHER through the existing extraction check, with confidence low. Its HELD ledger
     record has no invoice (file name and SHA-256 only), so a later online run of the
     same file gets the "previously held" note. Doing the cache lookup in the pipeline
     instead would have copied the cache key logic.

134. **The API key is needed only when a document needs the API (updated before merge).** A
     run without `--offline` makes a client only when `ANTHROPIC_API_KEY` is set, and never
     asks for the key at the start. With no key, extraction still uses the cache. A fully
     cached run then succeeds exactly as it would with a key, with 0 API calls. A cache miss
     with no key gets the extraction issue `no_api_key` ("not extracted:
     ANTHROPIC_API_KEY not set, ...", the variable named by `llm.api_key_env`). That holds
     the document OTHER with confidence low, like an offline miss, and the run goes on.
     `extract_invoice` reads a `None` client outside offline mode as "no key". The first
     draft of Task 11 stopped a non-offline run with no key at the start (exit 2), which
     blocked runs that never needed the API. `ap-extract` still requires the key, because
     extracting is its whole purpose.

135. **Run ids and labels.** The run id is `outputs.run_id_format` with the start time (UTC,
     `run_timestamp_format`, to the second) and the label. The label defaults to the inbox
     folder name and must match `outputs.run_label_pattern` (letters, digits, `-`, `_`), so
     it cannot climb out of `runs/`. An existing run folder is never reused or overwritten:
     a second run with the same label in the same second stops (exit 1) instead of getting
     a made-up suffix.

136. **What stops a run, and what holds a document.** A stop is anything that makes the run
     as a whole untrustworthy: config, reference data, PO index, ledger unreadable, vendor
     merge config, prompt files, output validation or writing, ledger append. Exit 1, a
     `failed` manifest, nothing added to the ledger. Anything that goes wrong for one
     document is a hold. A `CodingError` adds a HOLD check `coding` (OTHER, "cannot be
     coded: <reason>") and the checks are summarized again. An unexpected exception
     replaces that document's checks with one HOLD check `processing` (OTHER,
     "processing error: <type>: <message>"), confidence low, because the document was not
     fully checked. Its HELD ledger record is built from the extraction if there is one,
     else from the file's SHA-256.

137. **The ledger is written only after the outputs, and a failed ledger write is loud.** If
     `write_outputs` fails, no records are appended. If the outputs are saved but the
     ledger append then fails (disk full, permissions), the run is marked `failed` and the
     message says the files were written but the ledger was not: do not upload them, fix
     the ledger and run again. The files cannot be rolled back silently, and a rerun would
     produce them again in a new folder.

138. **Ledger exception keys are in route_priority order** (the summary's order, as Task 10's
     test helper did), so `hold_codes` read like the exception log.

139. **Manifest counts.** `held_by_code` counts a document under each of its codes (0004
     counts for NEWVEND and OTHER), in route_priority order. `duplicates` = held documents
     with DUP. `info_notes` = INFO notes on all documents (a held document's "previously
     held" note counts). `info_rows` = entered documents with notes, i.e. the exception
     log's INFO rows. `llm.calls` counts API requests, schema retries included. The code
     version is the package version, `git rev-parse HEAD` and whether the working tree has
     uncommitted changes, each null when not available. A failed run's manifest has the
     counts of the documents decided before it stopped.

140. **`ap-run --inbox` is required and takes one folder.** Task 1's placeholder (`ap-run`
     printing "config OK", repeatable `--inbox`) is replaced. One run = one inbox = one run
     folder and one manifest. `inputs.invoice_batches` is still validated and used by the
     tests, but `ap-run` processes only the folder it is given. `ap-runs` also loads and
     validates the config, so it is the quick config check now.

141. **`ap-reset-state`.** Without `--confirm` it changes nothing, explains what a reset
     does, and exits 1, so a script cannot reset by accident. With `--confirm` and no
     ledger, there is nothing to reset (exit 0). It calls Task 8's `reset_ledger`: the
     ledger is renamed, never deleted. The PO index (`reference/`) is not reset either: it
     is derived data and is synced at the start of every run anyway.

149. **Documents are processed in file-name order, and each entered document counts for the
     ones after it (recorded in Task 13; built in Task 11).** `inbox_files` sorts the inbox
     by file name, and the pipeline decides one document at a time in that order. Each
     decided document joins the in-run list at once (#132). An entered bill then counts in
     the PO balance (#87), the duplicate check and the credit lookup (#92) of every later
     document in the same run, but not of earlier ones. On the sample batches this shows in
     one place. In run 1, 0001 (Pinecrest, PO2410315-008) is checked before the 0011
     credit memo (−$2,160.00 on the same PO), so it is over the PO by $3,552.07. On the
     rerun the credit is in the ledger, and 0001 is over by $1,392.07. Both amounts are
     above the $500.00 tolerance, so 0001 is held OVERPO both times.
     File-name order was chosen because it is deterministic and reproducible. The same
     inbox gives the same order on any machine and file system (the folder listing order
     is not guaranteed), so a rerun and the evidence replay give the same results, and a
     reviewer can see the order. File times change when files are copied. Invoice date
     would need the extraction first, and it would still need a tie-break. The policy does
     not specify an order.
     On these batches, another order changes only these in-run balances, never which
     documents are held. Replaying the three evidence runs with each inbox in reverse
     order moved only 0001's run 1 balance (to $1,392.07); every document's status and
     exception codes were the same. This is a measured fact about these batches, not a
     guarantee. An order change can change a result when an in-run bill decides a rule:
     for example, a credit that brings an invoice back within the tolerance, or two copies
     of one invoice in one inbox (the first is entered, the second is DUP).

## Submission and live-session readiness (Task 12)

142. **The hardcoded-values test checks only values that matter.** `tests/test_hardcoded_values.py`
     (it replaces the Task 1 scanner in `test_config.py`) flags a literal in `src/` only when it is
     a folder or file name or a sheet name from `settings.yaml`, a dollar threshold or tolerance
     from `rules.yaml` (as a number, `"500.00"` or `"$100,000"` in text), a date or period
     (`10/01/2026`, `2026-10-01`, `October 2026`, `date(2026, 10, 1)`), an exception code (the
     whole literal), or a GL account, entity or vendor ID from `rules.yaml` and the master data
     workbook. Encodings, separators, date format strings, column headers, run id templates
     and ordinary words are allowed. Exception codes match only as a whole literal, because
     several are also words in reasons: matching them as words would flag "COI expired" in
     `rules.py` and "held (OTHER)" in the CLI help. The old scanner took every string under
     `inputs` and `outputs` as a token, which forced three workarounds: the "withhold
     retainage" keyword (#50, reverted to `retainage`), the separate `reports` section, and
     `ap-extract` reading its timestamp format from settings. The last two were left as they
     are, because moving them would not be simpler. Planted-value tests prove the scanner still
     catches a path, a file name, a sheet, a threshold (string, number and message), an
     exception code, a GL account, entity and vendor IDs, a date, a period and a `date()`
     call, and that it allows the generic strings above.

143. **A scanned PDF is sent as a PDF and held for a person to compare (Task 12).** A PDF
     whose pages have no text in their body (a scan) is sent to the model as the PDF itself
     (`input_mode: pdf`) whatever `llm.input_mode` says, instead of empty text, so the model
     reads the page image. The result records `input_mode: pdf` and `scanned: true`, the
     extraction log event says so, and the manifest counts scans (`llm.scanned`). The cache
     key uses the mode actually sent. Grounding cannot run (there is no text to find the
     invoice number or total in), so it is replaced by one `scanned` issue: "scanned PDF
     with no text layer ... AP to compare the extracted values with the PDF before entering
     it". Like every extraction issue it holds the document OTHER (AP Manager), confidence
     low. The arithmetic, pay application and required-value checks still run, and matching,
     the other rules and the duplicate check run as usual, so the exception log shows the
     vendor, number, amount and any other problem for the reviewer. Policy §1 says hold
     rather than guess, and a value read from an image that cannot be checked against the
     document is a guess until a person has looked. A scan with no cache entry in an
     offline run is held "not extracted: offline run", as any other miss.

144. **Files that cannot be read are documents, held OTHER with the reason (Task 12).** In
     `ap-run`, every file in the inbox is a document except names starting with
     `inputs.ignore_file_prefixes` (lock and hidden files), which are skipped and listed in
     the manifest, as are subfolders (with a trailing `/`). Extraction checks each file
     before opening it and holds it OTHER (issue `unreadable`, confidence low, AP Manager)
     with a reason that says what to do:
     - not named like a PDF (`inputs.invoice_glob`, case ignored, so `INVOICE.PDF` is a
       PDF): "not a PDF: 'x.txt' is a .txt file ...; AP to get the document as a PDF".
       Images (a phone photo of an invoice) are held the same way: only PDFs are read.
     - 0 bytes: "empty file (0 bytes) ...".
     - named `.pdf` but not starting with `%PDF-` in its first 1024 bytes: "named like a
       PDF but its content is not one ...".
     - pdfminer reports an encryption problem (a user password is needed, or an encryption
       it cannot open): "the PDF is password-protected ...; AP to ask the vendor for an
       unprotected copy". A PDF with only an owner password (empty user password) opens
       and is read normally.
     - any other read failure: "the PDF is damaged and cannot be read (<error>) ...".
     The model is never asked about such a file, and the run goes on. Each gets a HELD
     ledger record with its SHA-256. On a later run the same file is held again with the
     same reason. It does not get the "previously held" note, because the duplicate check
     needs an extraction to compare (`check_duplicate` reports "not checked: no invoice was
     read"). Adding a same-file note for unread documents would be a change to `dedupe.py`,
     left for later. `ap-extract` still lists non-PDF files as skipped, since it only
     extracts.

145. **`vendor_type_limits` is an optional control, not policy, and it is off (Task 12).** It
     was built as the worked example of "a new kind of rule" in `docs/RULE_CHANGES.md`, so
     that a likely live request ("hold any bill over $X from vendor type Y") is a
     `rules.yaml` edit rather than new code. Each entry lists Vendors tab Vendor Type values
     (case ignored), a threshold (strictly greater, #1) and an exception key, whose code and
     route come from `exception_codes`. The amount compared is the bill total as printed
     (tax included, net of retainage on a pay application). Credit memos are never held by
     it. An identified vendor whose Vendor Type is blank is held OTHER while any limit is
     set, because the limit cannot be checked (Policy §1). A document whose vendor is not
     identified is "not checked" here, since matching already holds it. The committed list
     is empty, so the results on the 20 invoices are the policy's alone.

146. **The extraction cache is committed; the evidence is regenerated, never edited (Task 12).**
     `cache/` was chosen over a seeding command because a fresh clone then reproduces the
     evidence with the README commands alone, offline and with no API key. It holds the 19
     live extractions of the 20 sample invoices, identical to `tests/fixtures/extracted/`.
     Entries from new live runs appear as untracked files there. Commit them only if they
     should become part of the reproducible record. A change to the prompt, model, input
     mode or output schema changes the cache key, so the committed entries stop matching.
     `tests/test_evidence.py` then fails, and the fixtures, cache and evidence must be
     regenerated together (README, For developers). `runs/`, `state/` and `reference/`
     stay git-ignored. The evidence folders are copies of real runs, made on a clean tree
     (`git_dirty: false` in each manifest). They were regenerated after #147, at the
     commit that made output paths relative (each manifest's `git_commit`), so they name
     only paths relative to the project root. Their CSVs are identical to the earlier
     evidence apart from run IDs. No code or config that affects a run has changed since:
     `tests/test_evidence.py` replays the three runs from `cache/` and matches all 12 CSVs,
     and `tests/test_relative_paths.py` finds no absolute path in them.

147. **Outputs name paths relative to the project root.** Manifests, execution logs and
     reports never contain an absolute machine path, so the evidence can be shared as is.
     The manifest's `inbox`, `config.settings_file` / `rules_file` and `ledger.path` are
     relative to `project_root` (`input_batches/Invoice_Batch_01`, `state/ledger.json`).
     The execution logger is given the project root. It writes every `Path` relative to it,
     and in text (error messages, tracebacks) it removes the project root, the code's
     folder and Python's folders, and writes the home folder as `~`. A folder outside the
     project, such as an inbox elsewhere, is written with `..` steps from the root. Only
     on Windows, with a different drive, is just the name kept. The terminal output of the
     commands still shows full paths, to make them easy to open. `tests/test_relative_paths.py`
     fails if a manifest, log or CSV of the evidence, a normal run, a run of unreadable
     files or a stopped run contains an absolute path.

148. **Which tests are `snapshot` tests is measured, not guessed.** Each of the ten changes in
     `docs/RULE_CHANGES.md` was applied to the real `rules.yaml` or workbook of a fresh clone,
     and the full suite run. Every test that failed under at least one change is marked
     `@pytest.mark.snapshot` (88 test functions, 163 items with their parameters), as is all
     of `tests/test_rule_changes.py`, whose rehearsals compare with the committed baseline.
     Then `pytest -m "not snapshot"` (820 items) was rerun under all ten changes, and it passed
     every time. One fixture was changed first: the `test_outputs` module fixture asserted
     which documents are entered, so any change errored all 30 writer tests. That assertion
     is now its own snapshot test, and the format tests stay unmarked. The quick-reference
     edits at the end of RULE_CHANGES.md (renaming a code, rounding mode, and so on) were not
     measured. If one of them trips an unmarked test, mark that test once it is confirmed to
     pin a result rather than a behavior. `--strict-markers` is on, so a misspelled marker
     fails.
