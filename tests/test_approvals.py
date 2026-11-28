"""Tests for the approval matrix (core/approvals.py, Policy §13). No test calls the LLM.

Matches come from the committed extraction fixtures; the amounts compared with the
thresholds are passed explicitly so each boundary can be tested.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ap_automation.config import Config, load_config
from ap_automation.core import approvals as ap
from ap_automation.core import match as mt
from ap_automation.core.po_index import sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.models import MatchResult, PurchaseDocIndex, ReferenceData
from tests.test_rules import RULES, SETTINGS, edit, inv, with_rules

D = Decimal
PM_COLUMBIA = "Project Manager, Pointe Grand Columbia"
CM_ATHENS = "Community Manager, Pointe Grand Athens"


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


def approvers(name: str, ref, index, config, gross: str, total: str | None = None,
              **edits) -> list[str]:
    invoice = edit(inv(name), **edits) if edits else inv(name)
    match: MatchResult = mt.match_invoice(invoice, ref, index, config)
    basis = ap.ApprovalBasis(gross_work=D(gross), bill_total=D(total or gross))
    return ap.required_approvers(invoice, match, ref, config, basis)


def test_construction_primary_is_the_projects_tab_approver(ref, index, config) -> None:
    assert approvers("0005", ref, index, config, "1240.00") == [PM_COLUMBIA]
    assert approvers("0014", ref, index, config, "8081.71") == [
        "Project Manager, Pointe Grand Kingsland East"]


@pytest.mark.snapshot
@pytest.mark.parametrize("gross, vp", [("100000.00", False), ("100000.01", True)])
def test_vp_construction_only_when_gross_exceeds_threshold(ref, index, config, gross, vp) -> None:
    got = approvers("0003", ref, index, config, gross, "90000.00")
    assert got == ([PM_COLUMBIA, "VP Construction"] if vp else [PM_COLUMBIA])


@pytest.mark.snapshot
def test_pay_app_basis_is_gross_before_retainage(ref, index, config) -> None:
    # gross 105,000 is over 100,000 although the payment due (94,500) is not
    basis = ap.basis_for(edit(inv("0003"), pay_app__total_this_period="105000.00",
                              total="94500.00"))
    assert basis == ap.ApprovalBasis(D("105000.00"), D("94500.00"))
    invoice = inv("0003")
    match = mt.match_invoice(invoice, ref, index, config)
    assert ap.required_approvers(invoice, match, ref, config, basis) == [
        PM_COLUMBIA, "VP Construction"]


def test_invoice_basis_is_the_bill_total_with_tax(ref, index, config) -> None:
    assert ap.basis_for(inv("0010")) == ap.ApprovalBasis(D("7068.60"), D("7068.60"))


@pytest.mark.parametrize("total, rpm", [("5000.00", False), ("5000.01", True)])
def test_regional_property_manager_over_threshold(ref, index, config, total, rpm) -> None:
    got = approvers("0008", ref, index, config, total)
    assert got == ([CM_ATHENS, "Regional Property Manager"] if rpm else [CM_ATHENS])


@pytest.mark.parametrize("total, cfo", [("25000.00", False), ("25000.01", True)])
def test_corporate_department_head_and_cfo(ref, index, config, total, cfo) -> None:
    got = approvers("0002", ref, index, config, total)
    assert got == (["Department head, IT", "CFO"] if cfo else ["Department head, IT"])


def test_credits_go_to_ap_manager_review_only(ref, index, config) -> None:
    assert approvers("0011", ref, index, config, "500000.00") == ["AP Manager review"]


def test_threshold_change_is_picked_up(ref, index, config) -> None:
    changed = with_rules(config, "approvals.construction.additional",
                         [{"title": "VP Construction", "threshold": "1000.00",
                           "basis": "gross_work"}])
    assert approvers("0005", ref, index, changed, "1240.00") == [PM_COLUMBIA, "VP Construction"]


def test_unknown_category_raises(ref, index, config) -> None:
    invoice = inv("0012")
    match = mt.match_invoice(invoice, ref, index, config)
    with pytest.raises(ap.ApprovalError, match="category is not known"):
        ap.required_approvers(invoice, match, ref, config)


def test_department_not_on_the_tab_raises(ref, index, config) -> None:
    invoice = inv("0002")
    match = mt.match_invoice(invoice, ref, index, config).model_copy(update={"department": "ZZ"})
    with pytest.raises(ap.ApprovalError, match="department ZZ is not on the"):
        ap.required_approvers(invoice, match, ref, config)


def test_project_without_approver_raises(ref, index, config) -> None:
    invoice = inv("0008")
    match = mt.match_invoice(invoice, ref, index, config)
    p = ref.projects["310522"].model_copy(update={"approver": None})
    ref2 = ref.model_copy(update={"projects": {**ref.projects, "310522": p}})
    with pytest.raises(ap.ApprovalError, match="has no Approver"):
        ap.required_approvers(invoice, match, ref2, config)


# ---------------------------------------------------------------------------
# The basis of each additional approver (Task 10 approvals.csv)
# ---------------------------------------------------------------------------


def basis_notes(name: str, ref, index, config, gross: str, total: str | None = None) -> list[str]:
    invoice = inv(name)
    match = mt.match_invoice(invoice, ref, index, config)
    basis = ap.ApprovalBasis(gross_work=D(gross), bill_total=D(total or gross))
    return ap.approval_basis(invoice, match, config, basis)


@pytest.mark.snapshot
def test_basis_names_the_amount_and_the_threshold(ref, index, config) -> None:
    assert basis_notes("0003", ref, index, config, "148500.00", "133650.00") == [
        "VP Construction: gross work $148,500.00 exceeds $100,000.00"]


def test_no_basis_without_an_additional_approver(ref, index, config) -> None:
    assert basis_notes("0003", ref, index, config, "100000.00") == []
    assert basis_notes("0011", ref, index, config, "-2160.00") == []


def test_basis_uses_the_bill_total_where_configured(ref, index, config) -> None:
    assert basis_notes("0008", ref, index, config, "5000.01") == [
        "Regional Property Manager: bill total $5,000.01 exceeds $5,000.00"]


@pytest.mark.snapshot
def test_basis_text_is_config(ref, index, config) -> None:
    changed = config.model_copy(update={"settings": config.settings.model_copy(update={
        "coding": config.settings.coding.model_copy(update={
            "approval_basis_format": "{basis} of {amount} > {threshold} needs {title}"})})})
    assert basis_notes("0003", ref, index, changed, "148500.00") == [
        "gross work of $148,500.00 > $100,000.00 needs VP Construction"]
