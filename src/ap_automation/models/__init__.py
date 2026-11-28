"""Shared data models used by every pipeline step. Data only: no I/O, no LLM calls, no rules.

    from ap_automation.models import ExtractedInvoice, Decision, Money

| Model             | Filled by                  | Module      |
|-------------------|----------------------------|-------------|
| Entity ... ReferenceData | Task 3 reference loader | reference |
| PurchaseDoc, PurchaseDocIndex | Task 4 PO index | purchase    |
| ExtractedInvoice  | Task 5 LLM extraction      | extraction  |
| MatchResult       | Task 6 matching            | results     |
| CheckResult       | Task 7 rules, Task 8 dedupe| results     |
| BillLine, EntrataRow | Task 9 coding           | results     |
| Decision          | Task 11 pipeline           | results     |
| LedgerRecord, Ledger | Task 8 dedupe / ledger  | results     |
"""

from ap_automation.models.extraction import (
    ExtractedInvoice,
    ExtractedLine,
    ExtractedPayApp,
    ExtractedPayAppLine,
    ExtractedVendor,
)
from ap_automation.models.purchase import (
    ChangeOrder,
    PurchaseDoc,
    PurchaseDocIndex,
    PurchaseDocIndexEntry,
    PurchaseDocLine,
)
from ap_automation.models.reference import (
    AllocationShare,
    CostCode,
    CostType,
    Department,
    EntrataGLAccount,
    Entity,
    HistoryBill,
    IntacctGLAccount,
    Period,
    Project,
    ReferenceData,
    Vendor,
)
from ap_automation.models.results import (
    BillLine,
    CheckResult,
    Decision,
    EntrataRow,
    Ledger,
    LedgerBilling,
    LedgerRecord,
    LineMatch,
    MatchIssue,
    MatchResult,
)
from ap_automation.models.types import (
    CENT,
    Category,
    Confidence,
    DataModel,
    DecisionStatus,
    DocType,
    ExtractionModel,
    Fraction,
    Last4,
    MatchIssueKind,
    Money,
    Number,
    Percent,
    PurchaseDocType,
    Severity,
    Sha256,
    VendorMatchMethod,
)

__all__ = [
    "CENT",
    "AllocationShare",
    "BillLine",
    "Category",
    "ChangeOrder",
    "CheckResult",
    "Confidence",
    "CostCode",
    "CostType",
    "DataModel",
    "Decision",
    "DecisionStatus",
    "Department",
    "DocType",
    "EntrataGLAccount",
    "EntrataRow",
    "Entity",
    "ExtractedInvoice",
    "ExtractedLine",
    "ExtractedPayApp",
    "ExtractedPayAppLine",
    "ExtractedVendor",
    "ExtractionModel",
    "Fraction",
    "HistoryBill",
    "IntacctGLAccount",
    "Last4",
    "Ledger",
    "LedgerBilling",
    "LedgerRecord",
    "LineMatch",
    "MatchIssue",
    "MatchIssueKind",
    "MatchResult",
    "Money",
    "Number",
    "Percent",
    "Period",
    "Project",
    "PurchaseDoc",
    "PurchaseDocIndex",
    "PurchaseDocIndexEntry",
    "PurchaseDocLine",
    "PurchaseDocType",
    "ReferenceData",
    "Severity",
    "Sha256",
    "Vendor",
    "VendorMatchMethod",
]
