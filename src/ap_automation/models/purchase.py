"""Purchase document model: purchase order, subcontract or service agreement.

Filled by Task 4 (PO index) from the PDFs in the contracts folder. Read by Task 6 (matching),
Task 7 (over-PO, change orders, monthly fee), Task 9 (cost code and cost type per line).
"""

from __future__ import annotations

from datetime import date

from pydantic import Field, PositiveInt

from ap_automation.models.types import DataModel, Money, Percent, PurchaseDocType, Sha256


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
    source_file: str
    source_sha256: Sha256
