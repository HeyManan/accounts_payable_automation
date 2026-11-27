"""Tests for the shared data models (src/ap_automation/models).

Examples are taken from the real documents: the Gulfline pay application (APINBOX_0003), the
Ridgeway two-line invoice (APINBOX_0015), the Pinecrest invoice and credit memo
(APINBOX_0001, APINBOX_0011), PO2410315-014, SC2410315-06, SA-PGSIM-2026, the master data,
the bill history and the import template's Example_Completed tab.
"""

from __future__ import annotations

import hashlib
import json
import types
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any, Union, get_args, get_origin

import openpyxl
import pytest
from pydantic import BaseModel, ValidationError

from ap_automation.config import Config, load_config
from ap_automation.models import (
    AllocationShare,
    BillLine,
    Category,
    ChangeOrder,
    CheckResult,
    CostCode,
    CostType,
    Decision,
    Department,
    EntrataGLAccount,
    EntrataRow,
    Entity,
    ExtractedInvoice,
    ExtractedLine,
    ExtractedPayApp,
    ExtractedPayAppLine,
    ExtractedVendor,
    HistoryBill,
    IntacctGLAccount,
    Ledger,
    LedgerRecord,
    LineMatch,
    MatchResult,
    Period,
    Project,
    PurchaseDoc,
    ReferenceData,
    Vendor,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"


@cache
def _config() -> Config:
    return load_config(SETTINGS, RULES)


@cache
def _sha(name: str) -> str:
    """SHA-256 of a real input document, found through the configured folders."""
    s = _config().settings.inputs
    folders = [*s.invoice_batches.values(), s.contracts_dir]
    for folder in folders:
        path = folder / name
        if path.is_file():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    raise FileNotFoundError(name)


# ---------------------------------------------------------------------------
# Realistic examples. Raw input is what the loader / LLM would hand over: money as strings.
# ---------------------------------------------------------------------------


def gulfline_pay_app() -> ExtractedInvoice:
    """APINBOX_0003: Gulfline Concrete pay app no. 3 with its conditional lien waiver."""
    return ExtractedInvoice.model_validate(
        {
            "source_file": "APINBOX_0003.pdf",
            "source_sha256": _sha("APINBOX_0003.pdf"),
            "doc_type": "pay_application",
            "document_title": "APPLICATION FOR PAYMENT",
            "vendor": {
                "name": "Gulfline Concrete Partners LLC",
                "address": "PO Box 4410, West Columbia, SC 29171",
                "phone": "(803) 555-0141",
                "email": "ar@gulflineconcrete.example",
                "remit_to": "Remit to address on file.",
            },
            "invoice_no": "GCP-0303",
            "invoice_date": "2026-09-30",
            "bill_to_name": "Hillpointe Construction, LLC",
            "bill_to_attention": "Accounts Payable",
            "bill_to_address": "631 W Morse Blvd, Suite 200, Winter Park, FL 32789",
            "ship_to": "Pointe Grand Columbia, Columbia, SC",
            "reference_raw": "Subcontract SC2410315-03",
            "terms_printed": "Net 30",
            "total": "133650.00",
            "pay_app": {
                "application_no": "3",
                "period_from": "2026-09-01",
                "period_to": "2026-09-30",
                "retainage_pct": "10",
                "original_contract_sum": "612000.00",
                "net_change_orders": "0.00",
                "contract_sum_to_date": "612000.00",
                "total_completed_to_date": "352500.00",
                "retainage_to_date": "35250.00",
                "total_earned_less_retainage": "317250.00",
                "previous_certificates": "183600.00",
                "current_payment_due": "133650.00",
                "lines": [
                    {
                        "description": "Building 2 slab on grade",
                        "this_period": "74250.00",
                        "retainage": "7425.00",
                    },
                    {
                        "description": "Building 3 slab on grade",
                        "this_period": "74250.00",
                        "retainage": "7425.00",
                    },
                ],
                "total_this_period": "148500.00",
                "total_retainage_this_period": "14850.00",
            },
            "lien_waiver_attached": True,
            "lien_waiver_type": "Conditional waiver and release on progress payment",
            "lien_waiver_amount": "133650.00",
            "lien_waiver_through_date": "2026-09-30",
            "notes": ["Lien waiver exceptions: Retainage withheld to date $35,250.00"],
        }
    )


def ridgeway_invoice() -> ExtractedInvoice:
    """APINBOX_0015: Ridgeway INV-20417, two lines plus a single tax total."""
    return ExtractedInvoice.model_validate(
        {
            "source_file": "APINBOX_0015.pdf",
            "source_sha256": _sha("APINBOX_0015.pdf"),
            "doc_type": "invoice",
            "document_title": "INVOICE",
            "vendor": {
                "name": "Ridgeway Equipment Rental Inc",
                "address": "2280 Augusta Rd, Lexington, SC 29072",
                "phone": "(803) 555-0177",
                "remit_to": "Ridgeway Equipment Rental Inc, 2280 Augusta Rd, Lexington, SC 29072",
            },
            "invoice_no": "INV-20417",
            "invoice_date": "2026-09-12",
            "bill_to_name": "Hillpointe Construction, LLC",
            "bill_to_attention": "Accounts Payable",
            "bill_to_address": "631 W Morse Blvd, Suite 200, Winter Park, FL 32789",
            "ship_to": "Pointe Grand Columbia jobsite, Columbia, SC",
            "reference_raw": "PO2410315-014",
            "terms_printed": "Net 30",
            "lines": [
                {
                    "description": "Telehandler 10K lb, 2 week rate (08/25/2026 to 09/07/2026), "
                    "Unit TH-1142",
                    "qty": "1",
                    "unit": "2WK",
                    "rate": "2650.00",
                    "amount": "2650.00",
                },
                {
                    "description": "Delivery and pickup, telehandler",
                    "qty": "1",
                    "unit": "EA",
                    "rate": "350.00",
                    "amount": "350.00",
                },
            ],
            "subtotal": "3000.00",
            "tax_amount": "240.00",
            "tax_description": "SC sales tax 6% + Richland local 2%",
            "total": "3240.00",
            "notes": ["Rental agreement RA-55120 on file."],
        }
    )


def pinecrest_credit_memo() -> ExtractedInvoice:
    """APINBOX_0011: Pinecrest credit memo CM-PBS-604102 against PBS-603977."""
    return ExtractedInvoice.model_validate(
        {
            "source_file": "APINBOX_0011.pdf",
            "source_sha256": _sha("APINBOX_0011.pdf"),
            "doc_type": "credit_memo",
            "document_title": "CREDIT MEMO",
            "vendor": {
                "name": "Pinecrest Building Supply Co",
                "address": "PO Box 9183, Columbia, SC 29290",
                "phone": "(803) 555-0190",
                "remit_to": "Pinecrest Building Supply Co, PO Box 9183, Columbia, SC 29290",
            },
            "invoice_no": "CM-PBS-604102",
            "invoice_date": "2026-10-02",
            "bill_to_name": "Hillpointe Construction, LLC",
            "bill_to_attention": "Accounts Payable",
            "ship_to": "Pointe Grand Columbia",
            "reference_raw": "PO2410315-008",
            "terms_printed": "N/A",
            "lines": [
                {
                    "description": "Return: 2x10x16 #2 SYP joist (original invoice PBS-603977)",
                    "qty": "100",
                    "unit": "EA",
                    "rate": "-20.00",
                    "amount": "-2000.00",
                }
            ],
            "subtotal": "-2000.00",
            "tax_amount": "-160.00",
            "tax_description": "SC sales tax 6% + Richland local 2%",
            "total": "-2160.00",
            "original_invoice_ref": "PBS-603977",
            "original_invoice_date": "2026-09-09",
            "notes": ["Credit applies to original invoice PBS-603977 dated 09/09/2026."],
        }
    )


def sterling_bank_change() -> ExtractedInvoice:
    """APINBOX_0006: Sterling invoice that asks to change bank details."""
    return ExtractedInvoice.model_validate(
        {
            "source_file": "APINBOX_0006.pdf",
            "source_sha256": _sha("APINBOX_0006.pdf"),
            "doc_type": "invoice",
            "vendor": {
                "name": "Sterling Grounds & Pest LLC",
                "address": "9 Commerce Ct, Suite 210, Greenville, SC 29607",
                "phone": "(864) 555-0199",
                "email": "accounts@sterling-grounds-pay.example",
                "bank_name": "First Lakeside Bank",
                "bank_account_last4": "9930",
            },
            "invoice_no": "SGP-11092",
            "invoice_date": "2026-10-03",
            "bill_to_name": "Pointe Grand Simpsonville",
            "bill_to_care_of": "Hillpointe Property Management, LLC",
            "reference_raw": "SA-PGSIM-2026",
            "lines": [
                {"description": "Grounds maintenance, October 2026", "qty": "1", "unit": "LS",
                 "rate": "3150.00", "amount": "3150.00"},
                {"description": "Monthly pest service, October 2026", "qty": "1", "unit": "LS",
                 "rate": "700.00", "amount": "700.00"},
            ],
            "subtotal": "3850.00",
            "total": "3850.00",
            "payment_instruction_change": True,
            "payment_instruction_text": "IMPORTANT: Our banking information has changed "
            "effective immediately. Please update your records and remit all future payments "
            "by ACH to: First Lakeside Bank, Routing XXXXX0614, Account ending 9930.",
        }
    )


def po_2410315_014() -> PurchaseDoc:
    return PurchaseDoc.model_validate(
        {
            "doc_no": "PO2410315-014",
            "doc_type": "purchase_order",
            "issuer_name": "Hillpointe Construction, LLC",
            "vendor_id": "V1002",
            "vendor_name": "Ridgeway Equipment Rental Inc",
            "project_id": "2410315",
            "project_name": "Pointe Grand Columbia",
            "description": "Blanket PO: equipment rental, Pointe Grand Columbia",
            "status": "Open",
            "doc_date": "2026-08-25",
            "total": "25000.00",
            "lines": [
                {
                    "line_no": 1,
                    "description": "Telehandler, 10,000 lb class, incl. delivery and pickup "
                    "(framing scope)",
                    "cost_code": "06100",
                    "cost_type": "E",
                    "pricing": "Rate per rental agreement",
                    "amount": "15000.00",
                },
                {
                    "line_no": 2,
                    "description": "Scissor lift, 19 ft electric, incl. delivery and pickup "
                    "(drywall scope)",
                    "cost_code": "09250",
                    "cost_type": "E",
                    "pricing": "Rate per rental agreement",
                    "amount": "10000.00",
                },
            ],
            "source_file": "PO2410315-014.pdf",
            "source_sha256": _sha("PO2410315-014.pdf"),
        }
    )


def sc_2410315_06() -> PurchaseDoc:
    return PurchaseDoc.model_validate(
        {
            "doc_no": "SC2410315-06",
            "doc_type": "subcontract",
            "issuer_name": "Hillpointe Construction, LLC",
            "vendor_id": "V1005",
            "vendor_name": "Summit Framing Group LLC",
            "project_id": "2410315",
            "project_name": "Pointe Grand Columbia",
            "description": "Rough carpentry and framing labor, Buildings 1 through 6",
            "doc_date": "2026-05-20",
            "original_contract": "884000.00",
            "revised_contract": "906500.00",
            "lines": [
                {"line_no": 1, "description": "Rough carpentry and framing labor",
                 "cost_code": "06100", "cost_type": "S", "amount": "884000.00"}
            ],
            "change_orders": [
                {"co_id": "CO1", "description": "Added corridor fire blocking",
                 "status": "Executed", "executed": True, "co_date": "2026-07-15",
                 "amount": "22500.00"},
                {"co_id": "CO2", "description": "Cabinet and grab bar blocking",
                 "status": "Pending, not executed", "executed": False,
                 "co_date": "2026-09-28", "amount": "18400.00",
                 "note": "Submitted 09/28/2026. Under review by PM. Not approved."},
            ],
            "retainage_pct": "10",
            "source_file": "SC2410315-06_Excerpt.pdf",
            "source_sha256": _sha("SC2410315-06_Excerpt.pdf"),
        }
    )


def sa_pgsim_2026() -> PurchaseDoc:
    return PurchaseDoc.model_validate(
        {
            "doc_no": "SA-PGSIM-2026",
            "doc_type": "service_agreement",
            "issuer_name": "Hillpointe Property Management, LLC",
            "vendor_id": "V1011",
            "vendor_name": "Sterling Grounds and Pest LLC",
            "project_id": "3206040",
            "project_name": "Pointe Grand Simpsonville",
            "owner_name": "Pointe Grand Simpsonville, LLC",
            "description": "Grounds maintenance ($3,150) and monthly pest service ($700)",
            "lines": [
                {"line_no": 1, "description": "Grounds maintenance", "amount": "3150.00"},
                {"line_no": 2, "description": "Monthly pest service", "amount": "700.00"},
            ],
            "monthly_fee": "3850.00",
            "term_start": "2026-01-01",
            "term_end": "2026-12-31",
            "source_file": "SA-PGSIM-2026_Service_Agreement.pdf",
            "source_sha256": _sha("SA-PGSIM-2026_Service_Agreement.pdf"),
        }
    )


def vendor_gulfline() -> Vendor:
    return Vendor(
        vendor_id="V1001",
        name="Gulfline Concrete Partners LLC",
        status="Active",
        vendor_type="Subcontractor",
        is_1099=True,
        terms="Net 30",
        remit_address="PO Box 4410, West Columbia, SC 29171",
        phone="(803) 555-0141",
        bank_last4="4471",
        coi_expiration=date(2027, 3, 31),
        w9_on_file=True,
        lien_waiver_required=True,
    )


def vendor_ledgerloop() -> Vendor:
    return Vendor(
        vendor_id="V1008",
        name="LedgerLoop Software Inc",
        status="Active",
        vendor_type="Software",
        is_1099=False,
        terms="Net 30",
        remit_address="88 Market St, Suite 400, Austin, TX 78701",
        phone="(512) 555-0109",
        bank_last4="5521",
        coi_note="N/A",
        w9_on_file=True,
        lien_waiver_required=False,
        default_gl="66025",
        owner_dept="IT",
        notes="Shared corporate platform. Allocate subscription per Allocation_Table.",
    )


def vendor_ridgeway_inactive() -> Vendor:
    return Vendor(
        vendor_id="V1092",
        name="Ridgeway Equipment Rentals",
        status="Inactive",
        terms="Net 30",
        bank_last4="0918",
        coi_expiration=date(2025, 6, 30),
        lien_waiver_required=False,
        notes="INACTIVE. Merged into V1002 in 2025. Do not use.",
    )


def history_ridgeway() -> HistoryBill:
    return HistoryBill.model_validate(
        {
            "record_id": "AP-260917", "system": "Sage Intacct", "vendor_id": "V1002",
            "vendor_name": "Ridgeway Equipment Rental Inc", "bill_no": "20417",
            "doc_type": "Bill", "bill_date": "2026-09-12", "entity": "HPC",
            "project_id": "2410315", "task_id": "06100", "cost_type_id": "E",
            "primary_gl": "53000", "reference": "PO2410315-014", "gross_amount": "3240",
            "retainage": "0", "bill_total": "3240", "status": "Posted",
            "entered_on": "2026-09-16",
        }
    )


def history_summit_04() -> HistoryBill:
    return HistoryBill.model_validate(
        {
            "record_id": "AP-260841", "system": "Sage Intacct", "vendor_id": "V1005",
            "vendor_name": "Summit Framing Group LLC", "bill_no": "SFG-2410-04",
            "doc_type": "Bill", "bill_date": "2026-08-31", "entity": "HPC",
            "project_id": "2410315", "task_id": "06100", "cost_type_id": "S",
            "primary_gl": "51000", "reference": "SC2410315-06", "gross_amount": "146000",
            "retainage": "-14600", "bill_total": "131400", "status": "Paid",
            "entered_on": "2026-09-03",
        }
    )


def reference_data() -> ReferenceData:
    return ReferenceData(
        entities={"HPC": Entity(entity_id="HPC", legal_name="Hillpointe Construction, LLC",
                                role="General contractor for Hillpointe developments",
                                entity_type="Construction", ap_system="Sage Intacct")},
        projects={"2410315": project_columbia()},
        departments={"OPS": Department(department_id="OPS", name="Operations",
                                       primary_entity="HPC")},
        gl_intacct={
            "51000": IntacctGLAccount(acct_no="51000", name="COGS - Subcontract",
                                      account_type="Expense", system="Sage Intacct",
                                      usage_notes="HPC job cost, cost type S"),
            "25000-25120": IntacctGLAccount(acct_no="25000-25120",
                                            name="Due To / Due From affiliates",
                                            account_type="Liability"),
        },
        gl_entrata={"6200-0085": EntrataGLAccount(gl_account="6200-0085",
                                                  name="Pool & Spa Service")},
        cost_codes={"06100": CostCode(cost_code="06100", description="Rough Carpentry and Framing",
                                      allowed_cost_types=["S", "M", "E"])},
        cost_types={"S": CostType(cost_type_id="S", description="Subcontract",
                                  cogs_account="51000")},
        vendors={v.vendor_id: v for v in (vendor_gulfline(), vendor_ridgeway_inactive())},
        allocation=[
            AllocationShare(entity_id="HCM", fraction="0.40"),
            AllocationShare(entity_id="HPC", fraction="0.35"),
            AllocationShare(entity_id="HPM", fraction="0.25"),
        ],
        periods=[
            Period(label="September 2026", start_date=date(2026, 9, 1),
                   end_date=date(2026, 9, 30), status="Closed"),
            Period(label="October 2026", start_date=date(2026, 10, 1),
                   end_date=date(2026, 10, 31), status="Open"),
        ],
        history=[history_ridgeway(), history_summit_04()],
    )


def project_columbia() -> Project:
    return Project(
        project_id="2410315", name="Pointe Grand Columbia", state="SC", owner_entity="PGCOL",
        ap_posting_entity="HPC", status="Active Construction", ap_system="Sage Intacct",
        approver="Project Manager, Pointe Grand Columbia",
    )


def ridgeway_match() -> MatchResult:
    return MatchResult(
        vendor_id="V1002",
        vendor_match_method="exact_name",
        purchase_doc_no="PO2410315-014",
        purchase_doc_type="purchase_order",
        project_id="2410315",
        category="construction",
        system="Sage Intacct",
        posting_entity="HPC",
        department="OPS",
        bill_to_entity_id="HPC",
        bill_to_valid=True,
        line_matches=[
            LineMatch(doc_line_no=1, purchase_doc_line_no=1, cost_code="06100", cost_type="E",
                      basis="telehandler rental matches PO line 1"),
            LineMatch(doc_line_no=2, purchase_doc_line_no=1, cost_code="06100", cost_type="E",
                      basis="telehandler delivery follows the telehandler line"),
        ],
    )


def summit_bill_lines() -> list[BillLine]:
    """Example_Completed tab: Summit Framing pay app 4."""
    header = dict(
        bill_no="SFG-2410-04", doc_type="Bill", vendor_id="V1005",
        bill_date=date(2026, 8, 31), gl_posting_date=date(2026, 8, 31),
        due_date=date(2026, 9, 30), term_name="Net 30", reference_no="SC2410315-06",
        description="Summit Framing Pay App 4 Pointe Grand Columbia",
        location_id="HPC", department_id="OPS", project_id="2410315", task_id="06100",
        cost_type_id="S", supdoc_id="APINBOX_0841",
    )
    return [
        BillLine(**header, line_no=1, acct_no="51000",
                 line_memo="Pay App 4 framing Bldg 4 and 5", amount="146000"),
        BillLine(**header, line_no=2, acct_no="20500",
                 line_memo="Retainage 10% Pay App 4", amount="-14600"),
    ]


def magnolia_entrata_row() -> EntrataRow:
    return EntrataRow(
        property="Pointe Grand Athens", owner_entity="PGATH", project_id="310522",
        vendor_id="V1012", vendor_name="Magnolia Pool Services LLC", invoice_no="MPS-4471",
        invoice_date=date(2026, 10, 1), post_month=date(2026, 10, 1),
        due_date=date(2026, 10, 31), entrata_gl="6200-0085",
        description="Pool and spa maintenance October 2026", amount="1475.00",
        approver="Community Manager, Pointe Grand Athens", supdoc_id="APINBOX_0008",
    )


def passed(check: str, reason: str) -> CheckResult:
    return CheckResult(check=check, passed=True, reason=reason)


def unappco_check() -> CheckResult:
    return CheckResult(
        check="change_orders",
        passed=False,
        exception_key="unapproved_change_order",
        severity="HOLD",
        reason="Pay app 5 bills Change Order 2 ($18,400.00, retainage $1,840.00); CO2 is "
        "'Pending, not executed' in the SC2410315-06 change order log.",
        details={"co_id": "CO2", "billed_this_period": "18400.00", "co_status": "Pending, not executed"},
    )


def summit_entered() -> Decision:
    return Decision(
        supdoc_id="APINBOX_0841", source_file="APINBOX_0841.pdf", vendor_id="V1005",
        vendor_name="Summit Framing Group LLC", invoice_no="SFG-2410-04", amount="131400.00",
        category="construction", system="Sage Intacct", status="ENTERED",
        checks=[
            passed("duplicate", "SFG-2410-04 not in history or ledger for V1005"),
            passed("coi", "COI expires 2027-04-30, on or after bill date 2026-08-31"),
        ],
        confidence="high", confidence_reason="All fields read cleanly and every check passed.",
        approvers=["Project Manager, Pointe Grand Columbia", "VP Construction"],
        bill_lines=summit_bill_lines(),
    )


def summit_held() -> Decision:
    return Decision(
        supdoc_id="APINBOX_0009", source_file="APINBOX_0009.pdf", vendor_id="V1005",
        vendor_name="Summit Framing Group LLC", invoice_no="SFG-2410-05", amount="103140.00",
        category="construction", system="Sage Intacct", status="HELD",
        checks=[passed("lien_waiver", "Vendor requires a lien waiver"), unappco_check()],
        routes=["Project Manager; return to subcontractor"],
        confidence="high", confidence_reason="CO2 status is explicit in the change order log.",
        match=MatchResult(vendor_id="V1005", vendor_match_method="exact_name",
                          purchase_doc_no="SC2410315-06", purchase_doc_type="subcontract",
                          project_id="2410315", category="construction"),
    )


def ledger_dup_record() -> LedgerRecord:
    return LedgerRecord(
        vendor_id="V1002", vendor_name="Ridgeway Equipment Rental Inc", invoice_key="20417",
        invoice_no_raw="INV-20417", invoice_date=date(2026, 9, 12), amount="3240.00",
        status="HELD", exception_keys=["duplicate"], run_id="20261127T120000Z",
        supdoc_id="APINBOX_0015", source_file="APINBOX_0015.pdf",
        source_sha256=_sha("APINBOX_0015.pdf"),
        recorded_at=datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc),
    )


