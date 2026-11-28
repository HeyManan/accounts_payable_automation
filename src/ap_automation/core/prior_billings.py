"""Amounts already billed against purchase documents (Task 7; the full source is Task 8's).

The rules read earlier bills through the `PriorBillings` protocol:

    billed_against(doc_no)          net amount billed against a PO / subcontract / agreement,
                                    credits included (Policy §6 remaining PO balance)
    bills_against(doc_no)           those bills, for the breakdown shown in a hold reason
    bills_for(vendor_id, doc_no)    one vendor's bills (against doc_no, or all of them when
                                    doc_no is None), e.g. pay application history (Policy §5)

The pipeline uses `core/dedupe.py PriorDocuments`: the bill history, the ledger of earlier
runs and the documents entered earlier in the same run, with merged vendors mapped and each
bill counted once. `HistoryBillings` here is the simple version: the bill history plus an
in-memory list of bills, used by the Task 7 tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol

from ap_automation.core.po_index import doc_no_key
from ap_automation.models import ExtractedInvoice, HistoryBill, MatchResult, Money, ReferenceData
from ap_automation.models.types import DataModel

# Where an earlier bill was found: the ERP bill history, the ledger of earlier runs, or
# entered earlier in this run.
BillSource = Literal["history", "ledger", "run"]


class PriorBill(DataModel):
    """One bill already entered, as the rules need it. `amount` is the net amount billed
    against `doc_no` (after retainage; a credit is negative).

    Task 8 added the optional provenance and pay application fields: `gross_amount` and
    `retainage` (negative) for bills that have them, the history `record_id`
    (e.g. AP-260917), and the `run_id` / `supdoc_id` of a bill entered by this tool."""

    source: BillSource
    vendor_id: str
    bill_no: str
    doc_no: str | None = None  # the PO / subcontract / agreement it billed against
    bill_date: date | None = None
    amount: Money
    gross_amount: Money | None = None
    retainage: Money | None = None
    source_file: str | None = None  # the invoice PDF, for bills entered by this tool
    record_id: str | None = None
    run_id: str | None = None
    supdoc_id: str | None = None


class PriorBillings(Protocol):
    def billed_against(self, doc_no: str) -> Decimal: ...

    def bills_against(self, doc_no: str) -> list[PriorBill]: ...

    def bills_for(self, vendor_id: str, doc_no: str | None = None) -> list[PriorBill]: ...


def from_history(bill: HistoryBill) -> PriorBill:
    return PriorBill(
        source="history", vendor_id=bill.vendor_id, bill_no=bill.bill_no,
        doc_no=bill.reference, bill_date=bill.bill_date, amount=bill.bill_total,
        gross_amount=bill.gross_amount, retainage=bill.retainage, record_id=bill.record_id,
    )


def from_invoice(
    invoice: ExtractedInvoice, match: MatchResult, source: BillSource = "run"
) -> PriorBill:
    """The bill an entered document adds (its printed total against its purchase document).

    Raises ValueError when the document has no vendor, number or total: such a document is
    held and never entered, so it cannot be a prior bill.
    """
    if match.vendor_id is None or invoice.invoice_no is None or invoice.total is None:
        raise ValueError(
            f"{invoice.source_file}: an entered bill needs a vendor, a number and a total"
        )
    return PriorBill(
        source=source, vendor_id=match.vendor_id, bill_no=invoice.invoice_no,
        doc_no=match.purchase_doc_no, bill_date=invoice.invoice_date, amount=invoice.total,
        source_file=invoice.source_file,
    )


def _same_doc(bill: PriorBill, doc_no: str) -> bool:
    return bill.doc_no is not None and doc_no_key(bill.doc_no) == doc_no_key(doc_no)


@dataclass(frozen=True)
class HistoryBillings:
    """Bill history plus bills entered since (in memory). Immutable: `plus` returns a copy."""

    bills: tuple[PriorBill, ...] = ()

    @classmethod
    def from_reference(cls, ref: ReferenceData, entered: Iterable[PriorBill] = ()) -> HistoryBillings:
        return cls(tuple(from_history(b) for b in ref.history) + tuple(entered))

    def plus(self, *bills: PriorBill) -> HistoryBillings:
        return HistoryBillings(self.bills + bills)

    def bills_against(self, doc_no: str) -> list[PriorBill]:
        return [b for b in self.bills if _same_doc(b, doc_no)]

    def billed_against(self, doc_no: str) -> Decimal:
        return sum((b.amount for b in self.bills_against(doc_no)), Decimal(0))

    def bills_for(self, vendor_id: str, doc_no: str | None = None) -> list[PriorBill]:
        return [b for b in self.bills
                if b.vendor_id == vendor_id and (doc_no is None or _same_doc(b, doc_no))]


def total(bills: Sequence[PriorBill]) -> Decimal:
    return sum((b.amount for b in bills), Decimal(0))
