"""Tests for the rule checks (core/rules.py) and prior billings (core/prior_billings.py).

Part 1 runs every check on the committed extraction fixtures (tests/fixtures/extracted/),
matched against the real master data and contracts folder, with prior billings from the
bill history only (no ledger, no other invoices from the run). Part 2 changes one thing at a
time (an invoice field, a vendor record, a purchase document, a config value) to cover the
pass and fail cases of each check. No test calls the LLM.
"""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ap_automation.config import Config, ExceptionCodes, Rules, load_config
from ap_automation.core import match as mt
from ap_automation.core import rules as rl
from ap_automation.core.extract import ExtractionIssue, ExtractionResult
from ap_automation.core.po_index import sync_po_index
from ap_automation.core.prior_billings import (
    HistoryBillings,
    PriorBill,
    from_history,
    from_invoice,
)
from ap_automation.core.reference import load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    CheckResult,
    ExtractedInvoice,
    MatchResult,
    PurchaseDocIndex,
    ReferenceData,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "extracted"
SRC = REPO_ROOT / "src" / "ap_automation"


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


@pytest.fixture(scope="module")
def history(ref: ReferenceData) -> HistoryBillings:
    return HistoryBillings.from_reference(ref)


def extraction(name: str) -> ExtractionResult:
    return ExtractionResult.model_validate_json(
        (FIXTURES / f"APINBOX_{name}.json").read_text(encoding="utf-8"))


def inv(name: str) -> ExtractedInvoice:
    result = extraction(name)
    assert result.invoice is not None
    return result.invoice


def edit(invoice: ExtractedInvoice, **changes: Any) -> ExtractedInvoice:
    """A copy of an invoice with fields changed ("vendor__name", "pay_app__lines__2__x")."""
    data = invoice.model_dump(mode="json")
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[last] = value
    return ExtractedInvoice.model_validate(data)


def with_vendor(ref: ReferenceData, vendor_id: str, **changes: Any) -> ReferenceData:
    v = ref.vendors[vendor_id].model_copy(update=changes)
    return ref.model_copy(update={"vendors": {**ref.vendors, vendor_id: v}})


def with_rules(config: Config, key: str, value: Any) -> Config:
    """A copy of the config with one rules.yaml value changed and validated again."""
    data = config.rules.model_dump(by_alias=True)
    target = data
    *parents, last = key.split(".")
    for part in parents:
        target = target[part]
    target[last] = value
    return config.model_copy(update={"rules": Rules.model_validate(data)})


