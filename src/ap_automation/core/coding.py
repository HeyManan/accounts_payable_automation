"""Coding (Task 9): turn a document that passed every check into its Sage Intacct bill lines
or Entrata handoff rows, with its required approvers. Deterministic Python, no LLM.

    result = code_document(invoice, match, reference, po_index, config, logger)
    result.bill_lines / result.entrata_rows / result.approvers

Coding never decides holds. When a document cannot be coded safely (a placeholder value,
GL or approver is missing, an Entrata GL does not match, the totals do not tie, a line
fails validation) it raises CodingError with a plain-English reason, and the pipeline
(Task 11) holds the document with OTHER.

What is built (Policy section in brackets; values from rules.yaml, settings.yaml `coding`
and the master data workbook):

| Category / kind | Lines |
|---|---|
| construction invoice or credit [§3 §4 §9] | one bill line per PO line the document maps to (invoice lines on the same PO line summed); GL from the cost type's COGS account; tax allocated by taxable amount, rounding difference on the largest line |
| construction pay application [§5] | gross work this period to the COGS account, retainage withheld as a negative line to `gl.retainage_account`, same project, cost code, cost type |
| corporate shared software [§2] | subscription split per the Allocation_Table on the vendor's Default GL (rounding difference to `rounding.allocation_difference_to_entity`); one-time services 100% to `gl.one_time_services_entity` on `gl.one_time_services_account` |
| other corporate [§2 §3] | one line per invoice line, corporate entity, vendor Default GL |
| stabilized [§2 §3] | Entrata rows: one per fee component of the service agreement, else one; GL from `coding.entrata_gl_keywords` |

Header fields [§7, Field_Guide]: BILL_NO as printed; DOC_TYPE bill / adjustment; posting
date the bill date in an Open period, else the first day of the open period; DUE_DATE the
bill date plus the vendor master term's days (an adjustment is due on its bill date);
TERM_NAME from the vendor master, never the invoice.

Before returning, the lines are validated (sum to the amount owed, GL valid and never
forbidden, cost type allowed for the cost code, required dimensions present, text fits),
and one execution-log event is written per document.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field

from ap_automation.config import Config, Rules, Settings, template_fields
from ap_automation.core import approvals as appr
from ap_automation.core import reference as refdata
from ap_automation.core.po_index import (
    InactivePurchaseDocError,
    get_purchase_doc,
    normalize_name,
    usable_purchase_doc,
)
from ap_automation.core.rules import usd
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    BillLine,
    Category,
    DataModel,
    EntrataRow,
    ExtractedInvoice,
    MatchResult,
    Money,
    Project,
    PurchaseDoc,
    PurchaseDocIndex,
    PurchaseDocLine,
    ReferenceData,
    Vendor,
)

LOG_STEP = "coding"

# Internal names: DocType values and rules.yaml category keys.
INVOICE = "invoice"
PAY_APPLICATION = "pay_application"
CREDIT_MEMO = "credit_memo"
CODED_DOC_TYPES = (INVOICE, PAY_APPLICATION, CREDIT_MEMO)
CONSTRUCTION = "construction"
STABILIZED = "stabilized"
CORPORATE = "corporate"

# Template placeholders shortened (in this order) when text is too long. Identifiers,
# numbers and amounts are never cut.
SHRINKABLE = ("item", "project_name", "vendor_short")
# Characters removed from the end of shortened text.
_TRAILING = " ,;:-/&("

_HUNDRED = Decimal(100)
_ZERO = Decimal(0)


class CodingError(ValueError):
    """The document cannot be coded safely; the pipeline holds it (OTHER) with this reason."""


class CodingResult(DataModel):
    """What coding produced for one document (Task 9). Read by the pipeline (Task 11).

    `bill_lines` for Sage Intacct (construction, corporate), `entrata_rows` for a
    stabilized community. `total` is the amount owed (negative for a credit); the lines or
    rows add up to it.
    """

    supdoc_id: str
    category: Category
    system: str
    total: Money
    approvers: list[str] = Field(min_length=1)
    # Why each additional approver is needed (Task 10 approvals.csv); empty when none.
    approval_basis: list[str] = Field(default_factory=list)
    bill_lines: list[BillLine] = Field(default_factory=list)
    entrata_rows: list[EntrataRow] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def cents(value: Decimal, rules: Rules) -> Decimal:
    """Round to the configured quantum and mode (rules.yaml rounding)."""
    return value.quantize(rules.rounding.quantum, rounding=rules.rounding.mode)


def allocate(
    total: Decimal, weights: Sequence[Decimal], rules: Rules, difference_to: int
) -> list[Decimal]:
    """Split `total` in proportion to `weights`, each part rounded to the cent, with the
    rounding difference on the part at `difference_to`. Parts add up to `total` exactly."""
    whole = sum(weights, _ZERO)
    if whole == 0:
        raise CodingError(f"cannot split {usd(total)}: the weights add up to zero")
    parts = [cents(total * w / whole, rules) for w in weights]
    parts[difference_to] += total - sum(parts, _ZERO)
    return parts


def largest(values: Sequence[Decimal]) -> int:
    """Index of the largest value by size (credits are negative); the first on a tie."""
    return max(range(len(values)), key=lambda i: (abs(values[i]), -i))


def has_phrase(text: str | None, phrase: str, equivalents: Mapping[str, str]) -> bool:
    """True when `phrase` appears in `text` as whole words (case and punctuation ignored)."""
    if not text:
        return False
    words = normalize_name(phrase, dict(equivalents))
    return bool(words) and f" {words} " in f" {normalize_name(text, dict(equivalents))} "


def pct_text(value: Decimal) -> str:
    """10 -> "10", 12.5 -> "12.5" (no trailing zeros, never scientific notation)."""
    return format(value.normalize(), "f")


def format_date(day: date, settings: Settings) -> str:
    """A date as the import file writes it (settings.yaml coding.date_format, MM/DD/YYYY)."""
    return day.strftime(settings.coding.date_format)


def supdoc_id(invoice: ExtractedInvoice) -> str:
    """SUPDOC_ID: the source file name without its extension (Field_Guide)."""
    return Path(invoice.source_file).stem


def vendor_short(name: str, config: Config) -> str:
    """The vendor name without legal suffixes, first `coding.vendor_short_words` words."""
    eq = config.settings.inputs.name_equivalents
    suffixes = {normalize_name(s, eq) for s in config.settings.matching.legal_suffixes}
    words = name.split()
    stripped = True
    while stripped and len(words) > 1:
        stripped = False
        for k in range(min(3, len(words) - 1), 0, -1):
            if normalize_name(" ".join(words[-k:]), eq) in suffixes:
                words = words[:-k]
                stripped = True
                break
    short = " ".join(words[: config.settings.coding.vendor_short_words])
    return short.rstrip(_TRAILING) or name


def shorten(text: str, max_len: int, stopwords: Sequence[str] = ()) -> str:
    """Cut `text` to at most `max_len` characters at a word boundary, so no word or number
    is split. Trailing punctuation, an unclosed "(" and trailing stopwords are removed."""
    if len(text) <= max_len:
        return text
    if max_len <= 0:
        return ""
    cut = text[: max_len + 1]
    idx = max(cut.rfind(" "), cut.rfind("\t"))
    out = text[:idx] if idx > 0 else ""
    stop = {s.casefold() for s in stopwords}
    while True:
        before = out
        out = out.rstrip(_TRAILING)
        if out.count("(") > out.count(")"):
            out = out[: out.rfind("(")]
        words = out.split()
        if words and words[-1].casefold().rstrip(".") in stop:
            out = " ".join(words[:-1])
        if out == before:
            return out


def render(template: str, values: Mapping[str, Any], config: Config, what: str) -> str:
    """Fill a coding template. Every placeholder it uses must have a value; text longer
    than `coding.max_text_length` is shortened in the SHRINKABLE placeholders only."""
    limit = config.settings.coding.max_text_length
    names = template_fields(template)
    missing = [n for n in dict.fromkeys(names) if values.get(n) is None]
    if missing:
        raise CodingError(f"{what}: template {template!r} needs "
                          f"{', '.join('{' + n + '}' for n in missing)}, which is not known "
                          f"for this document")
    vals = {n: str(values[n]) for n in names}

    def fill() -> str:
        return " ".join(template.format(**vals).split())

    text = fill()
    stopwords = config.settings.matching.invoice_lines.stopwords
    for name in SHRINKABLE:
        if len(text) <= limit:
            break
        if name in vals:
            over = len(text) - limit
            vals[name] = shorten(vals[name], len(vals[name]) - over, stopwords)
            text = fill()
    if len(text) > limit:
        raise CodingError(f"{what} {text!r} is {len(text)} characters, more than {limit}, and "
                          f"cannot be shortened without cutting a number or identifier")
    if not text:
        raise CodingError(f"{what}: template {template!r} gives empty text")
    return text


def _column(config: Config, sheet: str, field_name: str) -> str:
    """A master data column header, for reasons ("Default GL")."""
    columns = getattr(config.settings.inputs.master_data.columns, sheet)
    return columns.headers().get(field_name, field_name)


def _field(name: str) -> str:
    """A BillLine field as the template names the column (acct_no -> ACCT_NO)."""
    return name.upper()


# ---------------------------------------------------------------------------
# Dates and terms (Policy §7)
# ---------------------------------------------------------------------------


def posting_date(bill_date: date, ref: ReferenceData, rules: Rules, tab: str) -> date:
    """GL_POSTING_DATE: the bill date if its period is Open; otherwise the first day of the
    current open period. A Future period posts there only with
    periods.future_dated_action: post_to_open (with hold, Task 7 already held it)."""
    period = refdata.period_for(ref, bill_date)
    if period is None:
        raise CodingError(f"bill date {bill_date.isoformat()} is in no period on the {tab} tab")
    if refdata.is_open_period(period, rules):
        return bill_date
    try:
        open_period = refdata.current_open_period(ref, rules)
    except refdata.ReferenceDataError as exc:
        raise CodingError(f"bill date period {period.label} is {period.status} and {exc}") from exc
    future = period.status.strip().casefold() == rules.periods.future_status.strip().casefold()
    if future:
        if rules.periods.future_dated_action != "post_to_open":
            raise CodingError(
                f"bill date is in {period.label}, a {period.status} period, and "
                f"periods.future_dated_action is {rules.periods.future_dated_action}")
        return open_period.start_date
    if period.start_date > open_period.end_date:
        raise CodingError(f"bill date is in {period.label} ({period.status}), after the open "
                          f"period {open_period.label}; the posting date cannot be set")
    return open_period.start_date


def post_month(day: date, ref: ReferenceData, tab: str) -> date:
    """First day of the period a posting date falls in (Entrata Post Month)."""
    period = refdata.period_for(ref, day)
    if period is None:
        raise CodingError(f"posting date {day.isoformat()} is in no period on the {tab} tab")
    return period.start_date


@dataclass(frozen=True)
class Dates:
    bill_date: date
    posting_date: date
    due_date: date
    term_name: str


def document_dates(
    invoice: ExtractedInvoice, vendor: Vendor, ref: ReferenceData, config: Config, credit: bool
) -> Dates:
    """Bill, posting and due date, and the vendor master term (Policy §7)."""
    if invoice.invoice_date is None:
        raise CodingError("the bill date was not read")
    bill = invoice.invoice_date
    tab = config.settings.inputs.master_data.sheets.periods
    posting = posting_date(bill, ref, config.rules, tab)
    if vendor.terms is None:
        raise CodingError(f"{vendor.vendor_id} has no {_column(config, 'vendors', 'terms')} in "
                          f"the vendor master")
    days = config.rules.coding.days_for(vendor.terms)
    if days is None:
        raise CodingError(f"{vendor.vendor_id} terms {vendor.terms!r} are not in rules.yaml "
                          f"coding.term_days, so the due date cannot be calculated")
    due = bill if credit else date.fromordinal(bill.toordinal() + days)
    return Dates(bill, posting, due, vendor.terms)


# ---------------------------------------------------------------------------
# The document being coded
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CodingContext:
    invoice: ExtractedInvoice
    match: MatchResult
    ref: ReferenceData
    config: Config
    vendor: Vendor
    category: str
    purchase_doc: PurchaseDoc | None
    project: Project | None
    credit: bool
    values: dict[str, Any] = field(default_factory=dict)  # template placeholders

    @property
    def rules(self) -> Rules:
        return self.config.rules

    def text(self, template: str, what: str, **values: Any) -> str:
        return render(template, {**self.values, **values}, self.config, what)

    def po_line(self, line_no: int | None) -> PurchaseDocLine | None:
        if self.purchase_doc is None or line_no is None:
            return None
        return next((ln for ln in self.purchase_doc.lines if ln.line_no == line_no), None)


def _purchase_doc(match: MatchResult, index: PurchaseDocIndex) -> PurchaseDoc | None:
    if match.purchase_doc_no is None:
        return None
    entry = get_purchase_doc(index, match.purchase_doc_no)
    if entry is None:
        raise CodingError(f"{match.purchase_doc_no} is no longer in the PO index")
    try:
        return usable_purchase_doc(entry)
    except InactivePurchaseDocError as exc:
        raise CodingError(str(exc)) from exc


def build_context(
    invoice: ExtractedInvoice, match: MatchResult, ref: ReferenceData,
    index: PurchaseDocIndex, config: Config,
) -> CodingContext:
    if invoice.doc_type not in CODED_DOC_TYPES:
        raise CodingError(f"a {invoice.doc_type} document is not a bill or credit")
    if invoice.invoice_no is None:
        raise CodingError("the invoice number was not read")
    if invoice.total is None:
        raise CodingError("the bill total was not read")
    if match.vendor_id is None:
        raise CodingError("the vendor is not identified")
    vendor = refdata.vendor(ref, match.vendor_id)
    if vendor is None or not refdata.is_active_vendor(vendor, config.rules):
        state = "not in the vendor master" if vendor is None else vendor.status
        raise CodingError(f"vendor {match.vendor_id} is {state}")
    if match.category is None:
        raise CodingError("the category (construction, stabilized, corporate) is not known")
    credit = invoice.doc_type == CREDIT_MEMO
    if credit and invoice.original_invoice_ref is None:
        # Safety net: rules.py credit_original_number holds these first (Policy §9).
        raise CodingError("credit memo does not name the original invoice (§9)")
    if credit and invoice.total >= 0:
        raise CodingError(f"credit memo total {usd(invoice.total)} is not negative")
    if not credit and invoice.total <= 0:
        raise CodingError(f"bill total {usd(invoice.total)} is not positive")
    if invoice.doc_type == PAY_APPLICATION and match.category != CONSTRUCTION:
        raise CodingError(f"a pay application for a {match.category} document is not covered "
                          f"by the policy")
    doc = _purchase_doc(match, index)
    project = refdata.project(ref, match.project_id) if match.project_id else None
    if match.project_id is not None and project is None:
        raise CodingError(f"project {match.project_id} is not on the "
                          f"{config.settings.inputs.master_data.sheets.projects} tab")
    reference_no = match.purchase_doc_no or match.reference_no
    values = {
        "vendor_name": vendor.name,
        "vendor_short": vendor_short(vendor.name, config),
        "invoice_no": invoice.invoice_no,
        "application_no": invoice.pay_app.application_no if invoice.pay_app else None,
        "project_id": project.project_id if project else None,
        "project_name": project.name if project else None,
        "reference_no": reference_no,
        "original_invoice": invoice.original_invoice_ref,
        "item": doc.description if doc else None,
    }
    return CodingContext(invoice, match, ref, config, vendor, match.category, doc, project,
                         credit, values)


# ---------------------------------------------------------------------------
# Amounts: invoice lines, tax (Policy §4)
# ---------------------------------------------------------------------------


def line_amounts(invoice: ExtractedInvoice) -> list[Decimal]:
    if not invoice.lines:
        raise CodingError("the document has no line table to code")
    missing = [i for i, ln in enumerate(invoice.lines, start=1) if ln.amount is None]
    if missing:
        raise CodingError(f"invoice line(s) {missing} have no amount")
    return [ln.amount for ln in invoice.lines]  # type: ignore[misc]  # checked above


def taxable_flags(invoice: ExtractedInvoice) -> list[bool]:
    """Which lines the tax applies to: the lines marked taxable when the document marks
    any line; otherwise every line (ASSUMPTIONS, Task 9)."""
    marks = [ln.taxable for ln in invoice.lines]
    if any(m is not None for m in marks):
        return [m is True for m in marks]
    return [True] * len(marks)


def allocate_tax(tax: Decimal, taxable_amounts: Sequence[Decimal], rules: Rules) -> list[Decimal]:
    """A single tax total split in proportion to the taxable amounts, rounded to the cent,
    with the rounding difference on the largest line (Policy §4)."""
    if tax == 0:
        return [_ZERO] * len(taxable_amounts)
    if sum(taxable_amounts, _ZERO) == 0:
        raise CodingError(f"tax {usd(tax)} is printed but no line is taxable")
    return allocate(tax, taxable_amounts, rules, largest(taxable_amounts))


def check_ties(amounts: Sequence[Decimal], tax: Decimal, invoice: ExtractedInvoice) -> None:
    lines = sum(amounts, _ZERO)
    if lines + tax != invoice.total:
        raise CodingError(f"lines {usd(lines)} + tax {usd(tax)} = {usd(lines + tax)} does not "
                          f"equal the total {usd(invoice.total)}")  # type: ignore[arg-type]


def per_line_totals(ctx: CodingContext) -> list[Decimal]:
    """Each invoice line's amount plus its share of the tax; they add up to the total."""
    inv = ctx.invoice
    amounts = line_amounts(inv)
    tax = inv.tax_amount or _ZERO
    check_ties(amounts, tax, inv)
    flags = taxable_flags(inv)
    shares = allocate_tax(tax, [a if f else _ZERO for a, f in zip(amounts, flags)], ctx.rules)
    return [a + s for a, s in zip(amounts, shares)]