def ledger_entered_record() -> LedgerRecord:
    return LedgerRecord(
        vendor_id="V1004", vendor_name="Pinecrest Building Supply Co", invoice_key="PBS604418",
        invoice_no_raw="PBS-604418", invoice_date=date(2026, 10, 6), amount="15102.07",
        status="ENTERED", run_id="20261127T120000Z", supdoc_id="APINBOX_0001",
        source_file="APINBOX_0001.pdf", source_sha256=_sha("APINBOX_0001.pdf"),
        recorded_at=datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc),
    )


EXAMPLES: dict[str, Callable[[], BaseModel]] = {
    "gulfline_pay_app": gulfline_pay_app,
    "ridgeway_invoice": ridgeway_invoice,
    "pinecrest_credit_memo": pinecrest_credit_memo,
    "sterling_bank_change": sterling_bank_change,
    "po_2410315_014": po_2410315_014,
    "sc_2410315_06": sc_2410315_06,
    "sa_pgsim_2026": sa_pgsim_2026,
    "vendor_gulfline": vendor_gulfline,
    "vendor_ledgerloop": vendor_ledgerloop,
    "vendor_ridgeway_inactive": vendor_ridgeway_inactive,
    "history_ridgeway": history_ridgeway,
    "project_columbia": project_columbia,
    "reference_data": reference_data,
    "ridgeway_match": ridgeway_match,
    "bill_line": lambda: summit_bill_lines()[1],
    "entrata_row": magnolia_entrata_row,
    "check_result": unappco_check,
    "decision_entered": summit_entered,
    "decision_held": summit_held,
    "ledger_held": ledger_dup_record,
    "ledger": lambda: Ledger(records=[ledger_entered_record(), ledger_dup_record()]),
}


