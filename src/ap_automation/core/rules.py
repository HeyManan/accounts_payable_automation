"""Rule checks (Task 7): apply the AP policy to one matched document. No LLM.

    checks = run_checks(extraction, match, reference, po_index, prior, config, logger)
    summary = summarize(checks, config.rules)

`run_checks` runs every check and returns every result, so the exception log can list all
the reasons a document is held, not only the first. Each failed check is a `CheckResult`
with severity HOLD (not entered) or INFO (entered and noted), the exception purpose key from
rules.yaml `exception_codes`, and a plain-English reason with the numbers. A check whose
inputs are missing holds; it never assumes.

| Check              | Policy | Exception                 | Settings                                   |
|--------------------|--------|---------------------------|--------------------------------------------|
| extraction         | §1     | other                     | (Task 5 issues)                            |
| document_type      | §11    | other                     |                                            |
| matching           | §2 §6 §8 | per issue kind          | rules match_issue_exceptions               |
| bill_to_correction | §2     | INFO (other if no PO)     |                                            |
| payment_details    | §8     | bank_change               | rules bank_change, settings payment_details|
| over_po            | §6     | over_po                   | rules po_matching.over_po_tolerance        |
| change_order_lines | §5     | unapproved_change_order   |                                            |
| contract_sum       | §5     | unapproved_change_order   |                                            |
| lien_waiver        | §5     | lien_waiver_missing       | rules lien_waiver                          |
| insurance          | §5     | coi_expired               | rules coi                                  |
| pay_app_history    | §5     | other                     |                                            |
| service_fee        | §6     | other                     | rules po_matching.service_agreement_fee_tolerance |
| bill_date_period   | §7     | other                     | rules periods                              |
| vendor_coding_data | §7     | other                     | rules vendors.coding_fields                |
| credit_original_number | §9 | other                     |                                            |
| credit_original    | §9     | INFO                      |                                            |
| vendor_type_limit  | (none) | per limit (e.g. other)    | rules vendor_type_limits (off when empty)  |

Duplicates (Task 8), coding and posting dates (Task 9) and the decision (Task 11) are not here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from ap_automation.config import Config, Rules
from ap_automation.core import reference as refdata
from ap_automation.core.extract import ExtractionResult
from ap_automation.core.match import name_key, requires_purchase_doc, vendor_category
from ap_automation.core.po_index import (
    InactivePurchaseDocError,
    active_purchase_docs,
    get_purchase_doc,
    normalize_name,
    usable_purchase_doc,
)
from ap_automation.core.prior_billings import PriorBill, PriorBillings, total
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    CheckResult,
    Confidence,
    ExtractedInvoice,
    MatchIssue,
    MatchResult,
    PurchaseDoc,
    PurchaseDocIndex,
    ReferenceData,
    Vendor,
)
from ap_automation.models.types import DataModel

LOG_STEP = "rules"

# Check names (CheckResult.check).
EXTRACTION = "extraction"
DOCUMENT_TYPE = "document_type"
MATCHING = "matching"
BILL_TO_CORRECTION = "bill_to_correction"
PAYMENT_DETAILS = "payment_details"
OVER_PO = "over_po"
CHANGE_ORDER_LINES = "change_order_lines"
CONTRACT_SUM = "contract_sum"
LIEN_WAIVER = "lien_waiver"
INSURANCE = "insurance"
PAY_APP_HISTORY = "pay_app_history"
SERVICE_FEE = "service_fee"
BILL_DATE_PERIOD = "bill_date_period"
VENDOR_CODING_DATA = "vendor_coding_data"
CREDIT_ORIGINAL_NUMBER = "credit_original_number"
CREDIT_ORIGINAL = "credit_original"
VENDOR_TYPE_LIMIT = "vendor_type_limit"

# Exception purpose keys (rules.yaml exception_codes keys; the codes and routes are config).
K_OTHER = "other"
K_OVER_PO = "over_po"
K_UNAPPROVED_CO = "unapproved_change_order"
K_LIEN = "lien_waiver_missing"
K_COI = "coi_expired"
K_BANK = "bank_change"
EXCEPTION_KEYS_USED = (K_OTHER, K_OVER_PO, K_UNAPPROVED_CO, K_LIEN, K_COI, K_BANK)

# Document kinds that are bills or credits (Policy §11). Internal DocType values.
BILL_TYPES = ("invoice", "pay_application", "credit_memo")
PAY_APPLICATION = "pay_application"
CREDIT_MEMO = "credit_memo"
# Purchase document kinds (internal PurchaseDocType values).
PURCHASE_ORDER = "purchase_order"
SUBCONTRACT = "subcontract"
SERVICE_AGREEMENT = "service_agreement"
CORPORATE = "corporate"                  # Category value (rules.yaml categories key)
NO_REFERENCE = "no_reference"            # MatchIssueKind values with special handling
PROJECT_UNCONFIRMED = "project_unconfirmed"

# details key a check sets when its outcome rests on a judgment call (summary: medium).
JUDGMENT = "judgment"

# Where a prior bill was found, as shown in a reason.
_SOURCE_LABEL = {"history": "in the bill history", "ledger": "in earlier runs",
                 "run": "earlier in this run"}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def usd(value: Decimal) -> str:
    """$1,234.56, or -$2,160.00 for a credit."""
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"


def mdy(day: date) -> str:
    """MM/DD/YYYY, as the documents print dates."""
    return f"{day.month:02d}/{day.day:02d}/{day.year:04d}"


def _cents(value: Decimal, rules: Rules) -> Decimal:
    return value.quantize(rules.rounding.quantum, rounding=rules.rounding.mode)


def _json(value: Any) -> Any:
    """A details value as JSON (money and other decimals as strings, dates as ISO)."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    return value


def _details(details: dict[str, Any]) -> dict[str, Any]:
    return {k: _json(v) for k, v in details.items() if v is not None}


def passed(check: str, reason: str, **details: Any) -> CheckResult:
    return CheckResult(check=check, passed=True, reason=reason, details=_details(details))


def hold(check: str, key: str, reason: str, **details: Any) -> CheckResult:
    return CheckResult(check=check, passed=False, severity="HOLD", exception_key=key,
                       reason=reason, details=_details(details))


def info(check: str, reason: str, key: str | None = None, **details: Any) -> CheckResult:
    return CheckResult(check=check, passed=False, severity="INFO", exception_key=key,
                       reason=reason, details=_details(details))


def not_applicable(check: str, why: str) -> CheckResult:
    return passed(check, f"not applicable: {why}")


def not_checked(check: str, why: str) -> CheckResult:
    """A check that cannot run because matching already holds the document for the reason."""
    return passed(check, f"not checked: {why}")