def _descriptions(ctx: CodingContext, line_nos: Sequence[int]) -> str | None:
    texts = [ctx.invoice.lines[i - 1].description for i in line_nos]
    if any(t is None for t in texts):
        return None
    return ctx.config.settings.coding.item_separator.join(t for t in texts if t)


# ---------------------------------------------------------------------------
# Bill lines before the header is added
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    acct_no: str
    location_id: str
    department_id: str
    memo: str
    amount: Decimal
    project_id: str | None = None
    task_id: str | None = None
    cost_type_id: str | None = None


def _cogs(ctx: CodingContext, cost_type: str) -> str:
    account = refdata.cogs_account(ctx.ref, cost_type)
    if account is None:
        tab = ctx.config.settings.inputs.master_data.sheets.cost_types
        raise CodingError(f"cost type {cost_type} is not on the {tab} tab, so its COGS account "
                          f"is not known")
    return account


def _mapping(ctx: CodingContext, count: int) -> dict[int, tuple[int, str, str]]:
    """Document line -> (PO line, cost code, cost type), every line mapped (Task 6)."""
    by_line = {lm.doc_line_no: lm for lm in ctx.match.line_matches}
    out = {}
    for no in range(1, count + 1):
        lm = by_line.get(no)
        if lm is None or lm.purchase_doc_line_no is None:
            why = f": {lm.basis}" if lm is not None else ""
            raise CodingError(f"line {no} is not mapped to a line of "
                              f"{ctx.match.purchase_doc_no}{why}")
        if lm.cost_code is None or lm.cost_type is None:
            raise CodingError(f"line {no} maps to {ctx.match.purchase_doc_no} line "
                              f"{lm.purchase_doc_line_no}, which has no cost code and cost type")
        out[no] = (lm.purchase_doc_line_no, lm.cost_code, lm.cost_type)
    return out