class Run:
    """Matches and checks one document; keeps the parts for assertions."""

    def __init__(self, invoice: ExtractedInvoice | str, ref: ReferenceData,
                 index: PurchaseDocIndex, config: Config, prior: Any,
                 issues: list[ExtractionIssue] | None = None) -> None:
        if isinstance(invoice, str):
            invoice = inv(invoice)
        base = extraction(invoice.source_file.removeprefix("APINBOX_").removesuffix(".pdf"))
        self.extraction = base.model_copy(update={"invoice": invoice,
                                                  "issues": issues or base.issues})
        self.invoice = invoice
        self.config = config
        self.match: MatchResult = mt.match_invoice(invoice, ref, index, config)
        self.checks = rl.run_checks(self.extraction, self.match, ref, index, prior, config)
        self.summary = rl.summarize(self.checks, config.rules)
        self.ctx = rl.build_context(self.extraction, self.match, ref, index, prior, config)

    @property
    def failed(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    @property
    def holds(self) -> list[CheckResult]:
        return [c for c in self.failed if c.severity == "HOLD"]

    @property
    def keys(self) -> set[str]:
        return {c.exception_key for c in self.holds}  # type: ignore[misc]

    def check(self, name: str) -> CheckResult:
        (result,) = [c for c in self.checks if c.check == name]
        return result

    def hold_for(self, key: str) -> CheckResult:
        (result,) = [c for c in self.holds if c.exception_key == key]
        return result


@pytest.fixture(scope="module")
def run(config, ref, index, history):
    def _run(invoice: ExtractedInvoice | str, **kw: Any) -> Run:
        return Run(invoice, kw.get("ref", ref), kw.get("index", index),
                   kw.get("config", config), kw.get("prior", history), kw.get("issues"))
    return _run


def route(config: Config, key: str) -> str:
    return getattr(config.rules.exception_codes, key).route


# ===========================================================================
# Part 1: the 20 Batch 01 / 02 documents (history only)
# ===========================================================================

EXPECTED_HOLDS = {
    "0001": {"over_po"},
    "0004": {"new_vendor", "other"},
    "0006": {"bank_change"},
    "0009": {"unapproved_change_order", "lien_waiver_missing"},
    "0012": {"no_po"},
    "0013": {"lien_waiver_missing", "coi_expired"},
}
ALL = [f"{n:04d}" for n in range(1, 21)]


@pytest.mark.snapshot
@pytest.mark.parametrize("name", ALL)
def test_fixture_holds(run, name: str) -> None:
    """Every document gets exactly the expected holds (duplicates are Task 8)."""
    r = run(name)
    assert r.keys == EXPECTED_HOLDS.get(name, set())
    assert r.summary.held == (name in EXPECTED_HOLDS)


@pytest.mark.snapshot
@pytest.mark.parametrize("name", [n for n in ALL if n not in EXPECTED_HOLDS and n != "0014"])
def test_clean_fixtures_pass_every_check(run, name: str) -> None:
    r = run(name)
    assert r.failed == []
    assert (r.summary.confidence, r.summary.confidence_reason) == ("high", "every check passed")
    assert r.summary.primary_route is None and r.summary.codes == []


@pytest.mark.snapshot
def test_0001_over_po(run, config) -> None:
    r = run("0001")
    c = r.hold_for("over_po")
    assert (c.details["po_total"], c.details["billed"], c.details["this_invoice"],
            c.details["over"]) == ("180000.00", "168450.00", "15102.07", "3552.07")
    for text in ("$180,000.00", "$168,450.00 in the bill history", "$0.00 earlier in this run",
                 "$15,102.07", "over the PO by $3,552.07", "$500.00 tolerance"):
        assert text in c.reason
    assert r.summary.primary_route == route(config, "over_po")
    assert r.summary.confidence == "high"


@pytest.mark.snapshot
def test_0004_new_vendor_and_bill_to(run, config) -> None:
    r = run("0004")
    assert "Brightline Landscape Design LLC" in r.hold_for("new_vendor").reason
    other = r.hold_for("other")
    assert "'Hillpointe Development' is not a Hillpointe legal entity" in other.reason
    # Category unknown (vendor unknown): no PO is not NOPO here (ASSUMPTIONS #81).
    assert set(other.details["issues"]) == {"no_reference", "project_unconfirmed", "bill_to_invalid"}
    assert r.summary.primary_key == "new_vendor"
    assert r.summary.primary_route == route(config, "new_vendor") == "Vendor Master team"
    assert r.summary.codes == ["NEWVEND", "OTHER"]
    assert r.summary.routes == [route(config, "new_vendor"), route(config, "other")]


@pytest.mark.snapshot
def test_0006_bank_change(run, config) -> None:
    r = run("0006")
    c = r.hold_for("bank_change")
    for text in ("asks to change payment instructions", "9 Commerce Ct", "1450 Fairview Rd",
                 "(864) 555-0199", "ending 9930", "ending 2215",
                 "calling the phone number on file (864) 555-0171", "never use contact details"):
        assert text in c.reason
    assert "accounts@sterling-grounds-pay.example" not in c.reason  # email never compared
    assert r.summary.primary_route == route(config, "bank_change") == "Treasury"
    assert r.check(rl.SERVICE_FEE).passed  # the fee itself is right


def test_0009_unapproved_change_order_and_lien(run, config) -> None:
    r = run("0009")
    lines = r.check(rl.CHANGE_ORDER_LINES)
    assert lines.exception_key == "unapproved_change_order"
    assert "CO2" in lines.reason and "Pending, not executed" in lines.reason
    assert "return it to the subcontractor" in lines.reason
    total = r.check(rl.CONTRACT_SUM)
    assert total.exception_key == "unapproved_change_order"
    assert "$924,900.00" in total.reason and "$906,500.00" in total.reason
    assert "$40,900.00" in total.reason and "$22,500.00" in total.reason
    assert r.check(rl.LIEN_WAIVER).exception_key == "lien_waiver_missing"
    assert r.summary.primary_route == route(config, "unapproved_change_order")
    assert r.summary.primary_route.startswith("Project Manager")
    assert r.check(rl.PAY_APP_HISTORY).passed  # $460,800 = four earlier bills
    assert r.check(rl.PAY_APP_HISTORY).details["earlier_bills"] == "460800.00"


def test_0012_no_po_with_suggestion(run, config) -> None:
    r = run("0012")
    c = r.hold_for("no_po")
    assert "PO241088-022" in c.reason and "not coded to it until confirmed" in c.reason
    assert c.details["likely_purchase_doc"] == "PO241088-022"
    assert c.details["category"] == "construction"  # likely, from the vendor's POs
    assert r.summary.primary_route == route(config, "no_po") == "Project Manager"
    assert r.summary.confidence == "medium"
    assert "PO241088-022" in r.summary.confidence_reason


def test_0013_lien_to_follow_and_expired_coi(run, config) -> None:
    r = run("0013")
    lien = r.hold_for("lien_waiver_missing")
    assert "no lien waiver is attached" in lien.reason and "to follow" in lien.reason
    coi = r.hold_for("coi_expired")
    assert "09/15/2026" in coi.reason and "09/29/2026" in coi.reason
    assert coi.details == {"coi_expiration": "2026-09-15", "bill_date": "2026-09-29"}
    assert r.summary.primary_route == route(config, "lien_waiver_missing")


def test_0014_bill_to_correction_is_info_only(run) -> None:
    r = run("0014")
    assert r.holds == []
    (note,) = r.failed
    assert (note.check, note.severity, note.exception_key) == (rl.BILL_TO_CORRECTION, "INFO", None)
    assert "Hillpointe, LLC (HLLC)" in note.reason and "posted to HPC per purchase order PO241088-031" in note.reason
    assert r.summary.info == [note.reason] and not r.summary.held


@pytest.mark.parametrize("name", ["0003", "0019"])
def test_gulfline_pay_app_passes(run, name: str) -> None:
    r = run(name)
    assert r.failed == []
    history = r.check(rl.PAY_APP_HISTORY)
    assert history.details["earlier_bills"] == "183600.00"
    assert "GCP-0301 $86,400.00 + GCP-0302 $97,200.00" in history.reason
    assert "$133,650.00" in r.check(rl.LIEN_WAIVER).reason
    assert "03/31/2027" in r.check(rl.INSURANCE).reason


def test_0003_not_held_for_its_printed_email(run) -> None:
    """ASSUMPTIONS #27: the vendor master has no email, so an email is not a change."""
    r = run("0003")
    assert r.invoice.vendor.email == "ar@gulflineconcrete.example"
    c = r.check(rl.PAYMENT_DETAILS)
    assert c.passed and "email is not compared" in c.reason


def test_0011_credit_finds_its_original(run) -> None:
    r = run("0011")
    assert "PBS-603977" in r.check(rl.CREDIT_ORIGINAL).reason
    assert r.check(rl.OVER_PO).passed


# ===========================================================================
# Part 2: each check, pass and fail
# ===========================================================================

# --- prior billings ----------------------------------------------------------


def test_history_billings(ref: ReferenceData, history: HistoryBillings) -> None:
    assert history.billed_against("po2410315-008 ") == Decimal("168450.00")
    assert [b.bill_no for b in history.bills_for("V1001", "SC2410315-03")] == ["GCP-0301", "GCP-0302"]
    assert len(history.bills_for("V1001")) == 2
    assert history.billed_against("PO-NOPE") == Decimal(0)
    assert {b.source for b in history.bills} == {"history"}
    assert from_history(ref.history[0]).amount == ref.history[0].bill_total


def test_from_invoice_and_plus(run, history: HistoryBillings) -> None:
    r = run("0011")
    credit = from_invoice(r.invoice, r.match)
    assert (credit.source, credit.vendor_id, credit.doc_no, credit.amount) == (
        "run", "V1004", "PO2410315-008", Decimal("-2160.00"))
    more = history.plus(credit)
    assert more.billed_against("PO2410315-008") == Decimal("166290.00")
    assert history.billed_against("PO2410315-008") == Decimal("168450.00")  # unchanged


@pytest.mark.snapshot
def test_from_invoice_needs_a_vendor(run) -> None:
    r = run("0004")
    with pytest.raises(ValueError, match="needs a vendor"):
        from_invoice(r.invoice, r.match)


# --- over PO -------------------------------------------------------------------


@pytest.mark.snapshot
def test_over_po_counts_bills_entered_earlier_in_the_run(run, history) -> None:
    credit_run = run("0011")
    prior = history.plus(from_invoice(credit_run.invoice, credit_run.match))
    c = run("0001", prior=prior).hold_for("over_po")
    assert c.details["over"] == "1392.07"
    assert "-$2,160.00 earlier in this run" in c.reason
    assert "over the PO by $1,392.07" in c.reason


def _run_bill(amount: str, doc_no: str = "PO2410315-008", vendor: str = "V1004") -> PriorBill:
    return PriorBill(source="run", vendor_id=vendor, bill_no="X-1", doc_no=doc_no,
                     amount=Decimal(amount))


@pytest.mark.snapshot
@pytest.mark.parametrize("adjust, held", [("-3052.07", False), ("-3052.06", True)])
def test_exactly_the_tolerance_over_is_not_held(run, history, adjust: str, held: bool) -> None:
    """ASSUMPTIONS #1: "more than $500" means strictly greater; $500.00 over passes."""
    c = run("0001", prior=history.plus(_run_bill(adjust))).check(rl.OVER_PO)
    assert c.details["over"] == ("500.00" if not held else "500.01")
    assert c.passed is not held
    if not held:
        assert "within the $500.00 tolerance" in c.reason


def test_over_po_tolerance_is_config(run, config) -> None:
    assert run("0001", config=with_rules(config, "po_matching.over_po_tolerance",
                                         "5000.00")).check(rl.OVER_PO).passed


def test_credit_memo_is_never_over_po(run, history) -> None:
    prior = history.plus(_run_bill("50000.00"))  # the PO is already far over
    r = run("0011", prior=prior)
    assert r.check(rl.OVER_PO).passed
    assert "credit memos never exceed the PO" in r.check(rl.OVER_PO).reason
    assert run("0001", prior=prior).hold_for("over_po")  # an invoice would be held


def test_over_po_only_for_purchase_orders(run) -> None:
    assert run("0003").check(rl.OVER_PO).reason.startswith("not applicable")
    assert run("0006").check(rl.OVER_PO).reason.startswith("not applicable")


def test_over_po_holds_when_the_total_is_unknown(run) -> None:
    c = run(edit(inv("0001"), total=None)).check(rl.OVER_PO)
    assert c.exception_key == "other" and "total not read" in c.reason


# --- payment details ---------------------------------------------------------


def test_address_and_phone_normalizing(config: Config) -> None:
    assert rl.same_address("LedgerLoop Software Inc, 88 Market Street, Ste. 400, Austin TX 78701",
                           "88 Market St, Suite 400, Austin, TX 78701",
                           ["LedgerLoop Software Inc"], config)
    assert rl.same_address("P.O. Box 9183, Columbia, SC 29290", "PO Box 9183, Columbia, SC 29290",
                           [], config)
    assert rl.same_address("Pinecrest Building Supply, PO Box 9183, Columbia, SC 29290",
                           "PO Box 9183, Columbia, SC 29290", ["Pinecrest Building Supply Co"],
                           config)  # name printed without its legal suffix
    assert not rl.same_address("PO Box 9184, Columbia, SC 29290", "PO Box 9183, Columbia, SC 29290",
                               [], config)
    assert rl.same_phone("+1 803-555-0190", "(803) 555-0190", "1")
    assert not rl.same_phone("+1 803-555-0190", "(803) 555-0190", None)
    assert not rl.same_phone("(803) 555-0191", "(803) 555-0190", "1")


def test_reformatted_details_are_not_a_change(run) -> None:
    changed = edit(inv("0001"), vendor__phone="803.555.0190",
                   vendor__remit_to="PINECREST BUILDING SUPPLY CO., P.O. Box 9183, Columbia, SC 29290",
                   vendor__email="someone@else.example")
    assert run(changed).check(rl.PAYMENT_DETAILS).passed


@pytest.mark.parametrize("field, value, text", [
    ("vendor__phone", "(803) 555-0999", "phone (803) 555-0999 differs"),
    ("vendor__remit_to", "Pinecrest Building Supply Co, 12 Lake Dr, Columbia, SC 29201",
     "remit-to 'Pinecrest Building Supply Co, 12 Lake Dr"),
    ("vendor__bank_account_last4", "1234", "ending 1234 differs from the vendor master ending 7752"),
    ("payment_instruction_change", "true", "asks to change payment instructions"),
])
def test_each_payment_detail_holds(run, field: str, value: str, text: str) -> None:
    c = run(edit(inv("0001"), **{field: value})).hold_for("bank_change")
    assert text in c.reason and "(803) 555-0190" in c.reason  # verify on the number on file


def test_remit_on_file_compares_the_letterhead(run) -> None:
    """0003 prints "Remit to address on file": its letterhead address is compared."""
    c = run(edit(inv("0003"), vendor__address="1 New Rd, Columbia, SC 29201")).hold_for("bank_change")
    assert "vendor address (no remit-to address printed) '1 New Rd" in c.reason


def test_unknown_bank_last4_holds(run, ref) -> None:
    c = run("0001", ref=with_vendor(ref, "V1004", bank_last4=None)).hold_for("bank_change")
    assert "bank details on file unreadable" in c.reason and "Treasury to verify" in c.reason


def test_only_configured_fields_are_compared(run, config) -> None:
    only_request = with_rules(config, "bank_change.compare", [])
    c = run("0006", config=only_request).hold_for("bank_change")
    assert "asks to change payment instructions" in c.reason
    assert "differs" not in c.reason and set(c.details) == {"vendor_id"}
    assert run(edit(inv("0001"), vendor__phone="(803) 555-0999"),
               config=only_request).check(rl.PAYMENT_DETAILS).passed


# --- change orders -----------------------------------------------------------


def _co_ctx(run, **co2: Any) -> rl.CheckContext:
    """0009's context with change order CO2 (and the revised contract) changed."""
    ctx = run("0009").ctx
    doc = ctx.purchase_doc
    cos = [co.model_copy(update=co2) if co.co_id == "CO2" else co for co in doc.change_orders]
    executed = sum((co.amount for co in cos if co.executed), Decimal(0))
    doc = doc.model_copy(update={"change_orders": cos,
                                 "revised_contract": doc.original_contract + executed})
    return replace(ctx, purchase_doc=doc)


def test_executed_change_order_passes(run) -> None:
    ctx = _co_ctx(run, executed=True, status="Executed")
    assert rl.check_change_order_lines(ctx).passed
    assert "CO2" in rl.check_change_order_lines(ctx).reason
    assert rl.check_contract_sum(ctx).passed  # $884,000 + $22,500 + $18,400 = $924,900


def test_unclear_change_order_status_holds(run) -> None:
    c = rl.check_change_order_lines(_co_ctx(run, executed=None, status="Signed by PM"))
    assert c.exception_key == "unapproved_change_order" and "execution unclear" in c.reason


def test_change_order_not_in_log_is_unappco(run) -> None:
    changed = edit(inv("0009"), pay_app__lines__2__change_order_ref="Change Order 7",
                   pay_app__lines__2__description="Change Order 7: extra blocking")
    r = run(changed)
    c = [h for h in r.holds if h.check == rl.MATCHING]
    assert [h.exception_key for h in c] == ["unapproved_change_order"]
    assert "change order 7" in c[0].reason


def test_change_order_checks_skip_invoices(run) -> None:
    r = run("0001")
    assert r.check(rl.CHANGE_ORDER_LINES).reason == "not applicable: not a pay application"
    assert r.check(rl.CONTRACT_SUM).passed


# --- lien waiver -------------------------------------------------------------


@pytest.mark.parametrize("changes, text", [
    ({"lien_waiver_type": "UNCONDITIONAL WAIVER AND RELEASE ON PROGRESS PAYMENT"},
     "is not a conditional waiver"),
    ({"lien_waiver_amount": "100000.00"},
     "waiver amount $100,000.00 is not the current payment due $133,650.00"),
    ({"lien_waiver_through_date": "2026-09-15"}, "before the end of the application period 09/30/2026"),
    ({"lien_waiver_type": None}, "type was not read"),
    ({"lien_waiver_attached": "false"}, "no lien waiver is attached (the document says"),
])
def test_wrong_lien_waiver_holds(run, changes: dict[str, Any], text: str) -> None:
    c = run(edit(inv("0003"), **changes)).hold_for("lien_waiver_missing")
    assert text in c.reason


def test_unknown_lien_waiver_flag_counts_as_required(run, ref, index, config) -> None:
    changed = with_vendor(ref, "V1010", lien_waiver_required=None)
    c = run("0013", ref=changed).hold_for("lien_waiver_missing")
    assert "blank or unreadable in the vendor master, so a waiver is treated as required" in c.reason
    # Unknown in the vendor master alone (contract silent) still requires one.
    r = run("0013", ref=changed)
    ctx = replace(r.ctx, purchase_doc=r.ctx.purchase_doc.model_copy(
        update={"lien_waiver_required": None}))
    assert rl.check_lien_waiver(ctx).exception_key == "lien_waiver_missing"


def test_lien_waiver_not_required(run, ref) -> None:
    r = run("0003", ref=with_vendor(ref, "V1001", lien_waiver_required=False))
    ctx = replace(r.ctx, purchase_doc=r.ctx.purchase_doc.model_copy(
        update={"lien_waiver_required": None}))
    no_waiver = replace(ctx, invoice=edit(ctx.invoice, lien_waiver_attached="false"))
    c = rl.check_lien_waiver(no_waiver)
    assert c.passed and "no lien waiver required" in c.reason


def test_lien_waiver_applies_to_is_config(run, config, ref) -> None:
    assert run("0001").check(rl.LIEN_WAIVER).reason.startswith("not applicable")
    everyone = with_rules(config, "lien_waiver.applies_to", "all")
    required = with_vendor(ref, "V1004", lien_waiver_required=True)
    assert run("0001", config=everyone, ref=required).hold_for("lien_waiver_missing")
    assert run("0011", config=everyone, ref=required).check(rl.LIEN_WAIVER).passed  # credit


# --- insurance -----------------------------------------------------------------


@pytest.mark.snapshot
@pytest.mark.parametrize("changes, text", [
    ({"coi_expiration": None, "coi_note": None}, "blank in the vendor master"),
    ({"coi_expiration": None, "coi_note": "pending"}, "COI date unreadable"),
    ({"coi_expiration": date(2026, 10, 5)}, "expired 10/05/2026, before the bill date 10/06/2026"),
])
def test_coi_holds(run, ref, changes: dict[str, Any], text: str) -> None:
    c = run("0001", ref=with_vendor(ref, "V1004", **changes)).hold_for("coi_expired")
    assert text in c.reason


def test_coi_on_the_bill_date_passes_and_na_passes(run, ref) -> None:
    assert run("0001", ref=with_vendor(ref, "V1004", coi_expiration=date(2026, 10, 6))) \
        .check(rl.INSURANCE).passed
    na = run("0001", ref=with_vendor(ref, "V1004", coi_expiration=None, coi_note="N/A"))
    assert na.check(rl.INSURANCE).passed and "not applicable" in na.check(rl.INSURANCE).reason


@pytest.mark.snapshot
def test_coi_applies_to_pay_applications_only(run, ref, config) -> None:
    expired = with_vendor(ref, "V1004", coi_expiration=date(2026, 1, 1))
    assert run("0001", ref=expired).hold_for("coi_expired")
    pay_apps = with_rules(config, "coi.applies_to", "pay_applications")
    assert run("0001", ref=expired, config=pay_apps).check(rl.INSURANCE).passed
    assert run("0013", config=pay_apps).hold_for("coi_expired")


# --- pay application history -------------------------------------------------


def test_previous_certificates_must_agree(run, history) -> None:
    prior = history.plus(_run_bill("50000.00", "SC2410315-03", "V1001"))
    c = run("0003", prior=prior).hold_for("other")
    assert c.check == rl.PAY_APP_HISTORY
    assert "previous certificates $183,600.00" in c.reason and "$233,600.00" in c.reason


def test_retainage_must_agree(run) -> None:
    r = run("0003")
    ctx = replace(r.ctx, purchase_doc=r.ctx.purchase_doc.model_copy(update={"retainage_pct": Decimal(5)}))
    c = rl.check_pay_app_history(ctx)
    assert c.exception_key == "other" and "retainage 10% differs from SC2410315-03 5%" in c.reason
    unknown = replace(ctx, purchase_doc=ctx.purchase_doc.model_copy(update={"retainage_pct": None}))
    assert "retainage % is not known" in rl.check_pay_app_history(unknown).reason


def test_pay_app_against_a_po_holds(run, index) -> None:
    r = run("0003")
    po = mt.match_invoice(inv("0001"), r.ctx.ref, index, r.config)
    ctx = replace(r.ctx, purchase_doc=rl._usable_doc(po, index)[0])
    c = rl.check_pay_app_history(ctx)
    assert c.exception_key == "other" and "not a subcontract" in c.reason


# --- service agreement fee ---------------------------------------------------


def test_service_fee_mismatch_holds(run, config) -> None:
    c = run(edit(inv("0008"), total="1500.00")).hold_for("other")
    assert c.check == rl.SERVICE_FEE
    assert "$1,500.00 does not match the SA-PGATH-2026 monthly fee $1,475.00" in c.reason
    loose = with_rules(config, "po_matching.service_agreement_fee_tolerance", "25.00")
    assert run(edit(inv("0008"), total="1500.00"), config=loose).check(rl.SERVICE_FEE).passed


def test_service_fee_components_must_match(run) -> None:
    changed = edit(inv("0006"), lines__0__amount="3250.00", lines__1__amount="600.00")
    c = run(changed).check(rl.SERVICE_FEE)
    assert c.exception_key == "other"
    assert "'Grounds maintenance' billed $3,250.00, the agreement fee is $3,150.00" in c.reason


# --- bill date period ----------------------------------------------------------


@pytest.mark.snapshot
def test_future_dated_bill_is_held(run, config) -> None:
    r = run(edit(inv("0005"), invoice_date="2026-11-05"))
    c = r.hold_for("other")
    assert c.check == rl.BILL_DATE_PERIOD and "November 2026, a Future period" in c.reason
    assert r.summary.confidence == "medium" and "future-dated" in r.summary.confidence_reason
    post = with_rules(config, "periods.future_dated_action", "post_to_open")
    p = run(edit(inv("0005"), invoice_date="2026-11-05"), config=post).check(rl.BILL_DATE_PERIOD)
    assert p.passed and "first day of October 2026" in p.reason


def test_bill_date_in_no_period_is_always_held(run, config) -> None:
    post = with_rules(config, "periods.future_dated_action", "post_to_open")
    for cfg in (config, post):
        c = run(edit(inv("0005"), invoice_date="2027-03-01"), config=cfg).hold_for("other")
        assert c.check == rl.BILL_DATE_PERIOD and "in no period on the Periods tab" in c.reason


def test_closed_period_passes(run) -> None:
    c = run("0007").check(rl.BILL_DATE_PERIOD)
    assert c.passed and "September 2026 (Closed)" in c.reason


# --- vendor coding data, credit original --------------------------------------


def test_unknown_terms_hold(run, ref, config) -> None:
    c = run("0001", ref=with_vendor(ref, "V1004", terms=None)).hold_for("other")
    assert c.check == rl.VENDOR_CODING_DATA and "has no Terms in the vendor master" in c.reason
    more = with_rules(config, "vendors.coding_fields", ["terms", "w9_on_file"])
    c = run("0001", ref=with_vendor(ref, "V1004", w9_on_file=None), config=more).hold_for("other")
    assert "W9 on File" in c.reason


def test_credit_original_not_found_is_info(run) -> None:
    r = run(edit(inv("0011"), original_invoice_ref="PBS-999999"))
    c = r.check(rl.CREDIT_ORIGINAL)
    assert (c.severity, c.exception_key) == ("INFO", None) and "original invoice not found" in c.reason
    assert not r.summary.held and r.summary.info == [c.reason]
    assert r.check(rl.CREDIT_ORIGINAL_NUMBER).passed  # a number is printed: not held
    # The number is compared ignoring punctuation and case.
    assert run(edit(inv("0011"), original_invoice_ref="pbs 603977")).check(rl.CREDIT_ORIGINAL).passed


def test_credit_without_original_invoice_number_holds(run) -> None:
    r = run(edit(inv("0011"), original_invoice_ref=None))
    c = r.hold_for("other")
    assert c.check == rl.CREDIT_ORIGINAL_NUMBER
    assert c.reason == "credit memo does not name the original invoice (§9)"
    assert r.summary.held and r.summary.codes == ["OTHER"]
    # Reported once: the lookup check does not add an INFO for the same gap.
    lookup = r.check(rl.CREDIT_ORIGINAL)
    assert lookup.passed and lookup.reason.startswith("not checked")
    assert r.summary.info == []


def test_credit_original_number_only_applies_to_credits(run) -> None:
    c = run("0005").check(rl.CREDIT_ORIGINAL_NUMBER)
    assert c.passed and c.reason.startswith("not applicable")
    c = run("0011").check(rl.CREDIT_ORIGINAL_NUMBER)
    assert c.passed and "PBS-603977" in c.reason


def test_credit_original_entered_earlier_in_the_run(run, history) -> None:
    prior = history.plus(PriorBill(source="run", vendor_id="V1004", bill_no="PBS-605000",
                                   doc_no="PO2410315-008", amount=Decimal("100.00")))
    c = run(edit(inv("0011"), original_invoice_ref="PBS-605000"), prior=prior).check(rl.CREDIT_ORIGINAL)
    assert c.passed and "earlier in this run" in c.reason


# --- extraction issues and document type -----------------------------------


def test_extraction_issue_holds_with_low_confidence(run) -> None:
    issue = ExtractionIssue(kind="arithmetic", message="line amounts sum to 100.00, subtotal 90.00")
    r = run("0005", issues=[issue])
    c = r.hold_for("other")
    assert c.check == rl.EXTRACTION and "subtotal 90.00" in c.reason
    assert r.summary.confidence == "low" and "extraction" in r.summary.confidence_reason
    assert len(r.checks) > 3  # the other checks still run


def test_no_invoice_gives_extraction_result_only(config, ref, index, history) -> None:
    base = extraction("0005")
    failed = base.model_copy(update={"invoice": None, "issues": [
        ExtractionIssue(kind="unreadable", message="no text layer")]})
    checks = rl.run_checks(failed, None, ref, index, history, config)
    assert [(c.check, c.exception_key) for c in checks] == [(rl.EXTRACTION, "other")]


def test_not_a_bill_is_other_and_nothing_else_runs(run, config) -> None:
    r = run(edit(inv("0003"), doc_type="other", document_title="CONDITIONAL LIEN WAIVER"))
    assert [c.check for c in r.checks] == [rl.EXTRACTION, rl.DOCUMENT_TYPE]
    c = r.hold_for("other")
    assert "not a bill or credit" in c.reason and "CONDITIONAL LIEN WAIVER" in c.reason
    assert r.summary.primary_route == route(config, "other")


def test_match_result_is_required_for_a_bill(config, ref, index, history) -> None:
    with pytest.raises(ValueError, match="needs the match result"):
        rl.run_checks(extraction("0005"), None, ref, index, history, config)


# --- matching issues -----------------------------------------------------------


def test_stabilized_without_service_agreement_goes_to_ap_manager(run, config) -> None:
    r = run(edit(inv("0008"), reference_raw=None))
    assert r.match.category is None
    c = r.hold_for("other")
    assert set(c.details["issues"]) == {"no_reference", "project_unconfirmed"}
    assert c.details["category"] == "stabilized" and "SA-PGATH-2026" in c.reason
    assert r.keys == {"other"} and r.summary.primary_route == route(config, "other")
    # The override is config: without it the same document is NOPO.
    plain = with_rules(config, "match_issue_exceptions.by_category.stabilized", {})
    assert run(edit(inv("0008"), reference_raw=None), config=plain).keys == {"no_po"}


def test_corporate_vendor_without_owner_dept_or_gl(run) -> None:
    """Bluewater V1014 is a corporate vendor (its history bill has no project) but has no
    Owner Dept or Default GL: OTHER for AP to assign them, not NOPO."""
    bluewater = edit(inv("0002"), vendor__name="Bluewater Office Products LLC",
                     vendor__address="400 S Orange Ave, Orlando, FL 32801",
                     vendor__remit_to=None, reference_raw=None)
    r = run(bluewater)
    assert r.match.vendor_id == "V1014" and r.match.category is None
    c = r.hold_for("other")
    assert c.details["issues"] == ["project_unconfirmed"]  # no PO is fine for corporate
    assert c.reason.startswith("Corporate vendor with no owner department or default GL on "
                               "file; AP to assign department and GL")
    assert "Owner Dept" in c.reason and "Default GL" in c.reason
    assert r.keys == {"other"}


def test_corporate_invoice_needs_no_po(run) -> None:
    r = run(edit(inv("0002"), reference_raw=None))
    assert "no_reference" in r.match.issue_kinds and r.match.category == "corporate"
    assert r.holds == []


def test_inactive_vendor_without_po(run) -> None:
    r = run(edit(inv("0010"), vendor__name="Ridgeway Equipment Rentals", reference_raw=None))
    assert r.match.issue_kinds[:2] == ["no_reference", "vendor_inactive"]
    assert r.keys == {"no_po", "other"}  # likely construction: addressed to HPC
    assert "Merged into V1002" in r.hold_for("other").reason


def test_fuzzy_vendor_match_is_medium_confidence(run) -> None:
    r = run(edit(inv("0001"), vendor__name="Pinecrest Bldg Supply Co", reference_raw=None))
    assert (r.match.vendor_match_method, r.match.vendor_id) == ("fuzzy", "V1004")
    assert r.summary.confidence == "medium" and "fuzzy" in r.summary.confidence_reason


def test_bill_to_correction_without_a_po_holds(run) -> None:
    r = run(edit(inv("0002"), bill_to_name="Hillpointe Construction, LLC"))
    assert r.match.bill_to_corrected_from == "HPC" and r.match.purchase_doc_no is None
    c = r.check(rl.BILL_TO_CORRECTION)
    assert c.exception_key == "other"
    assert "no PO, subcontract or service agreement identifies the project" in c.reason


def test_bill_to_correction_with_a_service_agreement_is_info(run, config) -> None:
    """A service agreement names the property, like a PO names the project (§2): a
    stabilized invoice addressed to the wrong Hillpointe entity is corrected, not held."""
    r = run(edit(inv("0008"), bill_to_name="Hillpointe Corporate Management, LLC",
                 bill_to_care_of=None))
    assert (r.match.purchase_doc_type, r.match.posting_entity, r.match.bill_to_corrected_from) == (
        "service_agreement", "PGATH", "HCM")
    assert r.holds == []
    (note,) = r.failed
    assert (note.check, note.severity, note.exception_key) == (rl.BILL_TO_CORRECTION, "INFO", None)
    assert "addressed to Hillpointe Corporate Management, LLC (HCM)" in note.reason
    assert "posted to PGATH per service agreement SA-PGATH-2026 (project 310522" in note.reason
    assert note.details["purchase_doc"] == "SA-PGATH-2026"
    assert not r.summary.held and r.summary.info == [note.reason]


def test_unusable_purchase_doc_holds(run, index) -> None:
    r = run("0001")
    entry = next(e for e in index.entries.values() if e.source_file.startswith("PO2410315-008"))
    stale = entry.model_copy(update={"active": False, "inactive_reason": "file removed",
                                     "deactivated_at": entry.indexed_at})
    bad = index.model_copy(update={"entries": {**index.entries, entry.source_file: stale}})
    ctx = rl.build_context(r.extraction, r.match, r.ctx.ref, bad, r.ctx.prior, r.config)
    assert ctx.purchase_doc is None and "file removed" in (ctx.doc_problem or "")
    (c,) = rl.check_match_issues(ctx)
    assert c.exception_key == "other" and "file removed" in c.reason
    assert rl.check_over_po(ctx).reason.startswith("not checked")


# --- summary, logging, structure ------------------------------------------------


def test_summary_route_priority_is_config(run, config) -> None:
    r = run("0013")
    assert r.summary.codes == ["LIEN", "COI"]
    order = list(config.rules.route_priority)
    order.remove("coi_expired")
    order.insert(0, "coi_expired")
    s = rl.summarize(r.checks, with_rules(config, "route_priority", order).rules)
    assert s.codes == ["COI", "LIEN"] and s.primary_key == "coi_expired"


@pytest.mark.snapshot
def test_one_log_event_per_document(config, ref, index, history, tmp_path: Path) -> None:
    log = ExecutionLogger(tmp_path / "log.jsonl", "run-1")
    r = extraction("0001")
    m = mt.match_invoice(r.invoice, ref, index, config)
    checks = rl.run_checks(r, m, ref, index, history, config, logger=log)
    (event,) = [json.loads(x) for x in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert (event["step"], event["result"], event["doc_id"]) == (rl.LOG_STEP, "WARN", "APINBOX_0001.pdf")
    assert len(event["details"]["checks"]) == len(checks)
    assert event["details"]["summary"]["codes"] == ["OVERPO"]


def test_exception_keys_in_code_are_config_keys() -> None:
    assert set(rl.EXCEPTION_KEYS_USED) <= set(ExceptionCodes.model_fields)


def test_rules_module_does_not_print() -> None:
    for name in ("rules.py", "prior_billings.py"):
        tree = ast.parse((SRC / "core" / name).read_text(encoding="utf-8"))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "print"]
        assert calls == [], name
