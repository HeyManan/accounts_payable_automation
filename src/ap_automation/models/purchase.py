"""Purchase document model: purchase order, subcontract or service agreement.

Filled by Task 4 (PO index) from the PDFs in the contracts folder. Read by Task 6 (matching),
Task 7 (over-PO, change orders, monthly fee), Task 9 (cost code and cost type per line).
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field, PositiveInt, model_validator

from ap_automation.models.types import (
    DataModel,
    Money,
    Number,
    Percent,
    PurchaseDocType,
    Sha256,
)


class PurchaseDocLine(DataModel):
    """One line of a PO, or the coded scope of a subcontract / service agreement.

    A subcontract excerpt has one header "Cost Code / Type" (e.g. 06100 / S); it becomes one
    line. A service agreement's scope components (e.g. grounds $3,150, pest $700) become
    lines without cost codes.
    """

    line_no: PositiveInt
    description: str | None = None
    cost_code: str | None = None
    cost_type: str | None = None
    pricing: str | None = None  # as printed, e.g. "$38.40 per ton plus tax"
    # Parsed from `pricing` when it states a rate (Task 4): "$38.40 per ton" -> 38.40, "ton".
    # Used to suggest a likely PO for an invoice without a PO reference.
    unit_rate: Number | None = None
    unit: str | None = None
    amount: Money | None = None


class ChangeOrder(DataModel):
    """One row of a subcontract's change order log.

    `status` is as printed ("Executed", "Pending, not executed"). `executed` is True only
    when the log clearly says executed; None when unclear (a rule must then hold).
    """

    co_id: str  # e.g. "CO2"
    description: str | None = None
    status: str
    executed: bool | None = None
    co_date: date | None = None
    amount: Money | None = None
    note: str | None = None  # e.g. "Submitted 09/28/2026. Under review by PM. Not approved."


class PurchaseDoc(DataModel):
    """A PO, subcontract or service agreement an invoice can bill against.

    Filled by Task 4. Read by Tasks 6, 7 and 9.

    Amounts: `total` is the PO total; `original_contract` and `revised_contract` (executed
    change orders only, as printed) are for subcontracts; `monthly_fee` is for service
    agreements. Fields the document does not have are None.
    """

    doc_no: str  # e.g. "PO2410315-014", "SC2410315-06", "SA-PGSIM-2026"
    doc_type: PurchaseDocType
    issuer_name: str | None = None  # Hillpointe entity that issued it
    vendor_id: str | None = None  # as printed on the document, e.g. "(V1002)"
    vendor_name: str | None = None
    project_id: str | None = None
    project_name: str | None = None
    owner_name: str | None = None  # service agreements: the owner entity as printed
    description: str | None = None  # PO description or contract scope
    status: str | None = None  # as printed, e.g. "Open"
    doc_date: date | None = None  # PO date or effective date
    total: Money | None = None
    original_contract: Money | None = None
    revised_contract: Money | None = None
    lines: list[PurchaseDocLine] = Field(default_factory=list)
    change_orders: list[ChangeOrder] = Field(default_factory=list)
    retainage_pct: Percent | None = None  # 10 = 10%
    monthly_fee: Money | None = None
    term_start: date | None = None
    term_end: date | None = None
    # Subcontracts (Task 4): whether the contract itself requires a lien waiver with each
    # application (Article 5.3), and that clause as printed (it names the waiver type,
    # e.g. "conditional ... for the current payment amount"). None = not stated.
    lien_waiver_required: bool | None = None
    lien_waiver_clause: str | None = None
    source_file: str
    source_sha256: Sha256


class PurchaseDocIndexEntry(DataModel):
    """One contracts-folder file in the PO index (Task 4).

    `source_file` is the file name inside the contracts folder.

    An inactive entry explains a hold only: its file was removed, failed validation, or
    could not be fully parsed (`parse_error`; `doc` then holds only the number and type that
    were read). Its lines and amounts must never be used for coding or PO balance checks;
    `core.po_index.usable_purchase_doc` is the only way to the document of an entry.
    """

    source_file: str
    source_sha256: Sha256
    indexed_at: datetime
    active: bool
    deactivated_at: datetime | None = None
    inactive_reason: str | None = None
    parse_error: str | None = None  # set when the file could not be fully parsed
    doc: PurchaseDoc

    @model_validator(mode="after")
    def _consistent(self) -> PurchaseDocIndexEntry:
        if (self.doc.source_file, self.doc.source_sha256) != (
            self.source_file,
            self.source_sha256,
        ):
            raise ValueError("source_file / source_sha256 differ from the document's")
        if self.active and (self.deactivated_at or self.inactive_reason):
            raise ValueError("an active entry has no deactivated_at or inactive_reason")
        if not self.active and not (self.deactivated_at and self.inactive_reason):
            raise ValueError("an inactive entry needs deactivated_at and inactive_reason")
        if self.active and self.parse_error:
            raise ValueError("an entry with a parse error cannot be active")
        return self


class PurchaseDocIndex(DataModel):
    """The saved PO index: every purchase document file seen, keyed by file name.

    `parser_fingerprint` identifies the parser version and template layout that produced
    the entries; when it changes, every file is parsed again.
    """

    parser_fingerprint: Sha256
    updated_at: datetime
    entries: dict[str, PurchaseDocIndexEntry] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _keys_and_unique_active(self) -> PurchaseDocIndex:
        seen: dict[str, str] = {}
        for key, entry in self.entries.items():
            if key != entry.source_file:
                raise ValueError(f"entry key {key!r} differs from its source_file")
            if not entry.active:
                continue
            doc_no = entry.doc.doc_no.strip().casefold()
            if doc_no in seen:
                raise ValueError(
                    f"{entry.doc.doc_no} is active in both {seen[doc_no]} and {key}"
                )
            seen[doc_no] = key
        return self