def _construction_base(ctx: CodingContext) -> tuple[str, str, str]:
    """(entity, department, project) of a construction job cost line (Policy §2)."""
    rule = ctx.rules.categories.construction
    if ctx.project is None:
        raise CodingError("no project for a construction job cost line")
    return rule.entity, rule.department, ctx.project.project_id  # type: ignore[return-value]


def job_cost_lines(ctx: CodingContext) -> list[Line]:
    """One bill line per PO line (invoice lines on it summed, tax following the lines)."""
    inv = ctx.invoice
    entity, dept, project_id = _construction_base(ctx)
    amounts = line_amounts(inv)
    tax = inv.tax_amount or _ZERO
    check_ties(amounts, tax, inv)
    flags = taxable_flags(inv)
    mapping = _mapping(ctx, len(amounts))

    groups: dict[int, list[int]] = {}
    for no in sorted(mapping, key=lambda n: (mapping[n][0], n)):
        groups.setdefault(mapping[no][0], []).append(no)
    po_lines = list(groups)
    base = [sum((amounts[n - 1] for n in groups[p]), _ZERO) for p in po_lines]
    taxable = [sum((amounts[n - 1] for n in groups[p] if flags[n - 1]), _ZERO) for p in po_lines]
    shares = allocate_tax(tax, taxable, ctx.rules)

    memos = ctx.config.settings.coding.line_memos
    lines = []
    for p, amount, share in zip(po_lines, base, shares):
        nos = groups[p]
        codes = {mapping[n][1:] for n in nos}
        if len(codes) > 1:
            raise CodingError(f"invoice lines {nos} on {ctx.match.purchase_doc_no} line {p} "
                              f"have different cost codes {sorted(codes)}")
        ((cost_code, cost_type),) = codes
        po_line = ctx.po_line(p)
        item = (_descriptions(ctx, nos) if len(nos) == 1 or po_line is None
                or po_line.description is None else po_line.description)
        template = memos.job_cost_taxed if share != 0 else memos.job_cost
        memo = ctx.text(template, _field("line_memo"), item=item, tax=usd(share),
                        cost_code=cost_code, po_line_no=p)
        lines.append(Line(_cogs(ctx, cost_type), entity, dept, memo, amount + share,
                          project_id, cost_code, cost_type))
    return lines