# ---------------------------------------------------------------------------
# Examples validate, with the values from the documents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_validates(name: str) -> None:
    assert isinstance(EXAMPLES[name](), BaseModel)


def test_pay_app_math_is_carried_exactly() -> None:
    app = gulfline_pay_app().pay_app
    assert app is not None
    assert app.total_completed_to_date - app.retainage_to_date == app.total_earned_less_retainage
    assert app.total_earned_less_retainage - app.previous_certificates == app.current_payment_due
    assert sum(line.this_period for line in app.lines) == app.total_this_period
    assert app.retainage_pct == Decimal("10")


def test_ridgeway_lines_and_tax_add_up() -> None:
    inv = ridgeway_invoice()
    assert len(inv.lines) == 2
    assert sum(line.amount for line in inv.lines) + inv.tax_amount == inv.total == Decimal("3240.00")


def test_credit_memo_amounts_are_negative() -> None:
    cm = pinecrest_credit_memo()
    assert cm.total == Decimal("-2160.00")
    assert cm.lines[0].rate == Decimal("-20.00")
    assert cm.original_invoice_ref == "PBS-603977"


def test_subcontract_change_order_log() -> None:
    sc = sc_2410315_06()
    executed = sum(co.amount for co in sc.change_orders if co.executed)
    assert sc.original_contract + executed == sc.revised_contract
    assert [co.executed for co in sc.change_orders] == [True, False]


