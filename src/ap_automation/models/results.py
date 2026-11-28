"""Pipeline result models: match, checks, output rows, the decision and the ledger.

The validators here only keep each record internally consistent (e.g. a held document has
no bill lines). They make no policy decisions.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import AwareDatetime, Field, JsonValue, PositiveInt, field_validator, model_validator

from ap_automation.models.types import (
    Category,
    Confidence,
    DataModel,
    DecisionStatus,
    DocType,
    MatchIssueKind,
    Money,
    Number,
    PurchaseDocType,
    Severity,
    Sha256,
    VendorMatchMethod,
)


class LineMatch(DataModel):
    """Which purchase-doc line one document line bills against.

    `doc_line_no` is 1-based: the position in ExtractedInvoice.lines, or in pay_app.lines for
    a pay application.
    """

    doc_line_no: PositiveInt
    purchase_doc_line_no: PositiveInt | None = None
    cost_code: str | None = None
    cost_type: str | None = None
    # Task 6: the change order in the subcontract's log that this pay application line bills
    # (e.g. "CO2" for "Change Order 2: ..."). Task 7 checks whether it is executed.
    change_order_id: str | None = None
    basis: str  # why this line was mapped here (or why it could not be)


class MatchIssue(DataModel):
    """One thing matching found wrong or could not determine (Task 6).

    `kind` is from a fixed internal list; `message` is plain English with the values involved.
    Matching assigns no exception code or route: the rules (Task 7) do.
    """

    kind: MatchIssueKind
    message: str


class MatchResult(DataModel):
    """How one document was tied to a vendor, a purchase doc, a project and an entity.

    Filled by Task 6 (matching). Read by Task 7 (rules), Task 9 (coding), Task 11 (pipeline).
    None means "not determined"; the rules then hold the document.
    `likely_purchase_doc_no` is only a hint for the exception log (Policy §6); it is never
    used for coding.

    `purchase_doc_no` is set only for an active (usable) index entry. `reference_no` is the
    number pulled out of the printed reference, whether or not it is an indexed document
    (e.g. "OF-2024-0332" from "Order Form OF-2024-0332").
    """

    vendor_id: str | None = None
    vendor_match_method: VendorMatchMethod
    vendor_match_score: Number | None = None  # 0-100 name similarity to the chosen vendor
    vendor_match_note: str | None = None
    reference_no: str | None = None
    purchase_doc_no: str | None = None
    purchase_doc_type: PurchaseDocType | None = None
    likely_purchase_doc_no: str | None = None
    likely_purchase_doc_reason: str | None = None  # why it was suggested (exception log only)
    project_id: str | None = None
    category: Category | None = None
    system: str | None = None
    posting_entity: str | None = None
    department: str | None = None
    bill_to_entity_id: str | None = None  # Hillpointe entity the document is addressed to
    bill_to_valid: bool | None = None
    bill_to_corrected_from: str | None = None  # set when posted to a different entity
    line_matches: list[LineMatch] = Field(default_factory=list)
    issues: list[MatchIssue] = Field(default_factory=list)

    @property
    def issue_kinds(self) -> list[str]:
        """The kinds of the issues, in order, without repeats."""
        return list(dict.fromkeys(i.kind for i in self.issues))

    @model_validator(mode="after")
    def _vendor_method_consistent(self) -> MatchResult:
        if (self.vendor_id is None) != (self.vendor_match_method == "none"):
            raise ValueError("vendor_match_method must be 'none' exactly when vendor_id is None")
        return self


def _reject_floats_in(value: Any, path: str) -> None:
    if isinstance(value, float):
        raise ValueError(f"details{path}: floats are not allowed; use a string such as '{value}'")
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_floats_in(item, f"{path}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _reject_floats_in(item, f"{path}[{i}]")


class CheckResult(DataModel):
    """The outcome of one rule check on one document.

    Filled by Task 7 (rules) and Task 8 (dedupe). Read by Task 10 (exception log) and
    Task 11 (decision).

    - passed=True: nothing to report; severity and exception_key are None.
    - passed=False, severity="HOLD": the document is not entered; exception_key is the purpose
      key from rules.yaml `exception_codes` (e.g. "duplicate"), not the code itself.
    - passed=False, severity="INFO": entered, but noted in the exception log (e.g. a bill-to
      correction). exception_key may be None.

    `reason` is plain English with the numbers. `details` holds JSON values only (money as
    strings) so the record round-trips exactly.
    """

    check: str
    passed: bool
    exception_key: str | None = None
    severity: Severity | None = None
    reason: str
    details: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("details", mode="before")
    @classmethod
    def _no_floats(cls, value: Any) -> Any:
        _reject_floats_in(value, "")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> CheckResult:
        if self.passed and (self.severity is not None or self.exception_key is not None):
            raise ValueError("a passed check has no severity or exception_key")
        if not self.passed and self.severity is None:
            raise ValueError("a failed check needs a severity (HOLD or INFO)")
        if self.severity == "HOLD" and self.exception_key is None:
            raise ValueError("a HOLD needs an exception_key")
        return self


class BillLine(DataModel):
    """One row of the Sage Intacct bill import file.

    Field names are the template columns (Import_Template tab) in snake_case and in the same
    order, so the output writer maps them with `column.lower()`. Dates are dates; the writer
    formats them (MM/DD/YYYY). Header fields repeat on every line of the bill.

    Filled by Task 9 (coding). Read by Task 10 (outputs).
    """

    bill_no: str
    doc_type: str  # "Bill" or "Adjustment", as the template spells it
    vendor_id: str
    bill_date: date
    gl_posting_date: date
    due_date: date
    term_name: str
    reference_no: str | None = None
    description: str
    line_no: PositiveInt
    acct_no: str
    location_id: str
    department_id: str
    project_id: str | None = None
    task_id: str | None = None
    cost_type_id: str | None = None
    line_memo: str
    amount: Money
    supdoc_id: str


class EntrataRow(DataModel):
    """One row of the Entrata handoff list (Entrata_Handoff tab).

    Field names are the tab's columns in snake_case (spaces to underscores) and in the same
    order. `post_month` is the first day of the posting month.

    Filled by Task 9 (coding). Read by Task 10 (outputs).
    """

    property: str
    owner_entity: str
    project_id: str
    vendor_id: str
    vendor_name: str
    invoice_no: str
    invoice_date: date
    post_month: date
    due_date: date
    entrata_gl: str
    description: str
    amount: Money
    approver: str
    supdoc_id: str

    @field_validator("post_month")
    @classmethod
    def _first_of_month(cls, value: date) -> date:
        if value.day != 1:
            raise ValueError("post_month must be the first day of the month")
        return value


class Decision(DataModel):
    """The final outcome for one document: entered (with its output rows) or held.

    Built by Task 11 (pipeline) from the results of Tasks 6-9. Read by Task 10 (exception log,
    approver summary) and Task 8 (ledger update).

    Consistency (Policy §11, "a held document is not entered at all, including any part of
    it"): HELD has no output rows, at least one failed HOLD check and at least one route.
    ENTERED has output rows, approvers and no failed HOLD check.
    """

    supdoc_id: str
    source_file: str
    vendor_id: str | None = None
    vendor_name: str | None = None
    invoice_no: str | None = None
    amount: Money | None = None
    doc_type: DocType | None = None  # Task 10: as extracted (invoice, pay_application, ...)
    category: Category | None = None
    system: str | None = None
    status: DecisionStatus
    checks: list[CheckResult] = Field(default_factory=list)
    routes: list[str] = Field(default_factory=list)
    confidence: Confidence
    confidence_reason: str
    approvers: list[str] = Field(default_factory=list)
    # Task 10: why each additional approver is needed (CodingResult.approval_basis).
    approval_basis: list[str] = Field(default_factory=list)
    bill_lines: list[BillLine] = Field(default_factory=list)
    entrata_rows: list[EntrataRow] = Field(default_factory=list)
    info_notes: list[str] = Field(default_factory=list)
    match: MatchResult | None = None

    @property
    def exception_keys(self) -> list[str]:
        """Purpose keys of the failed HOLD checks, in check order, without repeats."""
        keys: list[str] = []
        for c in self.checks:
            if not c.passed and c.severity == "HOLD" and c.exception_key not in keys:
                keys.append(c.exception_key)  # type: ignore[arg-type]  # HOLD implies a key
        return keys

    @model_validator(mode="after")
    def _consistent(self) -> Decision:
        has_rows = bool(self.bill_lines or self.entrata_rows)
        if self.status == "HELD":
            if has_rows:
                raise ValueError("a HELD document has no bill lines or Entrata rows")
            if not self.exception_keys:
                raise ValueError("a HELD document needs at least one failed HOLD check")
            if not self.routes:
                raise ValueError("a HELD document needs at least one route")
        else:
            if self.exception_keys:
                raise ValueError("an ENTERED document has no failed HOLD checks")
            if not has_rows:
                raise ValueError("an ENTERED document needs bill lines or Entrata rows")
            if not self.approvers:
                raise ValueError("an ENTERED document needs its approvers")
        for row in [*self.bill_lines, *self.entrata_rows]:
            if row.supdoc_id != self.supdoc_id:
                raise ValueError(f"output row supdoc_id {row.supdoc_id!r} != {self.supdoc_id!r}")
        return self


class LedgerBilling(DataModel):
    """One purchase document a ledger record billed against, with the net amount billed
    (after retainage; negative for a credit). Task 8."""

    doc_no: str
    amount: Money


class LedgerRecord(DataModel):
    """One processed document in the persistent ledger (the record of what was entered).

    Built by `core/ledger.py make_record` and appended by the pipeline (Task 11) after the
    run's outputs are saved. Read by Task 8 (duplicates, prior billings) on every later run.
    Append-only: a status change is a new record, never an edit.

    `invoice_key` is the normalized invoice number used for duplicate checks; `invoice_no_raw`
    is as printed. HELD records are kept so a resubmitted document can be recognized and
    checked again (Policy §11). ENTERED records carry no exception keys.

    Added in Task 8 (all optional): `doc_type`; `hold_codes` (the exception codes as they
    were when held); `billed_against` (purchase documents with the net amount per document);
    for pay applications `gross_amount` (work this period, before retainage) and `retainage`
    (withheld, negative), so gross + retainage = amount (the bill total).
    """

    vendor_id: str | None = None
    vendor_name: str | None = None  # as printed; the only identity when vendor_id is None
    invoice_key: str | None = None
    invoice_no_raw: str | None = None
    invoice_date: date | None = None
    doc_type: DocType | None = None
    amount: Money | None = None  # the bill total (net of retainage; negative for a credit)
    gross_amount: Money | None = None
    retainage: Money | None = None
    billed_against: list[LedgerBilling] = Field(default_factory=list)
    status: DecisionStatus
    exception_keys: list[str] = Field(default_factory=list)
    hold_codes: list[str] = Field(default_factory=list)
    run_id: str
    supdoc_id: str
    source_file: str
    source_sha256: Sha256
    recorded_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> LedgerRecord:
        if self.status == "HELD" and not self.exception_keys:
            raise ValueError("a HELD record needs its exception keys")
        if self.status == "ENTERED":
            if self.exception_keys or self.hold_codes:
                raise ValueError("an ENTERED record has no exception keys or hold codes")
            if self.vendor_id is None or self.invoice_key is None or self.amount is None:
                raise ValueError("an ENTERED record needs vendor_id, invoice_key and amount")
            if self.billed_against and sum(b.amount for b in self.billed_against) != self.amount:
                raise ValueError("an ENTERED record's billed_against amounts must add up to amount")
            if (self.gross_amount is not None and self.retainage is not None
                    and self.gross_amount + self.retainage != self.amount):
                raise ValueError("an ENTERED record needs gross_amount + retainage = amount")
        return self


class Ledger(DataModel):
    """The ledger file: every LedgerRecord, oldest first.

    Written and read by Task 8. Stored at settings `outputs.state_dir` / `outputs.ledger_file`.
    """

    records: list[LedgerRecord] = Field(default_factory=list)