def pay_app_lines(ctx: CodingContext) -> tuple[list[Line], Decimal]:
    """Gross work this period, and retainage withheld as a negative line (Policy §5).
    Returns the lines and the gross work (the approval basis)."""
    inv, rules = ctx.invoice, ctx.rules
    pa = inv.pay_app
    if pa is None:
        raise CodingError("the pay application block was not read")
    needed = {"work completed this period": pa.total_this_period,
              "retainage percentage": pa.retainage_pct,
              "retainage this period": pa.total_retainage_this_period,
              "current payment due": pa.current_payment_due,
              "application number": pa.application_no}
    missing = [k for k, v in needed.items() if v is None]
    if missing:
        raise CodingError(f"pay application: {', '.join(missing)} not read")
    gross: Decimal = pa.total_this_period  # type: ignore[assignment]
    printed: Decimal = pa.total_retainage_this_period  # type: ignore[assignment]
    if pa.lines:
        this_period = [ln.this_period for ln in pa.lines]
        if any(v is None for v in this_period):
            raise CodingError("pay application: a line's work this period was not read")
        if sum(this_period, _ZERO) != gross:  # type: ignore[arg-type]
            raise CodingError(f"pay application lines add up to "
                              f"{usd(sum(this_period, _ZERO))}, not the work this period "  # type: ignore[arg-type]
                              f"{usd(gross)}")
    fraction = pa.retainage_pct / _HUNDRED  # type: ignore[operator]  # 10 -> 0.10 (ASSUMPTIONS #16)
    retainage = cents(gross * fraction, rules)
    if retainage != printed:
        raise CodingError(f"retainage {pct_text(pa.retainage_pct)}% of {usd(gross)} is "  # type: ignore[arg-type]
                          f"{usd(retainage)}, but the application prints {usd(printed)} "
                          f"withheld this period")
    net = gross - retainage
    if net != pa.current_payment_due or net != inv.total:
        raise CodingError(f"gross {usd(gross)} less retainage {usd(retainage)} is {usd(net)}, "
                          f"but the current payment due is {usd(pa.current_payment_due)} "  # type: ignore[arg-type]
                          f"and the bill total {usd(inv.total)}")  # type: ignore[arg-type]

    count = len(pa.lines)
    if count == 0:
        raise CodingError("pay application: no continuation sheet lines to map to the "
                          "subcontract")
    mapping = _mapping(ctx, count)
    codes = {m[1:] for m in mapping.values()}
    if len(codes) > 1:
        raise CodingError(f"pay application lines map to several cost codes {sorted(codes)}; "
                          f"the policy codes one gross work line")
    ((cost_code, cost_type),) = codes
    entity, dept, project_id = _construction_base(ctx)
    descriptions = [ln.description for ln in pa.lines]
    item = (ctx.config.settings.coding.item_separator.join(d for d in descriptions if d)
            if all(descriptions) else ctx.values.get("item"))
    memos = ctx.config.settings.coding.line_memos
    pct = pct_text(pa.retainage_pct)  # type: ignore[arg-type]
    lines = [Line(_cogs(ctx, cost_type), entity, dept,
                  ctx.text(memos.pay_app_work, _field("line_memo"), item=item,
                           cost_code=cost_code, retainage_pct=pct),
                  gross, project_id, cost_code, cost_type)]
    if retainage != 0:
        lines.append(Line(rules.gl.retainage_account, entity, dept,
                          ctx.text(memos.pay_app_retainage, _field("line_memo"),
                                   cost_code=cost_code, retainage_pct=pct),
                          -retainage, project_id, cost_code, cost_type))
    return lines, gross