def test_po_lines_sum_to_total() -> None:
    po = po_2410315_014()
    assert sum(line.amount for line in po.lines) == po.total
    assert [line.cost_code for line in po.lines] == ["06100", "09250"]


def test_bill_lines_sum_to_amount_due() -> None:
    assert sum(line.amount for line in summit_bill_lines()) == Decimal("131400.00")


def test_decision_exception_keys() -> None:
    assert summit_held().exception_keys == ["unapproved_change_order"]
    assert summit_entered().exception_keys == []


def test_example_exception_keys_are_rules_yaml_purposes() -> None:
    purposes = set(type(_config().rules.exception_codes).model_fields)
    keys = {*summit_held().exception_keys, *ledger_dup_record().exception_keys}
    assert keys <= purposes


# ---------------------------------------------------------------------------
# Money: Decimal, floats rejected, whole cents, 2-decimal JSON strings
# ---------------------------------------------------------------------------


def _set_path(data: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    target: Any = data
    *parents, last = path.split(".")
    for part in parents:
        target = target[int(part)] if part.isdigit() else target[part]
    target[int(last) if last.isdigit() else last] = value
    return data


FLOAT_CASES = [
    ("ridgeway_invoice", "total"),
    ("ridgeway_invoice", "lines.0.amount"),
    ("ridgeway_invoice", "lines.0.qty"),
    ("gulfline_pay_app", "pay_app.current_payment_due"),
    ("gulfline_pay_app", "pay_app.retainage_pct"),
    ("gulfline_pay_app", "lien_waiver_amount"),
    ("po_2410315_014", "total"),
    ("po_2410315_014", "lines.1.amount"),
    ("sc_2410315_06", "change_orders.0.amount"),
    ("history_ridgeway", "bill_total"),
    ("bill_line", "amount"),
    ("entrata_row", "amount"),
    ("decision_entered", "amount"),
    ("ledger_held", "amount"),
]


@pytest.mark.parametrize(("name", "path"), FLOAT_CASES)
def test_float_is_rejected(name: str, path: str) -> None:
    model = EXAMPLES[name]()
    data = _set_path(model.model_dump(), path, 15102.07)
    with pytest.raises(ValidationError, match="floats are not accepted"):
        type(model).model_validate(data)


def test_float_rejected_in_json_input() -> None:
    answer = ridgeway_invoice().model_dump(mode="json")
    answer["total"] = 3240.0
    with pytest.raises(ValidationError, match="floats are not accepted"):
        ExtractedInvoice.model_validate_json(json.dumps(answer))


def test_float_rejected_for_fraction() -> None:
    with pytest.raises(ValidationError, match="floats are not accepted"):
        AllocationShare(entity_id="HCM", fraction=0.4)


def test_float_rejected_in_check_details() -> None:
    with pytest.raises(ValidationError, match="floats are not allowed"):
        CheckResult(check="over_po", passed=True, reason="ok", details={"billed": {"x": 1.5}})


@pytest.mark.parametrize("value", ["15102.07", "15102.070", 15102, Decimal("15102.07")])
def test_money_accepts_strings_ints_and_decimals(value: Any) -> None:
    line = ExtractedLine(amount=value)
    assert isinstance(line.amount, Decimal)
    assert line.amount == Decimal(str(value))


def test_money_is_normalized_to_cents_and_serialized_with_two_decimals() -> None:
    lines = summit_bill_lines()
    assert lines[0].amount.as_tuple().exponent == -2
    dumped = [json.loads(line.model_dump_json())["amount"] for line in lines]
    assert dumped == ["146000.00", "-14600.00"]
    assert json.loads(ridgeway_invoice().model_dump_json())["total"] == "3240.00"
    assert lines[0].model_dump()["amount"] == Decimal("146000.00")  # python mode keeps Decimal


@pytest.mark.parametrize("value", ["1.005", "NaN", "Infinity", "12,500.00", "$100.00", True])
def test_money_rejects_bad_values(value: Any) -> None:
    with pytest.raises(ValidationError):
        ExtractedLine(amount=value)


def test_percent_and_fraction_ranges() -> None:
    with pytest.raises(ValidationError):
        ExtractedPayApp(retainage_pct="110")
    with pytest.raises(ValidationError):
        AllocationShare(entity_id="HCM", fraction="40")


def test_number_keeps_precision() -> None:
    line = ExtractedLine(qty="412.5", rate="38.405")
    assert json.loads(line.model_dump_json())["rate"] == "38.405"


# ---------------------------------------------------------------------------
# JSON round trip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", EXAMPLES)
def test_json_round_trip(name: str) -> None:
    model = EXAMPLES[name]()
    restored = type(model).model_validate_json(model.model_dump_json())
    assert restored == model


@pytest.mark.parametrize("name", EXAMPLES)
def test_python_dict_round_trip(name: str) -> None:
    model = EXAMPLES[name]()
    assert type(model).model_validate(model.model_dump()) == model


# ---------------------------------------------------------------------------
# ExtractedInvoice JSON Schema is usable as a Claude structured output schema
# ---------------------------------------------------------------------------

ALLOWED_KEYWORDS = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "anyOf", "allOf", "$ref", "$defs", "description", "format",
}
ALLOWED_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
ALLOWED_FORMATS = {
    "date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid",
}