def _vendor_header(config: Config, field: str) -> str:
    """The Vendors tab header of a Vendor field, for reasons ("Lien Waiver Required")."""
    return config.settings.inputs.master_data.columns.vendors.headers().get(field, field)


def _same(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and a.strip().casefold() == b.strip().casefold()


def _quote(text: str | None) -> str:
    return "(none)" if text is None else repr(text)


# ---------------------------------------------------------------------------
# Context: everything one document's checks read
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LikelyCategory:
    """The category used to choose exceptions. `basis` is set when it was inferred (no
    purchase document): used for routing only, never for coding (ASSUMPTIONS #80)."""

    category: str | None
    basis: str | None = None


@dataclass(frozen=True)
class CheckContext:
    extraction: ExtractionResult
    invoice: ExtractedInvoice
    match: MatchResult
    ref: ReferenceData
    index: PurchaseDocIndex
    prior: PriorBillings
    config: Config
    vendor: Vendor | None          # the matched vendor master record
    purchase_doc: PurchaseDoc | None   # the usable purchase document
    doc_problem: str | None        # why the matched purchase document cannot be used now
    likely: LikelyCategory

    @property
    def rules(self) -> Rules:
        return self.config.rules

    @property
    def matching_holds(self) -> bool:
        """Matching found an issue (each one holds the document)."""
        return bool(self.match.issues) or self.doc_problem is not None


def _usable_doc(match: MatchResult, index: PurchaseDocIndex) -> tuple[PurchaseDoc | None, str | None]:
    if match.purchase_doc_no is None:
        return None, None
    entry = get_purchase_doc(index, match.purchase_doc_no)
    if entry is None:
        return None, f"{match.purchase_doc_no} is no longer in the PO index"
    try:
        return usable_purchase_doc(entry), None
    except InactivePurchaseDocError as exc:
        return None, str(exc)


def _project_category(ref: ReferenceData, config: Config, project_id: str | None) -> str | None:
    p = refdata.project(ref, project_id) if project_id else None
    return refdata.category_for_status(config.rules.categories, p.status) if p else None


def likely_category(
    match: MatchResult, ref: ReferenceData, index: PurchaseDocIndex, config: Config
) -> LikelyCategory:
    """The matched category, or the likely one when matching could not set it.

    1. The vendor's active purchase documents and history bills (a history bill with no
       project in the corporate system counts as corporate), when they agree on one category.
    2. The bill-to entity: a category's fixed entity (HPC, HCM), or the owner / posting
       entity of projects of one category (PGSIM is a stabilized community).
    Used only to pick between exceptions such as NOPO and OTHER (who the hold goes to).
    """
    if match.category is not None:
        return LikelyCategory(match.category)
    cats = config.rules.categories
    if match.vendor_id is not None:
        seen: dict[str, list[str]] = {}
        for doc in active_purchase_docs(index):
            if doc.vendor_id == match.vendor_id:
                name = _project_category(ref, config, doc.project_id)
                if name:
                    seen.setdefault(name, []).append(doc.doc_no)
        for bill in refdata.history_for_vendor(ref, match.vendor_id):
            if bill.project_id:
                name = _project_category(ref, config, bill.project_id)
            else:
                name = CORPORATE if _same(bill.system, cats.corporate.system) else None
            if name:
                seen.setdefault(name, []).append(bill.bill_no)
        if len(seen) == 1:
            (name, items), = seen.items()
            return LikelyCategory(name, f"vendor {match.vendor_id}'s purchase documents and "
                                        f"earlier bills ({', '.join(items)}) are all {name}")
    entity_id = match.bill_to_entity_id
    if entity_id is not None:
        found = {n for n in type(cats).model_fields if getattr(cats, n).entity == entity_id}
        found |= {_project_category(ref, config, p.project_id) for p in ref.projects.values()
                  if entity_id in (p.owner_entity, p.ap_posting_entity)} - {None}
        if len(found) == 1:
            (name,) = found
            return LikelyCategory(name, f"the document is addressed to {entity_id}, a "
                                        f"{name} entity")
    return LikelyCategory(None)


def build_context(
    extraction: ExtractionResult, match: MatchResult, ref: ReferenceData,
    index: PurchaseDocIndex, prior: PriorBillings, config: Config,
) -> CheckContext:
    assert extraction.invoice is not None
    doc, problem = _usable_doc(match, index)
    vendor = refdata.vendor(ref, match.vendor_id) if match.vendor_id else None
    return CheckContext(extraction, extraction.invoice, match, ref, index, prior, config,
                        vendor, doc, problem, likely_category(match, ref, index, config))


# ---------------------------------------------------------------------------
# 1-2. Extraction and document type
# ---------------------------------------------------------------------------


def check_extraction(extraction: ExtractionResult) -> list[CheckResult]:
    """Every extraction issue (Task 5) holds the document with OTHER."""
    if not extraction.issues and extraction.invoice is None:
        return [hold(EXTRACTION, K_OTHER, "the document could not be read (no extraction result)")]
    if not extraction.issues:
        return [passed(EXTRACTION, "extraction found no issues")]
    return [hold(EXTRACTION, K_OTHER, f"extraction ({i.kind}): {i.message}", kind=i.kind)
            for i in extraction.issues]


def check_document_type(invoice: ExtractedInvoice) -> CheckResult:
    """Only bills, pay applications and credit memos are entered (Policy §11)."""
    if invoice.doc_type in BILL_TYPES:
        kind = invoice.doc_type.replace("_", " ")
        return passed(DOCUMENT_TYPE, f"document is {'an' if kind[0] in 'aeiou' else 'a'} {kind}")
    title = f" titled {invoice.document_title!r}" if invoice.document_title else ""
    return hold(DOCUMENT_TYPE, K_OTHER,
                f"not a bill or credit: the document{title} is not an invoice, pay application "
                f"or credit memo (e.g. a standalone lien waiver or statement), so it is not "
                f"entered (Policy §11)", doc_type=invoice.doc_type)


# ---------------------------------------------------------------------------
# 3. Matching issues
# ---------------------------------------------------------------------------


def _corporate_vendor_reason(ctx: CheckContext) -> str | None:
    """The Bluewater case: likely corporate, but the vendor lacks the corporate fields."""
    v = ctx.vendor
    if ctx.likely.category != CORPORATE or v is None or vendor_category(v, ctx.config):
        return None
    fields = ctx.rules.categories.corporate.vendor_fields or []
    blank = [_vendor_header(ctx.config, f) for f in fields if getattr(v, f) is None]
    return (f"Corporate vendor with no owner department or default GL on file; AP to assign "
            f"department and GL ({v.vendor_id} {v.name!r}: {', '.join(blank)} blank in the "
            f"vendor master)")


def _issue_text(issue: MatchIssue, ctx: CheckContext) -> str:
    if issue.kind == PROJECT_UNCONFIRMED:
        special = _corporate_vendor_reason(ctx)
        if special:
            return special
    return issue.message


def check_match_issues(ctx: CheckContext) -> list[CheckResult]:
    """Each matching issue raises the exception rules.yaml match_issue_exceptions gives it,
    for the known or likely category. Issues raising the same exception share one result."""
    m, likely = ctx.match, ctx.likely
    mapping = ctx.rules.match_issue_exceptions
    groups: dict[str, list[MatchIssue]] = {}
    for issue in m.issues:
        if (issue.kind == NO_REFERENCE and likely.category is not None
                and not requires_purchase_doc(likely.category, ctx.config)):
            continue  # e.g. a corporate invoice needs no PO
        groups.setdefault(mapping.exception_for(issue.kind, likely.category), []).append(issue)

    common: dict[str, Any] = {"category": likely.category, "category_basis": likely.basis}
    judgments: list[str] = []
    if m.vendor_match_method == "fuzzy":
        judgments.append(f"vendor matched by fuzzy name ({m.vendor_match_note}, "
                         f"score {m.vendor_match_score})")

    results = []
    if ctx.doc_problem is not None:
        results.append(hold(MATCHING, K_OTHER, ctx.doc_problem, issues=["purchase_doc_unusable"]))
    for key, issues in groups.items():
        reason = "; ".join(dict.fromkeys(_issue_text(i, ctx) for i in issues))
        own = list(judgments)
        no_doc = any(i.kind in (NO_REFERENCE, PROJECT_UNCONFIRMED) for i in issues)
        if no_doc and m.likely_purchase_doc_no and m.likely_purchase_doc_reason:
            reason += (f". Suggested match for the Project Manager to confirm: "
                       f"{m.likely_purchase_doc_reason}; not coded to it until confirmed "
                       f"(Policy §6)")
            own.append(f"likely purchase document {m.likely_purchase_doc_no} suggested")
        if likely.basis:
            reason += f" (treated as {likely.category} for routing: {likely.basis})"
            own.append(f"category {likely.category} inferred for routing: {likely.basis}")
        results.append(hold(MATCHING, key, reason, issues=[i.kind for i in issues],
                            likely_purchase_doc=m.likely_purchase_doc_no,
                            judgment="; ".join(own) or None, **common))
    if results:
        return results
    what = ", ".join(x for x in (
        f"vendor {m.vendor_id} ({m.vendor_match_method})", m.purchase_doc_no,
        f"project {m.project_id}" if m.project_id else None, m.category) if x)
    return [passed(MATCHING, f"matching found no issues: {what}",
                   judgment="; ".join(judgments) or None, **common)]


def check_bill_to_correction(ctx: CheckContext) -> CheckResult:
    """Addressed to another Hillpointe entity: posted to the right one and noted, when the
    matched purchase document identifies the project (Policy §2). A PO, a subcontract and a
    service agreement (which names the property) all do (ASSUMPTIONS #83)."""
    m, doc = ctx.match, ctx.purchase_doc
    if m.bill_to_corrected_from is None:
        return passed(BILL_TO_CORRECTION, "bill-to agrees with the posting entity"
                      if m.bill_to_valid else "no bill-to correction")
    addressed = refdata.entity(ctx.ref, m.bill_to_corrected_from)
    name = f"{addressed.legal_name} ({addressed.entity_id})" if addressed else m.bill_to_corrected_from
    if doc is None or doc.project_id is None:
        return hold(BILL_TO_CORRECTION, K_OTHER,
                    f"addressed to {name} but posting to {m.posting_entity}, and no PO, "
                    f"subcontract or service agreement identifies the project (Policy §2 "
                    f"allows the correction only then)",
                    addressed_to=m.bill_to_corrected_from, posted_to=m.posting_entity)
    kind = doc.doc_type.replace("_", " ")
    return info(BILL_TO_CORRECTION,
                f"addressed to {name}, posted to {m.posting_entity} per {kind} {doc.doc_no} "
                f"(project {doc.project_id}; Policy §2 bill-to correction)",
                addressed_to=m.bill_to_corrected_from, posted_to=m.posting_entity,
                purchase_doc=doc.doc_no)


# ---------------------------------------------------------------------------
# 4. Payment details (BANKCHG)
# ---------------------------------------------------------------------------


def address_key(text: str, config: Config) -> str:
    """An address for comparison: case and punctuation ignored, `inputs.name_equivalents`
    applied, `payment_details.address_abbreviations` shortened (Street = St)."""
    eq = config.settings.inputs.name_equivalents
    value = f" {normalize_name(text, eq)} "
    abbreviations = config.settings.payment_details.address_abbreviations
    for long, short in sorted(abbreviations.items(), key=lambda kv: -len(kv[0])):
        value = value.replace(f" {normalize_name(long, eq)} ", f" {normalize_name(short, eq)} ")
    return " ".join(value.split())


def _is_on_file_remark(text: str, config: Config) -> bool:
    """"Remit to address on file": a remark, not an address (no digits)."""
    if any(c.isdigit() for c in text):
        return False
    key = address_key(text, config)
    return any(f" {address_key(p, config)} " in f" {key} "
               for p in config.settings.payment_details.remit_on_file_phrases)


def _strip_vendor_name(key: str, names: Iterable[str | None], config: Config) -> str:
    """A remit-to usually starts with the vendor name: compare only the address after it."""
    candidates: set[str] = set()
    for name in names:
        if name:
            candidates.add(address_key(name, config))
            candidates.add(address_key(name_key(name, config.settings.matching,
                                                config.settings.inputs.name_equivalents), config))
    for cand in sorted(candidates, key=len, reverse=True):
        if cand and key.startswith(cand + " "):
            return key[len(cand) + 1:]
    return key


def same_address(printed: str, on_file: str, names: Iterable[str | None], config: Config) -> bool:
    key = _strip_vendor_name(address_key(printed, config), names, config)
    return key == address_key(on_file, config)


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


def same_phone(a: str, b: str, country_code: str | None) -> bool:
    """Digits only; a leading country code on the longer number is ignored."""
    da, db = _digits(a), _digits(b)
    if da == db:
        return True
    if country_code and len(da) != len(db):
        longer, shorter = (da, db) if len(da) > len(db) else (db, da)
        return longer.startswith(country_code) and longer[len(country_code):] == shorter
    return False


def check_payment_details(ctx: CheckContext) -> CheckResult:
    """Policy §8: a request to change payment instructions, or a remit address, phone or bank
    account that differs from the vendor master, holds the document for Treasury. Only
    fields the vendor master has are compared, never email (ASSUMPTIONS #27)."""
    inv, v, config = ctx.invoice, ctx.vendor, ctx.config
    if v is None:
        return not_checked(PAYMENT_DETAILS, "vendor not identified, nothing on file to compare")
    pv = inv.vendor
    compare = ctx.rules.bank_change.compare
    problems: list[str] = []
    shown: dict[str, Any] = {}
    if inv.payment_instruction_change:
        text = f": {inv.payment_instruction_text!r}" if inv.payment_instruction_text else ""
        problems.append(f"the document asks to change payment instructions{text}")

    if "remit_address" in compare and v.remit_address:
        printed, label = pv.remit_to, "remit-to"
        if printed is None or _is_on_file_remark(printed, config):
            printed, label = pv.address, "vendor address (no remit-to address printed)"
        if printed and not same_address(printed, v.remit_address, (pv.name, v.name), config):
            problems.append(f"{label} {printed!r} differs from the vendor master "
                            f"{v.remit_address!r}")
            shown["printed_address"] = printed

    if "phone" in compare and v.phone and pv.phone:
        if not same_phone(pv.phone, v.phone, config.settings.payment_details.phone_country_code):
            problems.append(f"phone {pv.phone} differs from the vendor master {v.phone}")
            shown["printed_phone"] = pv.phone

    if "bank_last4" in compare:
        printed_bank = _digits(pv.bank_account_last4 or "")[-4:] or None
        if v.bank_last4 is None:
            problems.append(f"bank details on file unreadable ({_vendor_header(config, 'bank_last4')} "
                            f"blank or unreadable for {v.vendor_id}); Treasury to verify")
        elif printed_bank and printed_bank != v.bank_last4:
            problems.append(f"bank account ending {printed_bank} differs from the vendor master "
                            f"ending {v.bank_last4}")
            shown["printed_bank_last4"] = printed_bank

    if not problems:
        checked = ", ".join(compare) or "no fields"
        return passed(PAYMENT_DETAILS, f"payment details agree with the vendor master "
                                       f"({checked} compared; email is not compared)")
    call = (f"by calling the phone number on file {v.phone}" if v.phone
            else "through the vendor master (no phone number on file)")
    return hold(PAYMENT_DETAILS, K_BANK,
                f"{'; '.join(problems)}. Treasury to verify {call}; never use contact details "
                f"from the invoice (Policy §8)", vendor_id=v.vendor_id, **shown)


# ---------------------------------------------------------------------------
# 5. Over PO
# ---------------------------------------------------------------------------


def _billed_text(bills: Sequence[PriorBill]) -> str:
    by_source: dict[str, Decimal] = {}
    for b in bills:
        by_source[b.source] = by_source.get(b.source, Decimal(0)) + b.amount
    for source in ("history", "run"):
        by_source.setdefault(source, Decimal(0))
    return " + ".join(f"{usd(amount)} {_SOURCE_LABEL[source]}"
                      for source, amount in sorted(by_source.items(),
                                                   key=lambda kv: list(_SOURCE_LABEL).index(kv[0])))


def check_over_po(ctx: CheckContext) -> CheckResult:
    """Policy §6: PO total less net billed (history and this tool, credits included) less
    this invoice. Over by more than the tolerance holds. POs only; credits never."""
    inv, doc, rules = ctx.invoice, ctx.purchase_doc, ctx.rules
    if ctx.match.purchase_doc_type != PURCHASE_ORDER:
        return not_applicable(OVER_PO, "the document does not bill a purchase order")
    if doc is None:
        return not_checked(OVER_PO, "the purchase order cannot be used")
    if inv.doc_type == CREDIT_MEMO:
        return passed(OVER_PO, f"credit memos never exceed the PO ({usd(inv.total)} against "
                               f"{doc.doc_no})" if inv.total is not None
                      else "credit memos never exceed the PO")
    if doc.total is None:
        return hold(OVER_PO, K_OTHER, f"{doc.doc_no} has no PO total, so the PO balance cannot "
                                      f"be checked")
    if inv.total is None:
        return hold(OVER_PO, K_OTHER, "invoice total not read, so the PO balance cannot be checked")
    bills = ctx.prior.bills_against(doc.doc_no)
    billed = _cents(ctx.prior.billed_against(doc.doc_no), rules)
    after = _cents(billed + inv.total, rules)
    over = _cents(after - doc.total, rules)
    tolerance = rules.po_matching.over_po_tolerance
    numbers = dict(po_total=doc.total, billed=billed, this_invoice=inv.total,
                   billed_after=after, over=over, tolerance=tolerance,
                   prior_bills=[f"{b.bill_no} {b.source}" for b in bills])
    text = (f"{doc.doc_no} total {usd(doc.total)}; billed {_billed_text(bills)} + this "
            f"invoice {usd(inv.total)} = {usd(after)}")
    if over > tolerance:
        return hold(OVER_PO, K_OVER_PO,
                    f"{text}, over the PO by {usd(over)}, more than the {usd(tolerance)} "
                    f"tolerance; needs a PO change order (Policy §6)", **numbers)
    left = f"over by {usd(over)}, within the {usd(tolerance)} tolerance" if over > 0 else \
        f"remaining balance {usd(-over)}"
    return passed(OVER_PO, f"{text}; {left}", **numbers)


# ---------------------------------------------------------------------------
# 6. Change orders (UNAPPCO)
# ---------------------------------------------------------------------------


def _subcontract_pay_app(ctx: CheckContext, check: str) -> CheckResult | None:
    """None when the check can run (a pay application against a usable subcontract)."""
    if ctx.invoice.doc_type != PAY_APPLICATION:
        return not_applicable(check, "not a pay application")
    if ctx.purchase_doc is None:
        if ctx.matching_holds:
            return not_checked(check, "no usable subcontract matched")
        return hold(check, K_OTHER, "pay application does not bill a subcontract, so it "
                                    "cannot be checked against one (Policy §5)")
    if ctx.purchase_doc.doc_type != SUBCONTRACT:
        return hold(check, K_OTHER, f"pay application bills {ctx.purchase_doc.doc_no}, a "
                                    f"{ctx.purchase_doc.doc_type.replace('_', ' ')}, not a subcontract "
                                    f"(Policy §5)")
    if ctx.invoice.pay_app is None:
        return hold(check, K_OTHER, "the application for payment block was not read")
    return None


def check_change_order_lines(ctx: CheckContext) -> CheckResult:
    """Policy §5: a pay application line billing a change order that is not executed holds
    the whole application."""
    early = _subcontract_pay_app(ctx, CHANGE_ORDER_LINES)
    if early:
        return early
    doc, app = ctx.purchase_doc, ctx.invoice.pay_app
    assert doc is not None and app is not None
    log = {co.co_id: co for co in doc.change_orders}
    problems, billed = [], []
    for lm in ctx.match.line_matches:
        if lm.change_order_id is None:
            continue
        co = log.get(lm.change_order_id)
        line = app.lines[lm.doc_line_no - 1] if lm.doc_line_no <= len(app.lines) else None
        desc = _quote(line.description if line else None)
        amount = f" {usd(line.this_period)}" if line and line.this_period is not None else ""
        if co is None:
            continue  # reported by matching (change_order_not_in_log)
        billed.append(co.co_id)
        if co.executed is not True:
            state = "the log says it is not yet executed" if co.executed is False \
                else "execution unclear"
            note = f"; {co.note}" if co.note else ""
            problems.append(f"line {lm.doc_line_no} {desc}{amount} bills {co.co_id} "
                            f"{_quote(co.description)}, status {co.status!r} ({state}{note})")
    if problems:
        return hold(CHANGE_ORDER_LINES, K_UNAPPROVED_CO,
                    f"{'; '.join(problems)}. Only executed change orders may be billed: hold the "
                    f"entire application and return it to the subcontractor for a revised "
                    f"application (Policy §5)", change_orders=billed)
    return passed(CHANGE_ORDER_LINES, f"change orders billed are executed: {', '.join(billed)}"
                  if billed else "no line bills a change order")


def check_contract_sum(ctx: CheckContext) -> CheckResult:
    """Policy §5: the application's net change by change orders and contract sum to date must
    equal the executed change orders in the subcontract's log."""
    early = _subcontract_pay_app(ctx, CONTRACT_SUM)
    if early:
        return early
    doc, app = ctx.purchase_doc, ctx.invoice.pay_app
    assert doc is not None and app is not None
    executed = [co for co in doc.change_orders if co.executed is True]
    if any(co.amount is None for co in executed):
        return hold(CONTRACT_SUM, K_OTHER, f"{doc.doc_no}: an executed change order has no "
                                           f"amount, so the contract sum cannot be checked")
    executed_total = sum((co.amount for co in executed), Decimal(0))  # type: ignore[misc]
    revised = doc.revised_contract
    if app.net_change_orders is None or app.contract_sum_to_date is None or revised is None:
        return hold(CONTRACT_SUM, K_OTHER, "net change by change orders, contract sum to date "
                                           "or the revised contract was not read")
    ids = ", ".join(co.co_id for co in executed) or "none"
    numbers = dict(app_net_change_orders=app.net_change_orders,
                   app_contract_sum=app.contract_sum_to_date,
                   executed_change_orders=executed_total, revised_contract=revised)
    if app.net_change_orders != executed_total or app.contract_sum_to_date != revised:
        return hold(CONTRACT_SUM, K_UNAPPROVED_CO,
                    f"application net change by change orders {usd(app.net_change_orders)} and "
                    f"contract sum to date {usd(app.contract_sum_to_date)}, but {doc.doc_no}'s "
                    f"executed change orders ({ids}) total {usd(executed_total)} and the revised "
                    f"contract is {usd(revised)}: the application includes change orders that "
                    f"are not executed (Policy §5)", **numbers)
    return passed(CONTRACT_SUM, f"contract sum to date {usd(revised)} = {doc.doc_no} revised "
                                f"contract (executed change orders {ids}: "
                                f"{usd(executed_total)})", **numbers)


# ---------------------------------------------------------------------------
# 7. Lien waiver (LIEN)
# ---------------------------------------------------------------------------


def _not_applied(doc_type: str, applies_to: str, setting: str) -> str | None:
    """Why a check set to `applies_to` (pay_applications | all) skips this document, or None.
    Credit memos are never checked: they pay the vendor nothing."""
    if doc_type == CREDIT_MEMO:
        return "credit memo (nothing is paid to the vendor)"
    if applies_to == "pay_applications" and doc_type != PAY_APPLICATION:
        return f"checked on pay applications only (rules.yaml {setting}: {applies_to})"
    return None


def _has_word(text: str, words: Iterable[str]) -> bool:
    return any(re.search(rf"\b{re.escape(w)}\b", text, re.IGNORECASE) for w in words)


def check_lien_waiver(ctx: CheckContext) -> CheckResult:
    """Policy §5: vendors marked Lien Waiver Required (unknown counts as required) must send
    a conditional waiver for the current payment due, through the end of the period."""
    inv, v, lw = ctx.invoice, ctx.vendor, ctx.rules.lien_waiver
    skip = _not_applied(inv.doc_type, lw.applies_to, "lien_waiver.applies_to")
    if skip:
        return not_applicable(LIEN_WAIVER, skip)
    if v is None:
        return not_checked(LIEN_WAIVER, "vendor not identified")
    header = _vendor_header(ctx.config, "lien_waiver_required")
    why: list[str] = []
    if v.lien_waiver_required is True:
        why.append(f"{v.vendor_id} is marked {header} in the vendor master")
    elif v.lien_waiver_required is None:
        why.append(f"{v.vendor_id}'s {header} is blank or unreadable in the vendor master, so "
                   f"a waiver is treated as required")
    if ctx.purchase_doc is not None and ctx.purchase_doc.lien_waiver_required:
        why.append(f"{ctx.purchase_doc.doc_no} requires one with each application")
    if not why:
        return passed(LIEN_WAIVER, f"no lien waiver required ({v.vendor_id} {header}: N)")

    app = inv.pay_app
    due = app.current_payment_due if app is not None else inv.total
    problems: list[str] = []
    if inv.lien_waiver_attached is not True:
        said = [n for n in inv.notes if _has_word(n, lw.note_keywords)]
        problems.append("no lien waiver is attached" +
                        (f" (the document says: {'; '.join(repr(n) for n in said)})" if said else ""))
    else:
        title = inv.lien_waiver_type
        if title is None:
            problems.append("the attached waiver's type was not read")
        elif not _has_word(title, lw.required_type_words) or _has_word(title, lw.rejected_type_words):
            problems.append(f"the attached waiver {title!r} is not a "
                            f"{' / '.join(lw.required_type_words)} waiver")
        if due is None:
            problems.append("the current payment due was not read")
        elif inv.lien_waiver_amount != due:
            amount = usd(inv.lien_waiver_amount) if inv.lien_waiver_amount is not None else "not read"
            problems.append(f"the waiver amount {amount} is not the current payment due {usd(due)}")
        if app is not None:
            through, end = inv.lien_waiver_through_date, app.period_to
            if through is None or end is None:
                problems.append("the waiver through date or the application period end was not read")
            elif through < end:
                problems.append(f"the waiver runs through {mdy(through)}, before the end of "
                                f"the application period {mdy(end)}")
    required = "; ".join(why)
    if problems:
        return hold(LIEN_WAIVER, K_LIEN,
                    f"{'; '.join(problems)}. A conditional lien waiver for the current payment is "
                    f"required ({required}) (Policy §5)",
                    required_by=why, waiver_amount=inv.lien_waiver_amount, payment_due=due)
    return passed(LIEN_WAIVER, f"{inv.lien_waiver_type!r} attached for {usd(due)}"  # type: ignore[arg-type]
                               f" ({required})", payment_due=due)


# ---------------------------------------------------------------------------
# 8. Insurance (COI)
# ---------------------------------------------------------------------------


def check_insurance(ctx: CheckContext) -> CheckResult:
    """Policy §5: the vendor's COI expiration must be on or after the bill date. Expired,
    blank or unreadable holds; N/A (not applicable) passes."""
    inv, v, config = ctx.invoice, ctx.vendor, ctx.config
    applies_to = ctx.rules.coi.applies_to
    skip = _not_applied(inv.doc_type, applies_to, "coi.applies_to")
    if skip:
        return not_applicable(INSURANCE, skip)
    if v is None:
        return not_checked(INSURANCE, "vendor not identified")
    header = _vendor_header(config, "coi_expiration")
    status = refdata.coi_status(v, config.settings.inputs.workbook_format)
    if status == "not_applicable":
        return passed(INSURANCE, f"COI not applicable for {v.vendor_id} ({header}: {v.coi_note})")
    if status == "missing":
        return hold(INSURANCE, K_COI, f"{v.vendor_id}'s {header} is blank in the vendor master; "
                                      f"a current COI is required (Policy §5)")
    if status == "unreadable":
        return hold(INSURANCE, K_COI, f"COI date unreadable: {v.vendor_id}'s {header} is "
                                      f"{v.coi_note!r} (Policy §5)")
    expires = v.coi_expiration
    assert expires is not None
    if inv.invoice_date is None:
        return hold(INSURANCE, K_OTHER, "bill date not read, so the COI cannot be checked")
    if expires < inv.invoice_date:
        return hold(INSURANCE, K_COI,
                    f"{v.vendor_id}'s COI expired {mdy(expires)}, before the bill date "
                    f"{mdy(inv.invoice_date)} (Policy §5)",
                    coi_expiration=expires, bill_date=inv.invoice_date)
    return passed(INSURANCE, f"COI valid through {mdy(expires)}, on or after the bill date "
                             f"{mdy(inv.invoice_date)}",
                  coi_expiration=expires, bill_date=inv.invoice_date)


# ---------------------------------------------------------------------------
# 9. Pay application history
# ---------------------------------------------------------------------------


def check_pay_app_history(ctx: CheckContext) -> CheckResult:
    """Policy §5: previous certificates must agree to the vendor's earlier bills for the
    subcontract; retainage % and the original contract sum must agree to the subcontract."""
    early = _subcontract_pay_app(ctx, PAY_APP_HISTORY)
    if early:
        return early
    doc, app, vendor_id = ctx.purchase_doc, ctx.invoice.pay_app, ctx.match.vendor_id
    assert doc is not None and app is not None and vendor_id is not None
    bills = ctx.prior.bills_for(vendor_id, doc.doc_no)
    earlier = _cents(total(bills), ctx.rules)
    listed = " + ".join(f"{b.bill_no} {usd(b.amount)}" for b in bills) or "none"
    problems = []
    if app.previous_certificates is None:
        problems.append("previous certificates not read")
    elif app.previous_certificates != earlier:
        problems.append(f"previous certificates {usd(app.previous_certificates)} do not agree to "
                        f"{vendor_id}'s earlier bills for {doc.doc_no}: {usd(earlier)} ({listed})")
    if doc.retainage_pct is None:
        problems.append(f"{doc.doc_no} retainage % is not known")
    elif app.retainage_pct is None:
        problems.append("application retainage % not read")
    elif app.retainage_pct != doc.retainage_pct:
        problems.append(f"application retainage {app.retainage_pct}% differs from {doc.doc_no} "
                        f"{doc.retainage_pct}%")
    if (app.original_contract_sum is not None and doc.original_contract is not None
            and app.original_contract_sum != doc.original_contract):
        problems.append(f"original contract sum {usd(app.original_contract_sum)} differs from "
                        f"{doc.doc_no} {usd(doc.original_contract)}")
    numbers = dict(previous_certificates=app.previous_certificates, earlier_bills=earlier,
                   bills=[b.bill_no for b in bills], retainage_pct=app.retainage_pct,
                   contract_retainage_pct=doc.retainage_pct)
    if problems:
        return hold(PAY_APP_HISTORY, K_OTHER, f"{'; '.join(problems)} (Policy §5)", **numbers)
    return passed(PAY_APP_HISTORY,
                  f"previous certificates {usd(earlier)} = earlier bills ({listed}); retainage "
                  f"{doc.retainage_pct}% as in {doc.doc_no}", **numbers)


# ---------------------------------------------------------------------------
# 10. Service agreement fee
# ---------------------------------------------------------------------------


def check_service_fee(ctx: CheckContext) -> CheckResult:
    """Policy §6: a stabilized service invoice must match the agreement's monthly fee (and
    its fee components, when the agreement lists them)."""
    inv, doc, rules = ctx.invoice, ctx.purchase_doc, ctx.rules
    if ctx.match.purchase_doc_type != SERVICE_AGREEMENT:
        return not_applicable(SERVICE_FEE, "the document does not bill a service agreement")
    if doc is None:
        return not_checked(SERVICE_FEE, "the service agreement cannot be used")
    if inv.doc_type == CREDIT_MEMO:
        return not_applicable(SERVICE_FEE, "credit memo")
    if doc.monthly_fee is None or inv.total is None:
        return hold(SERVICE_FEE, K_OTHER, f"monthly fee of {doc.doc_no} or the invoice total not "
                                          f"read, so the fee cannot be checked")
    tolerance = rules.po_matching.service_agreement_fee_tolerance
    problems = []
    diff = _cents(inv.total - doc.monthly_fee, rules)
    if abs(diff) > tolerance:
        problems.append(f"invoice total {usd(inv.total)} does not match the {doc.doc_no} monthly "
                        f"fee {usd(doc.monthly_fee)} (difference {usd(diff)}, tolerance "
                        f"{usd(tolerance)})")
    for component in doc.lines:
        if component.amount is None:
            continue
        billed = [inv.lines[lm.doc_line_no - 1].amount for lm in ctx.match.line_matches
                  if lm.purchase_doc_line_no == component.line_no
                  and lm.doc_line_no <= len(inv.lines)]
        amount = sum((a for a in billed if a is not None), Decimal(0))
        if abs(_cents(amount - component.amount, rules)) > tolerance:
            problems.append(f"{_quote(component.description)} billed {usd(amount)}, the "
                            f"agreement fee is {usd(component.amount)}")
    numbers = dict(monthly_fee=doc.monthly_fee, invoice_total=inv.total, tolerance=tolerance)
    if problems:
        return hold(SERVICE_FEE, K_OTHER, f"{'; '.join(problems)} (Policy §6)", **numbers)
    parts = f" ({', '.join(f'{c.description} {usd(c.amount)}' for c in doc.lines if c.amount)})" \
        if doc.lines else ""
    return passed(SERVICE_FEE, f"invoice total {usd(inv.total)} matches the {doc.doc_no} monthly "
                               f"fee{parts}", **numbers)


# ---------------------------------------------------------------------------
# 11-13. Bill date period, vendor coding data, credit memo original
# ---------------------------------------------------------------------------


def check_bill_date_period(ctx: CheckContext) -> CheckResult:
    """Policy §7, ASSUMPTIONS #43: a bill dated in a Future period follows
    periods.future_dated_action (default hold); a date in no period always holds."""
    inv, rules, ref = ctx.invoice, ctx.rules, ctx.ref
    day = inv.invoice_date
    if day is None:
        return hold(BILL_DATE_PERIOD, K_OTHER, "bill date not read")
    tab = ctx.config.settings.inputs.master_data.sheets.periods
    period = refdata.period_for(ref, day)
    if period is None:
        return hold(BILL_DATE_PERIOD, K_OTHER, f"bill date {mdy(day)} is in no period on the "
                                               f"{tab} tab, so the posting period cannot be set")
    if refdata.is_open_period(period, rules):
        return passed(BILL_DATE_PERIOD, f"bill date {mdy(day)} is in {period.label} "
                                        f"({period.status})")
    try:
        open_period = refdata.current_open_period(ref, rules)
    except refdata.ReferenceDataError as exc:
        return hold(BILL_DATE_PERIOD, K_OTHER, f"bill date {mdy(day)} is in {period.label} "
                                               f"({period.status}) and {exc}")
    future = _same(period.status, rules.periods.future_status)
    if future and rules.periods.future_dated_action == "hold":
        return hold(BILL_DATE_PERIOD, K_OTHER,
                    f"bill date {mdy(day)} is in {period.label}, a {period.status} period; "
                    f"held rather than posted to {open_period.label} before the vendor dated "
                    f"it (rules.yaml periods.future_dated_action: hold; Policy §7, §1)",
                    period=period.label, judgment="future-dated bill held "
                                                  "(periods.future_dated_action, ASSUMPTIONS #43)")
    return passed(BILL_DATE_PERIOD, f"bill date {mdy(day)} is in {period.label} "
                                    f"({period.status}); posts on the first day of "
                                    f"{open_period.label} (Policy §7)", period=period.label)


def check_vendor_coding_data(ctx: CheckContext) -> CheckResult:
    """Vendor master fields coding needs (rules.yaml vendors.coding_fields, e.g. terms)."""
    v = ctx.vendor
    if v is None:
        return not_checked(VENDOR_CODING_DATA, "vendor not identified")
    blank = [_vendor_header(ctx.config, f) for f in ctx.rules.vendors.coding_fields
             if getattr(v, f) is None]
    if blank:
        return hold(VENDOR_CODING_DATA, K_OTHER,
                    f"{v.vendor_id} {v.name!r} has no {', '.join(blank)} in the vendor master "
                    f"(blank or unreadable), which coding needs; the invoice's own value is not "
                    f"used (Policy §7)", fields=blank)
    shown = ", ".join(f"{_vendor_header(ctx.config, f)} {getattr(v, f)}"
                      for f in ctx.rules.vendors.coding_fields)
    return passed(VENDOR_CODING_DATA, f"vendor master has {shown or 'every field coding needs'}")


def invoice_key(text: str) -> str:
    """Letters and digits only, upper case: 'pbs 603977' = 'PBS-603977'."""
    return "".join(c for c in text.upper() if c.isalnum())


def check_credit_original_number(ctx: CheckContext) -> CheckResult:
    """Policy §9: a credit memo is coded like the original bill and its description names
    the original invoice. A credit memo that prints no original invoice number is held."""
    inv = ctx.invoice
    if inv.doc_type != CREDIT_MEMO:
        return not_applicable(CREDIT_ORIGINAL_NUMBER, "not a credit memo")
    if inv.original_invoice_ref is None:
        return hold(CREDIT_ORIGINAL_NUMBER, K_OTHER,
                    "credit memo does not name the original invoice (§9)")
    return passed(CREDIT_ORIGINAL_NUMBER,
                  f"credit memo names original invoice {inv.original_invoice_ref}")


def check_credit_original(ctx: CheckContext) -> CheckResult:
    """A printed original invoice should be in the bill history or entered earlier
    (Policy §9). Not a hold: noted INFO when it cannot be found. A credit memo that prints
    no original number is held by check_credit_original_number instead."""
    inv, m = ctx.invoice, ctx.match
    if inv.doc_type != CREDIT_MEMO:
        return not_applicable(CREDIT_ORIGINAL, "not a credit memo")
    if inv.original_invoice_ref is None:
        return not_checked(CREDIT_ORIGINAL, "no original invoice number printed "
                                            f"(held by {CREDIT_ORIGINAL_NUMBER})")
    if m.vendor_id is None:
        return not_checked(CREDIT_ORIGINAL, "vendor not identified")
    key = invoice_key(inv.original_invoice_ref)
    found = [b for b in ctx.prior.bills_for(m.vendor_id) if invoice_key(b.bill_no) == key]
    if not found:
        return info(CREDIT_ORIGINAL, f"original invoice not found: {inv.original_invoice_ref} is "
                                     f"not in {m.vendor_id}'s bill history or earlier bills",
                    original_invoice=inv.original_invoice_ref)
    b = found[0]
    return passed(CREDIT_ORIGINAL, f"original invoice {b.bill_no} ({usd(b.amount)}) found "
                                   f"{_SOURCE_LABEL[b.source]}", original_invoice=b.bill_no)


# ---------------------------------------------------------------------------
# 14. Vendor type limits (Task 12: an optional control, not in the policy)
# ---------------------------------------------------------------------------


def check_vendor_type_limit(ctx: CheckContext) -> CheckResult | list[CheckResult]:
    """rules.yaml vendor_type_limits: hold a bill whose total exceeds a limit set for the
    vendor's Vendor Type. Off while the list is empty. Credit memos are not held by it."""
    limits, inv, v = ctx.rules.vendor_type_limits, ctx.invoice, ctx.vendor
    if not limits:
        return not_applicable(VENDOR_TYPE_LIMIT, "no vendor_type_limits in rules.yaml")
    if inv.doc_type == CREDIT_MEMO:
        return not_applicable(VENDOR_TYPE_LIMIT, "credit memo")
    if v is None:
        return not_checked(VENDOR_TYPE_LIMIT, "vendor not identified")
    header = _vendor_header(ctx.config, "vendor_type")
    if v.vendor_type is None:
        return hold(VENDOR_TYPE_LIMIT, K_OTHER,
                    f"{v.vendor_id}'s {header} is blank in the vendor master, so the "
                    f"rules.yaml vendor_type_limits cannot be checked")
    applying = [lim for lim in limits if any(_same(v.vendor_type, t) for t in lim.vendor_types)]
    if not applying:
        return passed(VENDOR_TYPE_LIMIT, f"no limit for {header} {v.vendor_type!r}")
    if inv.total is None:
        return hold(VENDOR_TYPE_LIMIT, K_OTHER,
                    "bill total not read, so the vendor type limit cannot be checked")
    over = [lim for lim in applying if inv.total > lim.threshold]
    if not over:
        lowest = min(lim.threshold for lim in applying)
        return passed(VENDOR_TYPE_LIMIT, f"bill total {usd(inv.total)} is within the "
                                         f"{usd(lowest)} limit for {v.vendor_type!r}")
    return [hold(VENDOR_TYPE_LIMIT, lim.exception,
                 f"bill total {usd(inv.total)} exceeds {usd(lim.threshold)} for {v.vendor_id}'s "
                 f"{header} {v.vendor_type!r} (rules.yaml vendor_type_limits)",
                 total=inv.total, threshold=lim.threshold, vendor_type=v.vendor_type)
            for lim in over]


# ---------------------------------------------------------------------------
# All checks
# ---------------------------------------------------------------------------

CHECKS: tuple[Callable[[CheckContext], CheckResult | list[CheckResult]], ...] = (
    check_match_issues,
    check_bill_to_correction,
    check_payment_details,
    check_over_po,
    check_change_order_lines,
    check_contract_sum,
    check_lien_waiver,
    check_insurance,
    check_pay_app_history,
    check_service_fee,
    check_bill_date_period,
    check_vendor_coding_data,
    check_credit_original_number,
    check_credit_original,
    check_vendor_type_limit,
)


def run_checks(
    extraction: ExtractionResult,
    match: MatchResult | None,
    ref: ReferenceData,
    index: PurchaseDocIndex,
    prior: PriorBillings,
    config: Config,
    logger: ExecutionLogger | None = None,
) -> list[CheckResult]:
    """Every check on one document, in order. Writes one execution-log event with a logger.

    Without an invoice only the extraction result is reported. A document that is not a bill
    or credit gets the extraction and document type checks only: nothing else applies."""
    results = check_extraction(extraction)
    invoice = extraction.invoice
    if invoice is not None:
        results.append(check_document_type(invoice))
        if invoice.doc_type in BILL_TYPES:
            if match is None:
                raise ValueError(f"{extraction.source_file}: run_checks needs the match result")
            ctx = build_context(extraction, match, ref, index, prior, config)
            for check in CHECKS:
                outcome = check(ctx)
                results.extend(outcome if isinstance(outcome, list) else [outcome])
    if logger is not None:
        log_checks(logger, extraction.source_file, results, config.rules)
    return results


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


class CheckSummary(DataModel):
    """What the checks add up to, for the pipeline's decision (Task 11) and the log.

    `codes` and `routes` are in rules.yaml route_priority order; the primary route is the
    route of the first. Confidence: low when an extraction issue is involved, medium for a
    judgment call (future date, fuzzy vendor match, suggested PO, inferred category), high
    when a clear rule failed or everything passed.
    """

    held: bool
    exception_keys: list[str] = []
    codes: list[str] = []
    routes: list[str] = []
    primary_key: str | None = None
    primary_code: str | None = None
    primary_route: str | None = None
    confidence: Confidence
    confidence_reason: str
    info: list[str] = []


def summarize(checks: Sequence[CheckResult], rules: Rules) -> CheckSummary:
    holds = [c for c in checks if not c.passed and c.severity == "HOLD"]
    order = {k: i for i, k in enumerate(rules.route_priority)}
    keys = sorted(dict.fromkeys(c.exception_key for c in holds if c.exception_key),
                  key=lambda k: order[k])
    codes_cfg = rules.exception_codes
    codes = [getattr(codes_cfg, k).code for k in keys]
    routes = list(dict.fromkeys(getattr(codes_cfg, k).route for k in keys))
    notes = [c.reason for c in checks if not c.passed and c.severity == "INFO"]

    extraction = [c.reason for c in holds if c.check == EXTRACTION]
    judgments = list(dict.fromkeys(str(c.details[JUDGMENT]) for c in checks
                                   if JUDGMENT in c.details))
    confidence: Confidence
    if extraction:
        confidence, why = "low", f"depends on an extraction issue: {'; '.join(extraction)}"
    elif judgments:
        confidence, why = "medium", f"judgment call: {'; '.join(judgments)}"
    elif keys:
        confidence, why = "high", f"clear rule failed: {', '.join(codes)}"
    else:
        confidence, why = "high", "every check passed"
    return CheckSummary(
        held=bool(keys), exception_keys=keys, codes=codes, routes=routes,
        primary_key=keys[0] if keys else None, primary_code=codes[0] if codes else None,
        primary_route=getattr(codes_cfg, keys[0]).route if keys else None,
        confidence=confidence, confidence_reason=why, info=notes,
    )


def log_checks(
    logger: ExecutionLogger, doc_id: str, checks: Sequence[CheckResult], rules: Rules
) -> None:
    """One execution-log event per document: every check's result and the summary."""
    summary = summarize(checks, rules)
    failed = [c for c in checks if not c.passed]
    logger.log_event(doc_id, LOG_STEP, "WARN" if failed else "OK", {
        "summary": summary.model_dump(mode="json"),
        "checks": [c.model_dump(mode="json") for c in checks],
    })