def corporate_lines(ctx: CodingContext) -> list[Line]:
    """Corporate (Policy §2, §3): shared software split per the Allocation_Table, one-time
    services to HCM on 65010; other corporate bills to the corporate entity. Vendor Default
    GL, vendor Owner Dept on every line; no project, cost code or cost type."""
    inv, rules, v = ctx.invoice, ctx.rules, ctx.vendor
    if v.default_gl is None:
        raise CodingError(f"{v.vendor_id} has no {_column(ctx.config, 'vendors', 'default_gl')} "
                          f"in the vendor master")
    if v.owner_dept is None:
        raise CodingError(f"{v.vendor_id} has no {_column(ctx.config, 'vendors', 'owner_dept')} "
                          f"in the vendor master")
    totals = per_line_totals(ctx)
    memos = ctx.config.settings.coding.line_memos
    entity = rules.categories.corporate.entity
    coding = rules.coding
    eq = ctx.config.settings.inputs.name_equivalents
    shared = v.vendor_type is not None and any(
        v.vendor_type.strip().casefold() == t.strip().casefold()
        for t in coding.shared_software_vendor_types)

    if not shared:
        return [Line(v.default_gl, entity, v.owner_dept,  # type: ignore[arg-type]
                     ctx.text(memos.corporate, _field("line_memo"), item=_descriptions(ctx, [n])),
                     amount)
                for n, amount in enumerate(totals, start=1)]

    one_time = [n for n, ln in enumerate(inv.lines, start=1)
                if any(has_phrase(ln.description, k, eq) for k in coding.one_time_service_keywords)]
    subscription = [n for n in range(1, len(totals) + 1) if n not in one_time]
    lines: list[Line] = []
    if subscription:
        shares = ctx.ref.allocation
        target = rules.rounding.allocation_difference_to_entity
        ids = [s.entity_id for s in shares]
        if target not in ids:
            raise CodingError(f"rounding.allocation_difference_to_entity {target} has no share "
                              f"on the {ctx.config.settings.inputs.master_data.sheets.allocation} "
                              f"tab")
        amount = sum((totals[n - 1] for n in subscription), _ZERO)
        parts = allocate(amount, [s.fraction for s in shares], rules, ids.index(target))
        item = _descriptions(ctx, subscription)
        for share, part in zip(shares, parts):
            if part == 0:
                continue
            memo = ctx.text(memos.allocated, _field("line_memo"), item=item,
                            entity=share.entity_id, share_pct=pct_text(share.fraction * _HUNDRED))
            lines.append(Line(v.default_gl, share.entity_id, v.owner_dept, memo, part))
    for n in one_time:
        memo = ctx.text(memos.one_time, _field("line_memo"), item=_descriptions(ctx, [n]),
                        entity=rules.gl.one_time_services_entity)
        lines.append(Line(rules.gl.one_time_services_account, rules.gl.one_time_services_entity,
                          v.owner_dept, memo, totals[n - 1]))
    return lines