def _walk(node: Any, path: str, problems: list[str]) -> None:
    if isinstance(node, list):
        for i, item in enumerate(node):
            _walk(item, f"{path}[{i}]", problems)
        return
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if key not in ALLOWED_KEYWORDS:
            problems.append(f"{path}: unsupported keyword {key!r}")
        if key == "type" and value not in ALLOWED_TYPES:
            problems.append(f"{path}: unsupported type {value!r}")
        if key == "format" and value not in ALLOWED_FORMATS:
            problems.append(f"{path}: unsupported format {value!r}")
        if key in ("properties", "$defs"):
            for name, sub in value.items():
                _walk(sub, f"{path}.{name}", problems)
        elif key in ("items", "anyOf", "allOf"):
            _walk(value, f"{path}.{key}", problems)
    if node.get("type") == "object":
        if node.get("additionalProperties") is not False:
            problems.append(f"{path}: object without additionalProperties: false")
        if sorted(node.get("required", [])) != sorted(node.get("properties", {})):
            problems.append(f"{path}: not every property is required")


def _refs(node: Any) -> set[str]:
    if isinstance(node, dict):
        found = {node["$ref"].rsplit("/", 1)[-1]} if "$ref" in node else set()
        for value in node.values():
            found |= _refs(value)
        return found
    if isinstance(node, list):
        return set().union(*(_refs(v) for v in node)) if node else set()
    return set()


