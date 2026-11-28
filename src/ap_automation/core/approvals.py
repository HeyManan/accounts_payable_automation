"""Required approvers for a document that is entered (Task 9, Policy §13). No LLM.

    approvers = required_approvers(invoice, match, ref, config, basis)   # -> list[str]
    why = approval_basis(invoice, match, config, basis)                  # -> list[str]

Which rule applies (rules.yaml `approvals`):

| Document                 | Primary approver                              | Additional approver            |
|--------------------------|-----------------------------------------------|--------------------------------|
| credit memo (Adjustment) | `vendor_credit.primary.title` (AP Manager review) | none                       |
| construction             | the project's Approver on the Projects tab    | VP Construction when gross work > threshold |
| stabilized               | the project's Approver (Community Manager)    | Regional Property Manager when the invoice > threshold |
| corporate                | Department head of the owner department       | CFO when the bill > threshold  |

"Exceeds" is strictly greater (ASSUMPTIONS #1). Gross work is the pay application's work
this period before retainage; for any other document it is the bill total including tax
(ASSUMPTIONS #2). An approver that cannot be determined raises ApprovalError: it is never
guessed (Policy §1).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ap_automation.config import AdditionalApprover, ApprovalRule, Config
from ap_automation.core import reference as refdata
from ap_automation.core.rules import usd
from ap_automation.models import ExtractedInvoice, MatchResult, ReferenceData

# Internal names (DocType value, rules.yaml approvals keys and basis / source values).
CREDIT_MEMO = "credit_memo"
PAY_APPLICATION = "pay_application"
VENDOR_CREDIT = "vendor_credit"
GROSS_WORK = "gross_work"
BILL_TOTAL = "bill_total"
SOURCE_PROJECTS_TAB = "projects_tab"
SOURCE_DEPARTMENT_HEAD = "department_head"
SOURCE_FIXED = "fixed"


class ApprovalError(ValueError):
    """The required approvers cannot be determined (the document must be held)."""


@dataclass(frozen=True)
class ApprovalBasis:
    """The amounts the additional approver thresholds compare with."""

    gross_work: Decimal   # pay application: work this period before retainage; else bill total
    bill_total: Decimal   # the amount owed (lines summed, tax included)

    def amount(self, basis: str) -> Decimal:
        return self.gross_work if basis == GROSS_WORK else self.bill_total


def basis_for(invoice: ExtractedInvoice) -> ApprovalBasis:
    """The approval amounts as printed on the document (coding passes its own)."""
    if invoice.total is None:
        raise ApprovalError("the bill total was not read")
    gross = invoice.total
    if invoice.doc_type == PAY_APPLICATION:
        if invoice.pay_app is None or invoice.pay_app.total_this_period is None:
            raise ApprovalError("the pay application's work this period was not read")
        gross = invoice.pay_app.total_this_period
    return ApprovalBasis(gross, invoice.total)


def rule_for(invoice: ExtractedInvoice, match: MatchResult, config: Config) -> tuple[str, ApprovalRule]:
    """(rules.yaml approvals key, rule) for the document."""
    approvals = config.rules.approvals
    if invoice.doc_type == CREDIT_MEMO:
        return VENDOR_CREDIT, approvals.vendor_credit
    if match.category is None:
        raise ApprovalError("the category is not known, so the approval rule cannot be chosen")
    return match.category, getattr(approvals, match.category)


def primary_approver(
    key: str, rule: ApprovalRule, match: MatchResult, ref: ReferenceData, config: Config
) -> str:
    primary = rule.primary
    inputs = config.settings.inputs.master_data
    if primary.source == SOURCE_FIXED:
        return primary.title  # type: ignore[return-value]  # required for fixed (config)
    if primary.source == SOURCE_PROJECTS_TAB:
        project = refdata.project(ref, match.project_id) if match.project_id else None
        if project is None:
            raise ApprovalError(f"{key}: no project on the {inputs.sheets.projects} tab, so its "
                                f"approver is not known")
        if project.approver is None:
            raise ApprovalError(f"{key}: project {project.project_id} has no "
                                f"{inputs.columns.projects.approver} on the "
                                f"{inputs.sheets.projects} tab")
        return project.approver
    # department head of the requesting / owner department
    dept = refdata.department(ref, match.department) if match.department else None
    if dept is None:
        shown = match.department or "(none)"
        raise ApprovalError(f"{key}: department {shown} is not on the "
                            f"{inputs.sheets.departments} tab, so its head is not known")
    return config.settings.coding.department_head_format.format(
        title=primary.title, department=dept.department_id)


def additional_approvers(rule: ApprovalRule, basis: ApprovalBasis) -> list[AdditionalApprover]:
    """The additional approvers whose threshold the document exceeds (strictly greater)."""
    return [a for a in rule.additional if basis.amount(a.basis) > a.threshold]


def required_approvers(
    invoice: ExtractedInvoice,
    match: MatchResult,
    ref: ReferenceData,
    config: Config,
    basis: ApprovalBasis | None = None,
) -> list[str]:
    """Every approver the document needs, primary first, without repeats."""
    basis = basis or basis_for(invoice)
    key, rule = rule_for(invoice, match, config)
    names = [primary_approver(key, rule, match, ref, config)]
    names += [a.title for a in additional_approvers(rule, basis)]
    return list(dict.fromkeys(names))


def basis_notes(rule: ApprovalRule, basis: ApprovalBasis, config: Config) -> list[str]:
    """Why each additional approver is needed, as settings.yaml coding.approval_basis_format
    writes it ("VP Construction: gross work $148,500.00 exceeds $100,000.00")."""
    coding = config.settings.coding
    return [coding.approval_basis_format.format(
                title=a.title, basis=coding.approval_basis_labels[a.basis],
                amount=usd(basis.amount(a.basis)), threshold=usd(a.threshold))
            for a in additional_approvers(rule, basis)]


def approval_basis(
    invoice: ExtractedInvoice,
    match: MatchResult,
    config: Config,
    basis: ApprovalBasis | None = None,
) -> list[str]:
    """The basis of every additional approver the document needs (empty when none)."""
    basis = basis or basis_for(invoice)
    _, rule = rule_for(invoice, match, config)
    return basis_notes(rule, basis, config)