# ---------------------------------------------------------------------------
# Entrata handoff rows (Policy §2, §3)
# ---------------------------------------------------------------------------


def entrata_gl(text: str | None, ref: ReferenceData, config: Config, what: str) -> str:
    """The one Entrata GL whose rules.yaml keywords appear in `text`."""
    eq = config.settings.inputs.name_equivalents
    hits = [e.gl for e in config.rules.coding.entrata_gl_keywords
            if any(has_phrase(text, k, eq) for k in e.keywords)]
    if not hits:
        raise CodingError(f"no Entrata GL keyword (rules.yaml coding.entrata_gl_keywords) "
                          f"matches {what} {text!r}")
    if len(hits) > 1:
        raise CodingError(f"{what} {text!r} matches several Entrata GLs {hits}; none is chosen")
    gl = hits[0]
    if not refdata.is_entrata_gl_valid(ref, gl):
        raise CodingError(f"Entrata GL {gl} is not on the "
                          f"{config.settings.inputs.master_data.sheets.gl_entrata} tab")
    return gl


@dataclass(frozen=True)
class EntrataPart:
    gl: str
    item: str | None
    amount: Decimal


def entrata_parts(ctx: CodingContext) -> list[EntrataPart]:
    """One part per fee component billed, else one for the whole agreement."""
    doc = ctx.purchase_doc
    if doc is None:
        raise CodingError("a stabilized document needs its service agreement to choose the "
                          "Entrata GL")
    if not doc.lines:
        what = f"{doc.doc_no} scope"
        return [EntrataPart(entrata_gl(doc.description, ctx.ref, ctx.config, what),
                            doc.description, ctx.invoice.total)]  # type: ignore[arg-type]
    totals = per_line_totals(ctx)
    by_line = {lm.doc_line_no: lm.purchase_doc_line_no for lm in ctx.match.line_matches}
    groups: dict[int, list[int]] = {}
    for n in range(1, len(totals) + 1):
        component = by_line.get(n)
        if component is None:
            raise CodingError(f"invoice line {n} is not mapped to a fee component of "
                              f"{doc.doc_no}")
        groups.setdefault(component, []).append(n)
    parts = []
    for component in doc.lines:
        nos = groups.pop(component.line_no, [])
        if not nos:
            continue
        what = f"{doc.doc_no} fee component {component.line_no}"
        parts.append(EntrataPart(entrata_gl(component.description, ctx.ref, ctx.config, what),
                                 component.description,
                                 sum((totals[n - 1] for n in nos), _ZERO)))
    if groups:
        raise CodingError(f"invoice lines map to fee components {sorted(groups)} that "
                          f"{doc.doc_no} does not list")
    return parts


def entrata_rows(
    ctx: CodingContext, dates: Dates, approvers: Sequence[str], supdoc: str
) -> list[EntrataRow]:
    project = ctx.project
    if project is None:
        raise CodingError("a stabilized document needs its property (project)")
    tab = ctx.config.settings.inputs.master_data.sheets.periods
    month = post_month(dates.posting_date, ctx.ref, tab)
    template = _description_template(ctx)
    approver = ctx.config.settings.coding.approver_separator.join(approvers)
    return [EntrataRow(
        property=project.name, owner_entity=project.owner_entity,
        project_id=project.project_id, vendor_id=ctx.vendor.vendor_id,
        vendor_name=ctx.vendor.name, invoice_no=ctx.invoice.invoice_no,
        invoice_date=dates.bill_date, post_month=month, due_date=dates.due_date,
        entrata_gl=part.gl, description=ctx.text(template, "description", item=part.item),
        amount=part.amount, approver=approver, supdoc_id=supdoc,
    ) for part in entrata_parts(ctx)]