def test_extraction_schema_uses_only_supported_features() -> None:
    schema = ExtractedInvoice.model_json_schema()
    json.dumps(schema)  # plain JSON
    problems: list[str] = []
    _walk(schema, "$", problems)
    assert problems == []


def test_extraction_schema_is_not_recursive() -> None:
    defs = ExtractedInvoice.model_json_schema()["$defs"]

    def reachable(name: str, seen: frozenset[str]) -> None:
        assert name not in seen, f"recursive schema through {name}"
        for ref in _refs(defs[name]):
            reachable(ref, seen | {name})

    for name in defs:
        reachable(name, frozenset())


def test_extraction_schema_shape() -> None:
    schema = ExtractedInvoice.model_json_schema()
    props = schema["properties"]
    assert "source_file" not in props and "source_sha256" not in props  # set by code
    assert set(props["doc_type"]["enum"]) == {"invoice", "pay_application", "credit_memo", "other"}
    assert props["total"]["anyOf"][0]["type"] == "string"  # money never a JSON number
    assert props["invoice_date"]["anyOf"][0] == {"type": "string", "format": "date"}
    assert "default" not in json.dumps(schema)
    # Decimals are strings: a JSON number would arrive as a float and be rejected.
    assert '"type": "number"' not in json.dumps(schema)


