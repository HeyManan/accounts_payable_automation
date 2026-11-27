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