# ---------------------------------------------------------------------------
# Validation before returning (step 8)
# ---------------------------------------------------------------------------


def _check_sign(amount: Decimal, credit: bool, retainage: bool, where: str) -> None:
    if credit and amount >= 0:
        raise CodingError(f"{where}: an adjustment line must be negative, not {usd(amount)}")
    if not credit and retainage and amount >= 0:
        raise CodingError(f"{where}: the retainage line must be negative, not {usd(amount)}")
    if not credit and not retainage and amount <= 0:
        raise CodingError(f"{where}: a bill line must be positive, not {usd(amount)}")


def _check_sum(amounts: Sequence[Decimal], total: Decimal, what: str) -> None:
    got = sum(amounts, _ZERO)
    if got != total:
        raise CodingError(f"{what} add up to {usd(got)}, not the amount owed {usd(total)}")


def validate_bill_lines(lines: Sequence[BillLine], ctx: CodingContext) -> None:
    """Every rule the import file must meet; a failure names the field (Field_Guide)."""
    ref, rules, config = ctx.ref, ctx.rules, ctx.config
    limit = config.settings.coding.max_text_length
    if not lines:
        raise CodingError("no bill lines were produced")
    _check_sum([ln.amount for ln in lines], ctx.invoice.total, "bill lines")  # type: ignore[arg-type]
    job_cost = ctx.category == CONSTRUCTION
    for ln in lines:
        where = f"line {ln.line_no}"
        if len(ln.description) > limit:
            raise CodingError(f"{where}: {_field('description')} is over {limit} characters")
        if len(ln.line_memo) > limit:
            raise CodingError(f"{where}: {_field('line_memo')} is over {limit} characters")
        if refdata.is_gl_forbidden(rules, ln.acct_no):
            raise CodingError(f"{where}: {_field('acct_no')} {ln.acct_no} is a forbidden account")
        if not refdata.is_gl_known(ref, ln.acct_no):
            raise CodingError(f"{where}: {_field('acct_no')} {ln.acct_no} is not on the "
                              f"{config.settings.inputs.master_data.sheets.gl_intacct} tab")
        if refdata.entity(ref, ln.location_id) is None:
            raise CodingError(f"{where}: {_field('location_id')} {ln.location_id} is not an "
                              f"entity")
        if refdata.department(ref, ln.department_id) is None:
            raise CodingError(f"{where}: {_field('department_id')} {ln.department_id} is not a "
                              f"department")
        if ln.task_id is not None:
            if ln.cost_type_id is None:
                raise CodingError(f"{where}: {_field('task_id')} {ln.task_id} needs a "
                                  f"{_field('cost_type_id')}")
            if refdata.allowed_cost_types(ref, ln.task_id) is None:
                raise CodingError(f"{where}: {_field('task_id')} {ln.task_id} is not a cost code")
            if not refdata.is_cost_type_allowed(ref, ln.task_id, ln.cost_type_id):
                raise CodingError(f"{where}: {_field('cost_type_id')} {ln.cost_type_id} is not "
                                  f"allowed for cost code {ln.task_id}")
        elif ln.cost_type_id is not None:
            raise CodingError(f"{where}: {_field('cost_type_id')} without a {_field('task_id')}")
        dims = (ln.project_id, ln.task_id, ln.cost_type_id)
        if job_cost and None in dims:
            raise CodingError(f"{where}: a job cost line needs {_field('project_id')}, "
                              f"{_field('task_id')} and {_field('cost_type_id')}")
        if not job_cost and dims != (None, None, None):
            raise CodingError(f"{where}: {_field('project_id')}, {_field('task_id')} and "
                              f"{_field('cost_type_id')} must be blank for {ctx.category}")
        if ln.project_id is not None and refdata.project(ref, ln.project_id) is None:
            raise CodingError(f"{where}: {_field('project_id')} {ln.project_id} is not a project")
        _check_sign(ln.amount, ctx.credit, ln.acct_no == rules.gl.retainage_account, where)
    if job_cost and not lines[0].reference_no:
        raise CodingError(f"{_field('reference_no')} is required for job cost")


def validate_entrata_rows(rows: Sequence[EntrataRow], ctx: CodingContext) -> None:
    limit = ctx.config.settings.coding.max_text_length
    if not rows:
        raise CodingError("no Entrata rows were produced")
    _check_sum([r.amount for r in rows], ctx.invoice.total, "Entrata rows")  # type: ignore[arg-type]
    for i, row in enumerate(rows, start=1):
        where = f"Entrata row {i}"
        if not refdata.is_entrata_gl_valid(ctx.ref, row.entrata_gl):
            raise CodingError(f"{where}: Entrata GL {row.entrata_gl} is not valid")
        if refdata.entity(ctx.ref, row.owner_entity) is None:
            raise CodingError(f"{where}: owner entity {row.owner_entity} is not an entity")
        if len(row.description) > limit:
            raise CodingError(f"{where}: description is over {limit} characters")
        _check_sign(row.amount, ctx.credit, False, where)


