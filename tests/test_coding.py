"""Tests for coding (core/coding.py): Intacct bill lines, Entrata rows, dates and validation.

Part 1 codes the committed extraction fixtures (tests/fixtures/extracted/), matched against
the real master data and contracts folder, and compares every field the task names. Part 2
changes one thing at a time (an invoice field, a vendor record, a match, a config value) to
cover rounding, dates, Entrata GLs, the safety checks and the log. No test calls the LLM.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from ap_automation.config import Config, ConfigError, load_config
from ap_automation.core import coding as cd
from ap_automation.core import match as mt
from ap_automation.core import reference as refdata
from ap_automation.core.coding import CodingError, CodingResult
from ap_automation.core.po_index import sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    BillLine,
    ExtractedInvoice,
    MatchResult,
    PurchaseDocIndex,
    ReferenceData,
)
from tests.test_rules import RULES, SETTINGS, edit, inv, with_rules, with_vendor

D = Decimal


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(SETTINGS, RULES)


@pytest.fixture(scope="module")
def ref(config: Config) -> ReferenceData:
    return load_reference(config).data


@pytest.fixture(scope="module")
def index(config: Config, ref: ReferenceData, tmp_path_factory) -> PurchaseDocIndex:
    out = tmp_path_factory.mktemp("reference") / config.settings.outputs.po_index_file
    return sync_po_index(config, ref, index_path=out).index


def code(
    invoice: ExtractedInvoice | str, ref: ReferenceData, index: PurchaseDocIndex,
    config: Config, match: MatchResult | None = None, logger: ExecutionLogger | None = None,
) -> CodingResult:
    if isinstance(invoice, str):
        invoice = inv(invoice)
    match = match or mt.match_invoice(invoice, ref, index, config)
    return cd.code_document(invoice, match, ref, index, config, logger)


def fmt(day: date, config: Config) -> str:
    return cd.format_date(day, config.settings)


def lines(result: CodingResult) -> list[tuple[str, str, str | None, str | None, str | None, Decimal]]:
    """(ACCT_NO, LOCATION_ID, PROJECT_ID, TASK_ID, COST_TYPE_ID, AMOUNT) per bill line."""
    return [(ln.acct_no, ln.location_id, ln.project_id, ln.task_id, ln.cost_type_id, ln.amount)
            for ln in result.bill_lines]


def header(result: CodingResult) -> BillLine:
    first = result.bill_lines[0]
    for ln in result.bill_lines:  # header fields repeat on every line
        assert ln.model_dump(include=HEADER) == first.model_dump(include=HEADER)
    return first


HEADER = {"bill_no", "doc_type", "vendor_id", "bill_date", "gl_posting_date", "due_date",
          "term_name", "reference_no", "description", "supdoc_id"}


# ---------------------------------------------------------------------------
# Part 1: the fixtures
# ---------------------------------------------------------------------------


@pytest.mark.snapshot
def test_0002_ledgerloop_shared_software_is_allocated(ref, index, config) -> None:
    r = code("0002", ref, index, config)
    assert r.category == "corporate" and r.system == config.rules.categories.corporate.system
    assert [(ln.location_id, ln.acct_no, ln.amount) for ln in r.bill_lines] == [
        ("HCM", "66025", D("1452.90")),
        ("HPC", "66025", D("1271.29")),
        ("HPM", "66025", D("908.06")),
        ("HCM", "65010", D("1050.00")),
    ]
    assert r.total == D("4682.25") == sum(ln.amount for ln in r.bill_lines)
    assert {ln.department_id for ln in r.bill_lines} == {"IT"}
    assert all(ln.project_id is None and ln.task_id is None and ln.cost_type_id is None
               for ln in r.bill_lines)
    h = header(r)
    assert h.bill_no == "LL-2026-1184" and h.doc_type == "Bill" and h.vendor_id == "V1008"
    assert h.reference_no == "OF-2024-0332"
    assert (fmt(h.bill_date, config), fmt(h.gl_posting_date, config),
            fmt(h.due_date, config)) == ("10/01/2026", "10/01/2026", "10/31/2026")
    assert h.term_name == "Net 30"
    assert h.supdoc_id == "APINBOX_0002"
    assert r.approvers == ["Department head, IT"]
    assert [ln.line_no for ln in r.bill_lines] == [1, 2, 3, 4]


@pytest.mark.snapshot
def test_0003_gulfline_pay_app_has_work_and_retainage_lines(ref, index, config) -> None:
    r = code("0003", ref, index, config)
    assert lines(r) == [
        ("51000", "HPC", "2410315", "03300", "S", D("148500.00")),
        ("20500", "HPC", "2410315", "03300", "S", D("-14850.00")),
    ]
    assert {ln.department_id for ln in r.bill_lines} == {"OPS"}
    assert r.total == D("133650.00") == sum(ln.amount for ln in r.bill_lines)
    h = header(r)
    assert h.reference_no == "SC2410315-03"
    assert (fmt(h.bill_date, config), fmt(h.gl_posting_date, config),
            fmt(h.due_date, config)) == ("09/30/2026", "10/01/2026", "10/30/2026")
    assert h.description == "Gulfline Concrete Pay App 3 Pointe Grand Columbia"
    assert r.bill_lines[1].line_memo == "Retainage 10% Pay App 3"
    assert r.approvers == ["Project Manager, Pointe Grand Columbia", "VP Construction"]
    assert r.approval_basis == ["VP Construction: gross work $148,500.00 exceeds $100,000.00"]


def test_0005_coastal_uses_vendor_master_terms(ref, index, config) -> None:
    invoice = inv("0005")
    assert invoice.terms_printed == "Due upon receipt"
    r = code(invoice, ref, index, config)
    assert lines(r) == [("54000", "HPC", "2410315", "01540", "O", D("1240.00"))]
    h = header(r)
    assert h.term_name == "Net 15"
    assert fmt(h.due_date, config) == "10/16/2026"


@pytest.mark.snapshot
def test_0008_magnolia_entrata_row(ref, index, config) -> None:
    r = code("0008", ref, index, config)
    assert r.bill_lines == [] and r.category == "stabilized"
    (row,) = r.entrata_rows
    assert (row.property, row.owner_entity, row.project_id, row.vendor_id) == (
        "Pointe Grand Athens", "PGATH", "310522", "V1012")
    assert row.vendor_name == "Magnolia Pool Services LLC"
    assert (row.invoice_no, row.entrata_gl, row.amount) == ("MPS-4471", "6200-0085", D("1475.00"))
    assert row.post_month == date(2026, 10, 1)
    assert fmt(row.invoice_date, config) == "10/01/2026"
    assert fmt(row.due_date, config) == "10/31/2026"
    assert row.approver == "Community Manager, Pointe Grand Athens"
    assert r.approvers == ["Community Manager, Pointe Grand Athens"]
    assert row.supdoc_id == "APINBOX_0008"
    assert len(row.description) <= config.settings.coding.max_text_length


def test_0010_ridgeway_tax_follows_po_lines(ref, index, config) -> None:
    r = code("0010", ref, index, config)
    assert lines(r) == [
        ("53000", "HPC", "2410315", "06100", "E", D("5616.00")),   # 5,200.00 + tax 416.00
        ("53000", "HPC", "2410315", "09250", "E", D("1452.60")),   # 1,345.00 + tax 107.60
    ]
    assert r.total == D("7068.60")
    assert fmt(header(r).due_date, config) == "11/04/2026"
    assert "$416.00" in r.bill_lines[0].line_memo
    assert "$107.60" in r.bill_lines[1].line_memo


def test_0011_pinecrest_credit_is_a_negative_adjustment(ref, index, config) -> None:
    r = code("0011", ref, index, config)
    assert lines(r) == [("50000", "HPC", "2410315", "06100", "M", D("-2160.00"))]
    h = header(r)
    assert h.doc_type == "Adjustment"
    assert fmt(h.bill_date, config) == fmt(h.due_date, config) == "10/02/2026"
    assert "PBS-603977" in h.description
    assert r.approvers == ["AP Manager review"]
    assert r.total == D("-2160.00")


@pytest.mark.parametrize("name, expected, due, approvers", [
    ("0014", [("50000", "HPC", "241088", "22000", "M", D("8081.71"))], "11/06/2026",
     ["Project Manager, Pointe Grand Kingsland East"]),
    ("0016", [("54000", "HPC", "241088", "01560", "O", D("2180.00"))], "10/23/2026",
     ["Project Manager, Pointe Grand Kingsland East"]),
    ("0018", [("50000", "HPC", "241088", "31230", "M", D("16948.80"))], "11/01/2026",
     ["Project Manager, Pointe Grand Kingsland East"]),
])
def test_single_line_construction_invoices(ref, index, config, name, expected, due,
                                           approvers) -> None:
    r = code(name, ref, index, config)
    assert lines(r) == expected
    assert fmt(header(r).due_date, config) == due
    assert r.approvers == approvers


def test_0014_posts_to_hpc_although_addressed_to_hllc(ref, index, config) -> None:
    r = code("0014", ref, index, config)
    assert {ln.location_id for ln in r.bill_lines} == {"HPC"}
    assert header(r).reference_no == "PO241088-031"


def test_0006_sterling_one_row_per_fee_component(ref, index, config) -> None:
    """0006 is held (BANKCHG), but its coding is still defined."""
    r = code("0006", ref, index, config)
    assert [(row.entrata_gl, row.amount) for row in r.entrata_rows] == [
        ("6200-0055", D("3150.00")), ("6200-0075", D("700.00"))]
    assert {row.owner_entity for row in r.entrata_rows} == {"PGSIM"}
    assert r.approvers == ["Community Manager, Pointe Grand Simpsonville"]


CODABLE = ["0001", "0002", "0003", "0005", "0006", "0007", "0008", "0009", "0010", "0011",
           "0013", "0014", "0015", "0016", "0017", "0018", "0019", "0020"]


@pytest.mark.parametrize("name", CODABLE)
def test_every_codable_fixture_passes_validation(ref, index, config, name) -> None:
    r = code(name, ref, index, config)
    rows = r.bill_lines or r.entrata_rows
    assert sum(x.amount for x in rows) == r.total
    limit = config.settings.coding.max_text_length
    for ln in r.bill_lines:
        assert len(ln.description) <= limit and len(ln.line_memo) <= limit
        assert refdata.is_gl_valid(ref, config.rules, ln.acct_no)
    assert r.approvers


@pytest.mark.snapshot
@pytest.mark.parametrize("name, reason", [
    ("0004", "vendor is not identified"),
    ("0012", "category"),
])
def test_unmatched_documents_cannot_be_coded(ref, index, config, name, reason) -> None:
    with pytest.raises(CodingError, match=reason):
        code(name, ref, index, config)


# ---------------------------------------------------------------------------
# Part 2: pay applications
# ---------------------------------------------------------------------------


def test_retainage_is_exactly_ten_percent(ref, index, config) -> None:
    r = code("0003", ref, index, config)
    assert cd.cents(D("148500.00") * D("10") / 100, config.rules) == D("14850.00")
    assert r.bill_lines[1].amount == D("-14850.00")


def test_retainage_that_does_not_match_the_percentage_raises(ref, index, config) -> None:
    bad = edit(inv("0003"), pay_app__total_retainage_this_period="14000.00")
    with pytest.raises(CodingError, match="retainage 10% of \\$148,500.00 is \\$14,850.00"):
        code(bad, ref, index, config)


def test_bill_total_must_equal_current_payment_due(ref, index, config) -> None:
    bad = edit(inv("0003"), total="133000.00")
    with pytest.raises(CodingError, match="current payment due"):
        code(bad, ref, index, config)


def test_pay_app_lines_must_add_up_to_work_this_period(ref, index, config) -> None:
    bad = edit(inv("0003"), pay_app__lines__0__this_period="70000.00")
    with pytest.raises(CodingError, match="lines add up to"):
        code(bad, ref, index, config)


def test_pay_app_retainage_line_uses_the_configured_account(ref, index, config) -> None:
    changed = with_rules(config, "gl.retainage_account", "13005")
    r = code("0003", ref, index, changed)
    assert r.bill_lines[1].acct_no == "13005"


# ---------------------------------------------------------------------------
# Part 2: tax and allocation rounding
# ---------------------------------------------------------------------------


def test_tax_rounding_difference_goes_to_the_largest_line(config) -> None:
    # 0.10 over 1 : 1 : 2 -> 0.025, 0.025, 0.05 -> 0.03 + 0.03 + 0.05 = 0.11; -0.01 on line 3
    shares = cd.allocate_tax(D("0.10"), [D("1"), D("1"), D("2")], config.rules)
    assert shares == [D("0.03"), D("0.03"), D("0.04")]
    assert sum(shares) == D("0.10")


def test_tax_rounding_difference_on_an_invoice(ref, index, config) -> None:
    # 523.61 on 5,200 / 1,345 -> 416.0008 and 107.6002: the extra cent goes to the 5,200 line
    changed = edit(inv("0010"), tax_amount="523.61", total="7068.61")
    r = code(changed, ref, index, config)
    assert [ln.amount for ln in r.bill_lines] == [D("5616.01"), D("1452.60")]


def test_only_lines_marked_taxable_carry_tax(ref, index, config) -> None:
    changed = edit(inv("0010"), lines__0__taxable=True, lines__1__taxable=True,
                   lines__2__taxable=True, lines__3__taxable=False,
                   tax_amount="505.60", total="7050.60")
    r = code(changed, ref, index, config)
    # telehandler 5,200 taxable; scissor lift 1,120 taxable, its 225 delivery not
    assert [ln.amount for ln in r.bill_lines] == [D("5616.00"), D("1434.60")]


def test_tax_with_no_taxable_line_raises(ref, index, config) -> None:
    changed = edit(inv("0016"), lines__0__taxable=False, tax_amount="10.00", total="2190.00")
    with pytest.raises(CodingError, match="no line is taxable"):
        code(changed, ref, index, config)


def test_totals_that_do_not_tie_raise(ref, index, config) -> None:
    with pytest.raises(CodingError, match="does not equal the total"):
        code(edit(inv("0010"), total="7068.70"), ref, index, config)


def _ledgerloop(subscription: str) -> ExtractedInvoice:
    total = D(subscription) + D("1050.00")
    return edit(inv("0002"), lines__0__amount=subscription, subtotal=str(total), total=str(total))


@pytest.mark.snapshot
def test_allocation_rounding_difference_goes_to_hcm(ref, index, config) -> None:
    # 100.01 x 40 / 35 / 25 % = 40.004, 35.0035, 25.0025 -> 40.00 + 35.00 + 25.00; +0.01 on HCM
    r = code(_ledgerloop("100.01"), ref, index, config)
    assert [(ln.location_id, ln.amount) for ln in r.bill_lines[:3]] == [
        ("HCM", D("40.01")), ("HPC", D("35.00")), ("HPM", D("25.00"))]


@pytest.mark.snapshot
def test_allocation_rounding_entity_is_config(ref, index, config) -> None:
    changed = with_rules(config, "rounding.allocation_difference_to_entity", "HPM")
    r = code(_ledgerloop("100.01"), ref, index, changed)
    assert [(ln.location_id, ln.amount) for ln in r.bill_lines[:3]] == [
        ("HCM", D("40.00")), ("HPC", D("35.00")), ("HPM", D("25.01"))]


def test_one_time_keywords_are_config(ref, index, config) -> None:
    changed = with_rules(config, "coding.one_time_service_keywords", ["training"])
    r = code("0002", ref, index, changed)
    assert {ln.acct_no for ln in r.bill_lines} == {"66025"}  # implementation now allocated
    assert sum(ln.amount for ln in r.bill_lines) == D("4682.25")
    assert len(r.bill_lines) == 3


def test_other_corporate_vendor_is_not_allocated(ref, index, config) -> None:
    ref2 = with_vendor(ref, "V1008", vendor_type="Supplier: Office")
    r = code("0002", ref2, index, config)
    assert [(ln.location_id, ln.acct_no, ln.amount) for ln in r.bill_lines] == [
        ("HCM", "66025", D("3632.25")), ("HCM", "66025", D("1050.00"))]


def test_corporate_vendor_without_default_gl_raises(ref, index, config) -> None:
    invoice = inv("0002")
    match = mt.match_invoice(invoice, ref, index, config)
    ref2 = with_vendor(ref, "V1008", default_gl=None)
    with pytest.raises(CodingError, match="Default GL"):
        cd.code_document(invoice, match, ref2, index, config)


# ---------------------------------------------------------------------------
# Part 2: dates and terms
# ---------------------------------------------------------------------------


@pytest.mark.snapshot
def test_closed_period_posts_on_first_day_of_open_period(ref, index, config) -> None:
    h = header(code("0007", ref, index, config))
    assert (fmt(h.bill_date, config), fmt(h.gl_posting_date, config),
            fmt(h.due_date, config)) == ("09/18/2026", "10/01/2026", "10/18/2026")


@pytest.mark.snapshot
def test_post_to_open_posts_a_november_bill_on_october_first(ref, index, config) -> None:
    changed = with_rules(config, "periods.future_dated_action", "post_to_open")
    h = header(code(edit(inv("0005"), invoice_date="2026-11-03"), ref, index, changed))
    assert fmt(h.gl_posting_date, config) == "10/01/2026"
    assert fmt(h.due_date, config) == "11/18/2026"  # from the bill date, not the posting date


@pytest.mark.snapshot
def test_post_to_open_sets_the_entrata_post_month(ref, index, config) -> None:
    changed = with_rules(config, "periods.future_dated_action", "post_to_open")
    (row,) = code(edit(inv("0008"), invoice_date="2026-11-03"), ref, index, changed).entrata_rows
    assert row.post_month == date(2026, 10, 1)
    assert fmt(row.due_date, config) == "12/03/2026"


@pytest.mark.snapshot
def test_future_bill_with_hold_cannot_be_coded(ref, index, config) -> None:
    with pytest.raises(CodingError, match="future_dated_action is hold"):
        code(edit(inv("0005"), invoice_date="2026-11-03"), ref, index, config)


def test_bill_date_outside_every_period_raises(ref, index, config) -> None:
    with pytest.raises(CodingError, match="in no period"):
        code(edit(inv("0005"), invoice_date="2027-03-01"), ref, index, config)


def test_unknown_vendor_terms_raise(ref, index, config) -> None:
    invoice = inv("0005")
    match = mt.match_invoice(invoice, ref, index, config)
    with pytest.raises(CodingError, match="coding.term_days"):
        cd.code_document(invoice, match, with_vendor(ref, "V1003", terms="Net 60"), index, config)


def test_term_days_are_config(ref, index, config) -> None:
    changed = with_rules(config, "coding.term_days", {"Net 15": 20, "Net 30": 30, "Net 45": 45})
    assert fmt(header(code("0005", ref, index, changed)).due_date, config) == "10/21/2026"


# ---------------------------------------------------------------------------
# Part 2: Entrata GL
# ---------------------------------------------------------------------------


def test_entrata_scope_with_no_gl_match_raises(ref, index, config) -> None:
    with pytest.raises(CodingError, match="no Entrata GL keyword"):
        cd.entrata_gl("Elevator inspection and maintenance", ref, config, "scope")
    changed = with_rules(config, "coding.entrata_gl_keywords", [
        {"gl": "6200-0055", "keywords": ["grounds"]}, {"gl": "6200-0075", "keywords": ["pest"]}])
    with pytest.raises(CodingError, match="SA-PGATH-2026 scope"):
        code("0008", ref, index, changed)


def test_entrata_text_matching_two_gls_raises(ref, config) -> None:
    with pytest.raises(CodingError, match="several Entrata GLs"):
        cd.entrata_gl("Pool and pest service", ref, config, "scope")


def test_entrata_keywords_are_whole_words(ref, config) -> None:
    assert cd.entrata_gl("Grounds maintenance", ref, config, "x") == "6200-0055"
    with pytest.raises(CodingError):
        cd.entrata_gl("Carpool parking", ref, config, "x")  # "pool" inside a word


def test_entrata_gl_not_on_the_tab_raises(ref, config) -> None:
    changed = with_rules(config, "coding.entrata_gl_keywords",
                         [{"gl": "6999-0001", "keywords": ["pool"]}])
    with pytest.raises(CodingError, match="not on the"):
        cd.entrata_gl("Pool service", ref, changed, "scope")


def test_stabilized_invoice_over_threshold_lists_both_approvers(ref, index, config) -> None:
    big = edit(inv("0008"), lines__0__amount="5000.01", subtotal="5000.01", total="5000.01")
    (row,) = code(big, ref, index, config).entrata_rows
    assert row.approver == "Community Manager, Pointe Grand Athens; Regional Property Manager"
    assert code(big, ref, index, config).approval_basis == [
        "Regional Property Manager: bill total $5,000.01 exceeds $5,000.00"]
    assert code("0008", ref, index, config).approval_basis == []


# ---------------------------------------------------------------------------
# Part 2: validation and missing data
# ---------------------------------------------------------------------------


def test_forbidden_gl_is_rejected(ref, index, config) -> None:
    invoice = inv("0002")
    match = mt.match_invoice(invoice, ref, index, config)
    with pytest.raises(CodingError, match="ACCT_NO 20000 is a forbidden account"):
        cd.code_document(invoice, match, with_vendor(ref, "V1008", default_gl="20000"), index,
                         config)
    with pytest.raises(CodingError, match="ACCT_NO 25010 is a forbidden account"):
        cd.code_document(invoice, match, with_vendor(ref, "V1008", default_gl="25010"), index,
                         config)


def test_unknown_gl_is_rejected(ref, index, config) -> None:
    invoice = inv("0002")
    match = mt.match_invoice(invoice, ref, index, config)
    with pytest.raises(CodingError, match="ACCT_NO 99999 is not on the"):
        cd.code_document(invoice, match, with_vendor(ref, "V1008", default_gl="99999"), index,
                         config)


def _with_line_match(match: MatchResult, i: int, **changes: Any) -> MatchResult:
    lms = list(match.line_matches)
    lms[i] = lms[i].model_copy(update=changes)
    return match.model_copy(update={"line_matches": lms})


def test_cost_type_not_allowed_for_cost_code_is_rejected(ref, index, config) -> None:
    invoice = inv("0010")
    match = mt.match_invoice(invoice, ref, index, config)
    bad = match
    for i in range(2):  # both lines of PO line 1, so the group stays consistent
        bad = _with_line_match(bad, i, cost_type="O")
    with pytest.raises(CodingError, match="COST_TYPE_ID O is not allowed for cost code 06100"):
        cd.code_document(invoice, bad, ref, index, config)


def test_unmapped_line_raises(ref, index, config) -> None:
    invoice = inv("0010")
    match = mt.match_invoice(invoice, ref, index, config)
    bad = _with_line_match(match, 1, purchase_doc_line_no=None, cost_code=None, cost_type=None,
                           basis="cannot be tied")
    with pytest.raises(CodingError, match="line 2 is not mapped.*cannot be tied"):
        cd.code_document(invoice, bad, ref, index, config)


def test_credit_without_original_invoice_raises(ref, index, config) -> None:
    """Safety net: rules.py credit_original_number holds these before coding."""
    with pytest.raises(CodingError, match="does not name the original invoice"):
        code(edit(inv("0011"), original_invoice_ref=None), ref, index, config)


def test_credit_with_positive_total_raises(ref, index, config) -> None:
    with pytest.raises(CodingError, match="not negative"):
        code(edit(inv("0011"), total="2160.00"), ref, index, config)


def test_missing_invoice_number_raises(ref, index, config) -> None:
    with pytest.raises(CodingError, match="invoice number"):
        code(edit(inv("0005"), invoice_no=None), ref, index, config)


def test_missing_project_approver_raises(ref, index, config) -> None:
    invoice = inv("0005")
    match = mt.match_invoice(invoice, ref, index, config)
    p = ref.projects["2410315"].model_copy(update={"approver": None})
    ref2 = ref.model_copy(update={"projects": {**ref.projects, "2410315": p}})
    with pytest.raises(CodingError, match="approvers: .*Approver"):
        cd.code_document(invoice, match, ref2, index, config)


# ---------------------------------------------------------------------------
# Part 2: text
# ---------------------------------------------------------------------------


def test_shorten_cuts_at_a_word_boundary_and_never_mid_number() -> None:
    text = "Fence rental 1,450 LF October"
    assert cd.shorten(text, 17) == "Fence rental"
    assert cd.shorten(text, 18) == "Fence rental 1,450"
    assert cd.shorten(text, 100) == text
    assert cd.shorten("Pool and spa maintenance, weekly service and chemicals", 45,
                      ["and"]) == "Pool and spa maintenance, weekly service"
    assert cd.shorten("Telehandler, 10,000 lb class, incl. delivery (framing scope)", 52) == \
        "Telehandler, 10,000 lb class, incl. delivery"


def test_render_shortens_only_free_text(config) -> None:
    values = {"vendor_short": "Summit Framing", "invoice_no": "SFG-2410-04-REVISED-A",
              "project_name": "Pointe Grand Columbia " * 4}
    text = cd.render("{vendor_short} Inv {invoice_no} {project_name}", values, config, "x")
    assert len(text) <= config.settings.coding.max_text_length
    assert "SFG-2410-04-REVISED-A" in text


def test_render_raises_when_an_identifier_does_not_fit(config) -> None:
    with pytest.raises(CodingError, match="cannot be shortened"):
        cd.render("{invoice_no}", {"invoice_no": "X" * 81}, config, "description")


def test_render_raises_for_a_missing_value(config) -> None:
    with pytest.raises(CodingError, match="needs {original_invoice}"):
        cd.render("Credit vs Inv {original_invoice}", {"original_invoice": None}, config, "x")


def test_vendor_short_name(config) -> None:
    assert cd.vendor_short("Summit Framing Group LLC", config) == "Summit Framing"
    assert cd.vendor_short("LedgerLoop Software Inc", config) == "LedgerLoop Software"
    assert cd.vendor_short("Acme, LLC", config) == "Acme"
    assert cd.vendor_short("Inc", config) == "Inc"


def test_description_template_change_is_picked_up(ref, index, config) -> None:
    data = config.settings.coding.model_dump()
    data["descriptions"]["construction"]["invoice"] = "{invoice_no} for {project_id}"
    coding = type(config.settings.coding).model_validate(data)
    changed = config.model_copy(update={
        "settings": config.settings.model_copy(update={"coding": coding})})
    assert header(code("0005", ref, index, changed)).description == "CSS-88502 for 2410315"


# ---------------------------------------------------------------------------
# Part 2: log and config
# ---------------------------------------------------------------------------


@pytest.mark.snapshot
def test_one_log_event_per_document(ref, index, config, tmp_path: Path) -> None:
    log = ExecutionLogger(tmp_path / "log.jsonl", "R1")
    code("0003", ref, index, config, logger=log)
    with pytest.raises(CodingError):
        code(edit(inv("0011"), original_invoice_ref=None), ref, index, config, logger=log)
    events = [json.loads(x) for x in log.path.read_text().splitlines()]
    assert [(e["doc_id"], e["step"], e["result"]) for e in events] == [
        ("APINBOX_0003.pdf", "coding", "OK"), ("APINBOX_0011.pdf", "coding", "ERROR")]
    ok, err = (e["details"] for e in events)
    assert ok["approvers"] == ["Project Manager, Pointe Grand Columbia", "VP Construction"]
    assert [ln["amount"] for ln in ok["bill_lines"]] == ["148500.00", "-14850.00"]
    assert ok["dates"]["gl_posting_date"] == "10/01/2026"
    assert "does not name the original invoice" in err["reason"]


def _write(tmp_path: Path, name: str, data: dict) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _raw(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _settings_copy(tmp_path: Path, data: dict) -> Path:
    data = {**data, "project_root": str(SETTINGS.parent.parent)}
    return _write(tmp_path, "settings.yaml", data)


def test_unknown_template_placeholder_is_rejected(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["coding"]["line_memos"]["job_cost"] = "{item} {colour}"
    with pytest.raises(ConfigError, match="coding.line_memos.job_cost.*colour"):
        load_config(_settings_copy(tmp_path, data), RULES)


def test_description_for_unknown_kind_is_rejected(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["coding"]["descriptions"]["corporate"]["statement"] = "{invoice_no}"
    with pytest.raises(ConfigError, match="not document kinds"):
        load_config(_settings_copy(tmp_path, data), RULES)


@pytest.mark.parametrize("key", ["term_days", "entrata_gl_keywords",
                                 "one_time_service_keywords", "shared_software_vendor_types"])
def test_missing_coding_rule_names_the_key(tmp_path: Path, key: str) -> None:
    data = _raw(RULES)
    del data["coding"][key]
    with pytest.raises(ConfigError, match=f"coding.{key}: missing required key"):
        load_config(SETTINGS, _write(tmp_path, "rules.yaml", data))


def test_entrata_gl_listed_twice_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["coding"]["entrata_gl_keywords"].append({"gl": "6200-0085", "keywords": ["spa"]})
    with pytest.raises(ConfigError, match="more than once"):
        load_config(SETTINGS, _write(tmp_path, "rules.yaml", data))


def test_same_term_twice_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["coding"]["term_days"]["net 30"] = 31
    with pytest.raises(ConfigError, match="are the same"):
        load_config(SETTINGS, _write(tmp_path, "rules.yaml", data))