def test_llm_answer_validates_with_source_fields_added() -> None:
    """Simulates Task 5: the model's JSON answer plus the fields the code knows."""
    original = gulfline_pay_app()
    answer = json.loads(
        original.model_dump_json(exclude={"source_file", "source_sha256"})
    )
    assert set(answer) == set(ExtractedInvoice.model_json_schema()["required"])
    restored = ExtractedInvoice.model_validate(
        {**answer, "source_file": original.source_file, "source_sha256": original.source_sha256}
    )
    assert restored == original


def test_extraction_needs_source_fields() -> None:
    with pytest.raises(ValidationError, match="source_file"):
        ExtractedInvoice.model_validate({"doc_type": "invoice", "source_sha256": "a" * 64})


# ---------------------------------------------------------------------------
# Optional fields default to None; strictness
# ---------------------------------------------------------------------------


def _is_optional(annotation: Any) -> bool:
    return get_origin(annotation) in (Union, types.UnionType) and type(None) in get_args(annotation)


@pytest.mark.parametrize(
    ("model", "required"),
    [
        (ExtractedInvoice, {"source_file": "x.pdf", "source_sha256": "a" * 64, "doc_type": "other"}),
        (ExtractedVendor, {}),
        (ExtractedLine, {}),
        (ExtractedPayApp, {}),
        (ExtractedPayAppLine, {}),
        (Vendor, {"vendor_id": "V1", "name": "X", "status": "Active"}),
        (PurchaseDoc, {"doc_no": "PO1", "doc_type": "purchase_order", "source_file": "x.pdf",
                       "source_sha256": "a" * 64}),
        (ChangeOrder, {"co_id": "CO1", "status": "Executed"}),
        (MatchResult, {"vendor_match_method": "none"}),
    ],
)
def test_optional_fields_default_to_none(model: type[BaseModel], required: dict[str, Any]) -> None:
    instance = model.model_validate(required)
    for name, field in model.model_fields.items():
        if _is_optional(field.annotation):
            assert getattr(instance, name) is None, name
        elif name not in required:  # lists and nested blocks start empty
            value = getattr(instance, name)
            assert value == [] or value == type(value)(), name


def test_extraction_blank_strings_become_none() -> None:
    inv = ExtractedInvoice.model_validate(
        {"source_file": "x.pdf", "source_sha256": "a" * 64, "doc_type": "invoice",
         "reference_raw": "   ", "vendor": {"name": ""}, "total": ""}
    )
    assert inv.reference_raw is None and inv.vendor.name is None and inv.total is None


def test_data_models_reject_empty_strings() -> None:
    with pytest.raises(ValidationError):
        Vendor(vendor_id="V1001", name="", status="Active")


@pytest.mark.parametrize("name", ["ridgeway_invoice", "po_2410315_014", "vendor_gulfline",
                                  "bill_line", "decision_entered"])
def test_unknown_fields_are_rejected(name: str) -> None:
    model = EXAMPLES[name]()
    with pytest.raises(ValidationError, match="Extra inputs"):
        type(model).model_validate({**model.model_dump(), "unexpected": "x"})


def test_models_are_frozen() -> None:
    inv = ridgeway_invoice()
    with pytest.raises(ValidationError):
        inv.total = Decimal("1.00")  # type: ignore[misc]


def test_bank_last4_keeps_leading_zero() -> None:
    assert vendor_ridgeway_inactive().bank_last4 == "0918"
    with pytest.raises(ValidationError):
        Vendor(vendor_id="V1092", name="X", status="Inactive", bank_last4="918")


def test_sha256_is_checked() -> None:
    with pytest.raises(ValidationError):
        PurchaseDoc(doc_no="PO1", doc_type="purchase_order", source_file="x.pdf",
                    source_sha256="not-a-hash")


# ---------------------------------------------------------------------------
# Consistency invariants
# ---------------------------------------------------------------------------


def test_check_result_consistency() -> None:
    with pytest.raises(ValidationError, match="needs a severity"):
        CheckResult(check="coi", passed=False, reason="expired")
    with pytest.raises(ValidationError, match="HOLD needs an exception_key"):
        CheckResult(check="coi", passed=False, severity="HOLD", reason="expired")
    with pytest.raises(ValidationError, match="passed check"):
        CheckResult(check="coi", passed=True, severity="INFO", reason="ok")
    info = CheckResult(check="bill_to", passed=False, severity="INFO",
                       reason="Addressed to Hillpointe, LLC; posted to HPC per PO241088-031")
    assert info.exception_key is None


def test_held_decision_has_no_output_rows() -> None:
    data = summit_held().model_dump()
    data["bill_lines"] = [line.model_dump() for line in summit_bill_lines()]
    data["supdoc_id"] = "APINBOX_0841"
    with pytest.raises(ValidationError, match="HELD document has no bill lines"):
        Decision.model_validate(data)


def test_held_decision_needs_a_hold_and_a_route() -> None:
    data = summit_held().model_dump()
    with pytest.raises(ValidationError, match="at least one route"):
        Decision.model_validate({**data, "routes": []})
    with pytest.raises(ValidationError, match="failed HOLD check"):
        Decision.model_validate({**data, "checks": []})