# ---------------------------------------------------------------------------
# Whole document
# ---------------------------------------------------------------------------


def _description_template(ctx: CodingContext) -> str:
    template = ctx.config.settings.coding.description_template(ctx.category,
                                                               ctx.invoice.doc_type)
    if template is None:
        raise CodingError(f"no description template for a {ctx.invoice.doc_type} in "
                          f"{ctx.category} (settings.yaml coding.descriptions)")
    return template


def _approvers(ctx: CodingContext, gross: Decimal) -> tuple[list[str], list[str]]:
    """(approvers, basis of each additional approver)."""
    basis = appr.ApprovalBasis(gross_work=gross, bill_total=ctx.invoice.total)  # type: ignore[arg-type]
    try:
        return (appr.required_approvers(ctx.invoice, ctx.match, ctx.ref, ctx.config, basis),
                appr.approval_basis(ctx.invoice, ctx.match, ctx.config, basis))
    except appr.ApprovalError as exc:
        raise CodingError(f"approvers: {exc}") from exc


def _bill_lines(ctx: CodingContext, lines: Sequence[Line], dates: Dates, supdoc: str) -> list[BillLine]:
    doc_types = ctx.config.settings.coding.doc_types
    description = ctx.text(_description_template(ctx), _field("description"))
    header = dict(
        bill_no=ctx.invoice.invoice_no,
        doc_type=doc_types.adjustment if ctx.credit else doc_types.bill,
        vendor_id=ctx.vendor.vendor_id, bill_date=dates.bill_date,
        gl_posting_date=dates.posting_date, due_date=dates.due_date,
        term_name=dates.term_name, reference_no=ctx.values["reference_no"],
        description=description, supdoc_id=supdoc,
    )
    return [BillLine(**header, line_no=i, acct_no=ln.acct_no, location_id=ln.location_id,
                     department_id=ln.department_id, project_id=ln.project_id,
                     task_id=ln.task_id, cost_type_id=ln.cost_type_id, line_memo=ln.memo,
                     amount=ln.amount)
            for i, ln in enumerate(lines, start=1)]


def code_document(
    invoice: ExtractedInvoice,
    match: MatchResult,
    ref: ReferenceData,
    index: PurchaseDocIndex,
    config: Config,
    logger: ExecutionLogger | None = None,
) -> CodingResult:
    """Code one document that passed every check. Raises CodingError when it cannot be
    coded safely. Writes one execution-log event (OK or ERROR) when a logger is given."""
    try:
        result = _code(invoice, match, ref, index, config)
    except CodingError as exc:
        if logger is not None:
            logger.log_event(invoice.source_file, LOG_STEP, "ERROR", {
                "supdoc_id": supdoc_id(invoice), "reason": str(exc)})
        raise
    if logger is not None:
        log_coding(logger, invoice, result, config)
    return result


def _code(
    invoice: ExtractedInvoice, match: MatchResult, ref: ReferenceData,
    index: PurchaseDocIndex, config: Config,
) -> CodingResult:
    ctx = build_context(invoice, match, ref, index, config)
    supdoc = supdoc_id(invoice)
    dates = document_dates(invoice, ctx.vendor, ref, config, ctx.credit)
    total: Decimal = invoice.total  # type: ignore[assignment]  # checked in build_context
    system = getattr(config.rules.categories, ctx.category).system

    if ctx.category == STABILIZED:
        approvers, why = _approvers(ctx, total)
        rows = entrata_rows(ctx, dates, approvers, supdoc)
        validate_entrata_rows(rows, ctx)
        return CodingResult(supdoc_id=supdoc, category=ctx.category, system=system,  # type: ignore[arg-type]
                            total=total, approvers=approvers, approval_basis=why,
                            entrata_rows=rows)

    gross = total
    if ctx.category == CONSTRUCTION:
        if invoice.doc_type == PAY_APPLICATION:
            lines, gross = pay_app_lines(ctx)
        else:
            lines = job_cost_lines(ctx)
    else:
        lines = corporate_lines(ctx)
    bill_lines = _bill_lines(ctx, lines, dates, supdoc)
    validate_bill_lines(bill_lines, ctx)
    approvers, why = _approvers(ctx, gross)
    return CodingResult(supdoc_id=supdoc, category=ctx.category, system=system,  # type: ignore[arg-type]
                        total=total, approvers=approvers, approval_basis=why,
                        bill_lines=bill_lines)


def log_coding(
    logger: ExecutionLogger, invoice: ExtractedInvoice, result: CodingResult, config: Config
) -> None:
    """One execution-log event per document: the lines or rows produced and the approvers."""
    first = result.bill_lines[0] if result.bill_lines else None
    dates = {}
    if first is not None:
        dates = {name: format_date(getattr(first, name), config.settings)
                 for name in ("bill_date", "gl_posting_date", "due_date")}
    logger.log_event(invoice.source_file, LOG_STEP, "OK", {
        "supdoc_id": result.supdoc_id,
        "category": result.category,
        "system": result.system,
        "total": result.total,
        "approvers": result.approvers,
        "approval_basis": result.approval_basis,
        "dates": dates,
        "bill_lines": [ln.model_dump(mode="json") for ln in result.bill_lines],
        "entrata_rows": [r.model_dump(mode="json") for r in result.entrata_rows],
    })