def test_entered_decision_rules() -> None:
    data = summit_entered().model_dump()
    with pytest.raises(ValidationError, match="no failed HOLD checks"):
        Decision.model_validate({**data, "checks": [unappco_check().model_dump()]})
    with pytest.raises(ValidationError, match="needs its approvers"):
        Decision.model_validate({**data, "approvers": []})
    with pytest.raises(ValidationError, match="needs bill lines or Entrata rows"):
        Decision.model_validate({**data, "bill_lines": []})
    with pytest.raises(ValidationError, match="supdoc_id"):
        Decision.model_validate({**data, "supdoc_id": "APINBOX_0001"})


def test_entered_decision_may_carry_info_checks() -> None:
    """APINBOX_0014: Copperline 55388 is addressed to Hillpointe, LLC, but PO241088-031
    identifies the project, so it is entered to HPC with an INFO note (Policy §2)."""
    bill_to = CheckResult(
        check="bill_to",
        passed=False,
        severity="INFO",
        reason="Addressed to Hillpointe, LLC (HLLC); posted to HPC because PO241088-031 "
        "identifies project 241088 (Active Construction).",
        details={"addressed_to": "HLLC", "posted_to": "HPC"},
    )
    decision = Decision(
        supdoc_id="APINBOX_0014", source_file="APINBOX_0014.pdf", vendor_id="V1007",
        vendor_name="Copperline Plumbing Supply Inc", invoice_no="55388", amount="8081.71",
        category="construction", system="Sage Intacct", status="ENTERED",
        checks=[passed("duplicate", "55388 not entered before for V1007"), bill_to],
        confidence="high", confidence_reason="Bill-to entity is wrong but the PO is explicit.",
        approvers=["Project Manager, Pointe Grand Kingsland East"],
        bill_lines=[
            BillLine(
                bill_no="55388", doc_type="Bill", vendor_id="V1007",
                bill_date=date(2026, 10, 7), gl_posting_date=date(2026, 10, 7),
                due_date=date(2026, 11, 6), term_name="Net 30", reference_no="PO241088-031",
                description="Copperline plumbing rough materials PO241088-031", line_no=1,
                acct_no="50000", location_id="HPC", department_id="OPS", project_id="241088",
                task_id="22000", cost_type_id="M",
                line_memo="PEX, valves, supports, manifolds incl. GA sales tax", amount="8081.71",
                supdoc_id="APINBOX_0014",
            )
        ],
        info_notes=["Bill-to corrected from Hillpointe, LLC to HPC"],
        match=MatchResult(
            vendor_id="V1007", vendor_match_method="exact_name",
            purchase_doc_no="PO241088-031", purchase_doc_type="purchase_order",
            project_id="241088", category="construction", system="Sage Intacct",
            posting_entity="HPC", department="OPS", bill_to_entity_id="HLLC",
            bill_to_valid=True, bill_to_corrected_from="HLLC",
        ),
    )
    assert decision.status == "ENTERED"
    assert decision.exception_keys == []
    assert [c.severity for c in decision.checks if not c.passed] == ["INFO"]
    assert Decision.model_validate_json(decision.model_dump_json()) == decision


def test_ledger_record_consistency() -> None:
    held = ledger_dup_record().model_dump()
    with pytest.raises(ValidationError, match="needs its exception keys"):
        LedgerRecord.model_validate({**held, "exception_keys": []})
    entered = ledger_entered_record().model_dump()
    with pytest.raises(ValidationError, match="no exception keys"):
        LedgerRecord.model_validate({**entered, "exception_keys": ["duplicate"]})
    with pytest.raises(ValidationError, match="needs vendor_id"):
        LedgerRecord.model_validate({**entered, "vendor_id": None})
    with pytest.raises(ValidationError, match="timezone"):
        LedgerRecord.model_validate({**held, "recorded_at": datetime(2026, 11, 27, 12, 0)})


def test_match_result_vendor_method_consistency() -> None:
    with pytest.raises(ValidationError, match="vendor_match_method"):
        MatchResult(vendor_id="V1002", vendor_match_method="none")
    with pytest.raises(ValidationError, match="vendor_match_method"):
        MatchResult(vendor_match_method="exact_name")


def test_reference_data_keys_must_match_ids() -> None:
    data = reference_data().model_dump()
    data["vendors"]["V9999"] = data["vendors"].pop("V1001")
    with pytest.raises(ValidationError, match="does not match vendor_id"):
        ReferenceData.model_validate(data)


def test_period_and_post_month_shapes() -> None:
    with pytest.raises(ValidationError, match="before start_date"):
        Period(label="October 2026", start_date=date(2026, 10, 31), end_date=date(2026, 10, 1),
               status="Open")
    with pytest.raises(ValidationError, match="first day"):
        EntrataRow.model_validate({**magnolia_entrata_row().model_dump(),
                                   "post_month": date(2026, 10, 15)})


# ---------------------------------------------------------------------------
# Models agree with the real template and config
# ---------------------------------------------------------------------------


def _template_header(sheet_key: str) -> list[str]:
    s = _config().settings.inputs.import_template
    wb = openpyxl.load_workbook(s.path, read_only=True)
    try:
        ws = wb[getattr(s.sheets, sheet_key)]
        row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
    finally:
        wb.close()
    return [str(cell).strip() for cell in row if cell is not None]


def _snake(column: str) -> str:
    return column.lower().replace(" ", "_")


def test_bill_line_fields_match_intacct_template_header() -> None:
    header = _template_header("intacct_import")
    assert [_snake(c) for c in header] == list(BillLine.model_fields)


def test_entrata_row_fields_match_handoff_header() -> None:
    header = _template_header("entrata_handoff")
    assert [_snake(c) for c in header] == list(EntrataRow.model_fields)


def test_category_names_match_rules_yaml() -> None:
    assert set(get_args(Category)) == set(type(_config().rules.categories).model_fields)
