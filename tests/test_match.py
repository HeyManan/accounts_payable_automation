"""Tests for matching (core/match.py).

Part 1 matches the committed extraction fixtures (tests/fixtures/extracted/) against the
real master data and the real contracts folder, indexed into tmp_path. Part 2 changes one
thing at a time (an invoice field, a vendor record, an index entry, a config value) to cover
each issue kind. No test calls the LLM.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ap_automation.config import Config, load_config
from ap_automation.core import match as mt
from ap_automation.core.extract import ExtractionResult
from ap_automation.core.po_index import get_purchase_doc, sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    ExtractedInvoice,
    MatchResult,
    PurchaseDocIndex,
    ReferenceData,
    Vendor,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "extracted"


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


def inv(name: str) -> ExtractedInvoice:
    result = ExtractionResult.model_validate_json(
        (FIXTURES / f"APINBOX_{name}.json").read_text(encoding="utf-8"))
    assert result.invoice is not None
    return result.invoice


def edit(invoice: ExtractedInvoice, **changes: Any) -> ExtractedInvoice:
    """A copy of an invoice with fields changed, validated like an extraction answer."""
    data = invoice.model_dump(mode="json")
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[last] = value
    return ExtractedInvoice.model_validate(data)


@pytest.fixture(scope="module")
def run(config: Config, ref: ReferenceData, index: PurchaseDocIndex):
    def _run(invoice: ExtractedInvoice | str, **kw: Any) -> MatchResult:
        if isinstance(invoice, str):
            invoice = inv(invoice)
        return mt.match_invoice(invoice, kw.get("ref", ref), kw.get("index", index),
                                kw.get("config", config))
    return _run


def lines(result: MatchResult) -> list[int | None]:
    return [lm.purchase_doc_line_no for lm in result.line_matches]


def kinds(result: MatchResult) -> list[str]:
    return result.issue_kinds


# ===========================================================================
# Part 1: the 20 Batch 01 / 02 documents
# ===========================================================================


@pytest.mark.parametrize("name, vendor, doc, project", [
    ("0001", "V1004", "PO2410315-008", "2410315"),
    ("0003", "V1001", "SC2410315-03", "2410315"),
    ("0005", "V1003", "PO2410315-011", "2410315"),
    ("0007", "V1007", "PO241088-031", "241088"),
    ("0009", "V1005", "SC2410315-06", "2410315"),
    ("0010", "V1002", "PO2410315-014", "2410315"),
    ("0011", "V1004", "PO2410315-008", "2410315"),
    ("0013", "V1010", "SC2410315-09", "2410315"),
    ("0014", "V1007", "PO241088-031", "241088"),
    ("0015", "V1002", "PO2410315-014", "2410315"),
    ("0016", "V1003", "PO241088-009", "241088"),
    ("0017", "V1002", "PO2410315-014", "2410315"),
    ("0018", "V1009", "PO241088-022", "241088"),
    ("0019", "V1001", "SC2410315-03", "2410315"),
    ("0020", "V1003", "PO2410315-011", "2410315"),
])
def test_construction_documents(run, name: str, vendor: str, doc: str, project: str) -> None:
    r = run(name)
    assert (r.vendor_id, r.vendor_match_method, r.purchase_doc_no, r.reference_no) == (
        vendor, "purchase_doc", doc, doc)
    assert (r.project_id, r.category, r.system, r.posting_entity, r.department) == (
        project, "construction", "Sage Intacct", "HPC", "OPS")
    assert r.bill_to_valid is True
    assert r.likely_purchase_doc_no is None
    assert kinds(r) == []
    assert r.line_matches and all(lm.purchase_doc_line_no for lm in r.line_matches)


def test_0001_all_lines_to_po_line_1(run) -> None:
    r = run("0001")
    assert lines(r) == [1, 1, 1]
    assert {(lm.cost_code, lm.cost_type) for lm in r.line_matches} == {("06100", "M")}
    assert r.vendor_match_score == Decimal(100)
    assert r.bill_to_entity_id == "HPC" and r.bill_to_corrected_from is None


def test_0002_corporate_order_form(run) -> None:
    r = run("0002")
    assert (r.vendor_id, r.vendor_match_method) == ("V1008", "exact_name")
    assert r.reference_no == "OF-2024-0332" and r.purchase_doc_no is None
    assert (r.project_id, r.category, r.system, r.posting_entity, r.department) == (
        None, "corporate", "Sage Intacct", "HCM", "IT")
    assert (r.bill_to_entity_id, r.bill_to_valid, r.bill_to_corrected_from) == ("HCM", True, None)
    assert r.line_matches == [] and r.likely_purchase_doc_no is None
    assert r.issues == []


@pytest.mark.snapshot
def test_0004_unknown_vendor_no_reference_bad_bill_to(run) -> None:
    r = run("0004")
    assert r.vendor_id is None and r.vendor_match_method == "none"
    assert kinds(r) == ["no_reference", "vendor_not_found", "project_unconfirmed",
                        "bill_to_invalid"]
    by_kind = {i.kind: i.message for i in r.issues}
    assert "Brightline Landscape Design LLC" in by_kind["vendor_not_found"]
    assert "Hillpointe Development" in by_kind["bill_to_invalid"]
    assert r.bill_to_valid is False and r.category is None and r.project_id is None


def test_0006_stabilized_ampersand_and_components(run) -> None:
    r = run("0006")
    assert r.vendor_id == "V1011" and r.vendor_match_score == Decimal(100)  # & == and
    assert r.purchase_doc_no == "SA-PGSIM-2026" and r.purchase_doc_type == "service_agreement"
    assert (r.project_id, r.category, r.system, r.posting_entity, r.department) == (
        "3206040", "stabilized", "Entrata", "PGSIM", None)
    assert lines(r) == [1, 2]  # grounds -> grounds component, pest -> pest component
    assert r.bill_to_entity_id == "PGSIM" and r.bill_to_corrected_from is None
    assert r.issues == []


def test_0008_service_agreement_without_components(run) -> None:
    r = run("0008")
    assert (r.vendor_id, r.purchase_doc_no) == ("V1012", "SA-PGATH-2026")
    assert (r.category, r.system, r.posting_entity) == ("stabilized", "Entrata", "PGATH")
    (lm,) = r.line_matches
    assert lm.purchase_doc_line_no is None and "whole invoice" in lm.basis
    assert r.issues == []


def test_0009_change_order_line_linked_to_co2(run) -> None:
    r = run("0009")
    assert [lm.change_order_id for lm in r.line_matches] == [None, None, "CO2"]
    assert lines(r) == [1, 1, 1]
    assert r.issues == []  # whether CO2 is executed is Task 7's check


@pytest.mark.parametrize("name, expected", [("0010", [1, 1, 2, 2]), ("0017", [1, 1, 2, 2]),
                                            ("0015", [1, 1])])
def test_ridgeway_multi_line_po(run, name: str, expected: list[int]) -> None:
    r = run(name)
    assert lines(r) == expected
    codes = {1: ("06100", "E"), 2: ("09250", "E")}
    assert [(lm.cost_code, lm.cost_type) for lm in r.line_matches] == [codes[n] for n in expected]
    assert "telehandler" in r.line_matches[1].basis  # delivery follows its machine


def test_0011_credit_memo(run) -> None:
    r = run("0011")
    assert (r.vendor_id, r.purchase_doc_no, lines(r)) == ("V1004", "PO2410315-008", [1])


def test_0012_no_reference_project_unconfirmed_with_suggestion(run) -> None:
    r = run("0012")
    assert (r.vendor_id, r.purchase_doc_no, r.reference_no) == ("V1009", None, None)
    assert kinds(r) == ["no_reference", "project_unconfirmed"]
    assert "Hillpointe jobsite" in r.issues[1].message
    assert (r.project_id, r.category, r.posting_entity) == (None, None, None)
    assert r.likely_purchase_doc_no == "PO241088-022"  # $38.40/ton, not PO2410315-019 at $41.10
    assert "38.40" in r.likely_purchase_doc_reason and "PO2410315-019" in r.likely_purchase_doc_reason
    assert r.line_matches == []  # the suggestion is never used for lines or coding


def test_0014_bill_to_corrected_from_hillpointe_llc(run) -> None:
    r = run("0014")
    assert (r.bill_to_entity_id, r.bill_to_valid, r.bill_to_corrected_from) == ("HLLC", True, "HLLC")
    assert r.posting_entity == "HPC" and r.issues == []


def test_0019_matches_like_0003(run) -> None:
    assert run("0019").model_dump() == run("0003").model_dump()


def test_result_round_trips_json(run) -> None:
    for name in ("0006", "0009", "0012"):
        r = run(name)
        assert MatchResult.model_validate_json(r.model_dump_json()) == r


def test_one_log_event_per_document(config, ref, index, tmp_path: Path) -> None:
    log = ExecutionLogger(tmp_path / "log.jsonl", "run-1")
    results = mt.match_all([inv("0001"), inv("0004")], ref, index, config, log)
    events = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert [(e["doc_id"], e["step"], e["result"]) for e in events] == [
        ("APINBOX_0001.pdf", mt.LOG_STEP, "OK"), ("APINBOX_0004.pdf", mt.LOG_STEP, "WARN")]
    assert events[1]["details"]["issue_kinds"] == results[1].issue_kinds
    assert MatchResult.model_validate(events[0]["details"]["match"]) == results[0]


# ===========================================================================
# Part 2: one change at a time
# ===========================================================================

# Reference ------------------------------------------------------------------


def _deactivated(index: PurchaseDocIndex, doc_no: str, reason: str) -> PurchaseDocIndex:
    entry = get_purchase_doc(index, doc_no)
    assert entry is not None and entry.active
    stale = entry.model_validate({
        **entry.model_dump(), "active": False, "inactive_reason": reason,
        "deactivated_at": datetime(2026, 11, 1, tzinfo=timezone.utc)})
    return index.model_copy(update={"entries": {**index.entries, entry.source_file: stale}})


def test_inactive_po_entry_is_an_issue_with_its_reason(run, index) -> None:
    stale = _deactivated(index, "PO2410315-008", "file removed from the contracts folder")
    r = run("0001", index=stale)
    assert r.purchase_doc_no is None and r.reference_no == "PO2410315-008"
    assert kinds(r)[0] == "reference_inactive"
    assert "file removed from the contracts folder" in r.issues[0].message
    # nothing from the inactive document is used
    assert r.project_id is None and r.line_matches == []
    assert r.vendor_id == "V1004" and r.vendor_match_method == "exact_name"  # from the name


def test_unknown_reference_number(run) -> None:
    r = run(edit(inv("0001"), reference_raw="PO2410315-999"))
    assert kinds(r)[0] == "reference_not_found" and "PO2410315-999" in r.issues[0].message
    assert r.reference_no == "PO2410315-999" and r.purchase_doc_no is None


@pytest.mark.parametrize("raw", ["PO 2410315-008", "Customer PO: po2410315-008", "PO2410315 - 008"])
def test_reference_number_formats(run, raw: str) -> None:
    r = run(edit(inv("0001"), reference_raw=raw))
    assert r.purchase_doc_no == "PO2410315-008" and r.issues == []


def test_two_purchase_doc_numbers_are_ambiguous(run) -> None:
    r = run(edit(inv("0001"), reference_raw="PO2410315-008 / PO2410315-011"))
    assert kinds(r)[0] == "reference_ambiguous" and r.purchase_doc_no is None


def test_non_indexed_reference_needs_a_po_unless_corporate(run, config) -> None:
    r = run(edit(inv("0012"), reference_raw="Quote Q-5521"))
    assert r.reference_no == "Q-5521"
    assert kinds(r) == ["project_unconfirmed", "reference_not_purchase_doc"]
    # Rule change: corporate invoices must now also bill against a purchase document.
    cats = config.rules.categories
    strict = config.model_copy(update={"rules": config.rules.model_copy(update={
        "categories": cats.model_copy(update={
            "corporate": cats.corporate.model_copy(update={"requires_purchase_doc": True})})})})
    r = run("0002", config=strict)
    assert kinds(r) == ["reference_not_purchase_doc"] and "corporate" in r.issues[0].message


def test_corporate_without_reference(run) -> None:
    r = run(edit(inv("0002"), reference_raw=None))
    assert kinds(r) == ["no_reference"] and r.category == "corporate"


# Vendor ---------------------------------------------------------------------


def _with_vendor(ref: ReferenceData, **fields: Any) -> ReferenceData:
    base = ref.vendors["V1009"].model_dump()
    v = Vendor.model_validate({**base, **fields})
    return ref.model_copy(update={"vendors": {**ref.vendors, v.vendor_id: v}})


def test_ambiguous_vendor_fuzzy(run, ref) -> None:
    twin = _with_vendor(ref, vendor_id="V1099", name="Harbor Pointe Aggregates LLC")
    r = run(edit(inv("0012"), vendor__name="Harbor Point Aggregate Co"), ref=twin)
    assert r.vendor_id is None and kinds(r)[1] == "vendor_ambiguous"
    assert "V1009" in r.issues[1].message and "V1099" in r.issues[1].message


def test_ambiguous_vendor_exact(run, ref) -> None:
    twin = _with_vendor(ref, vendor_id="V1099", name="Harbor Point Aggregates Inc")
    r = run("0012", ref=twin)
    assert r.vendor_id is None and kinds(r)[1] == "vendor_ambiguous"


def test_fuzzy_vendor_match(run) -> None:
    r = run(edit(inv("0012"), vendor__name="Harbor Point Agregates"))
    assert (r.vendor_id, r.vendor_match_method) == ("V1009", "fuzzy")
    assert Decimal(90) <= r.vendor_match_score < Decimal(100)


def test_inactive_only_vendor_match(run) -> None:
    r = run(edit(inv("0012"), vendor__name="Ridgeway Equipment Rentals"))
    assert r.vendor_id is None and r.vendor_match_method == "none"
    assert kinds(r)[1] == "vendor_inactive"
    message = r.issues[1].message
    assert "V1092" in message and "Merged into V1002" in message
    assert r.likely_purchase_doc_no is None  # no vendor, no suggestion


def test_vendor_differs_from_po_vendor(run) -> None:
    r = run(edit(inv("0001"), vendor__name="Copperline Plumbing Supply Inc"))
    assert kinds(r) == ["vendor_mismatch"]
    assert "V1004" in r.issues[0].message and "V1007" in r.issues[0].message
    assert r.vendor_id == "V1004"  # the purchase document is the main signal


def test_vendor_name_unlike_po_vendor(run) -> None:
    r = run(edit(inv("0001"), vendor__name="Acme Lumber Yard"))
    assert kinds(r) == ["vendor_unconfirmed"]


def test_po_vendor_confirmed_by_close_name(run) -> None:
    r = run(edit(inv("0010"), vendor__name="Ridgeway Equipment Rentals"))  # V1092's old name
    assert (r.vendor_id, r.issues) == ("V1002", [])


def test_inactive_record_with_same_name_is_not_used(run, ref) -> None:
    dup = _with_vendor(ref, vendor_id="V1098", name="Harbor Point Aggregates", status="Inactive")
    r = run("0012", ref=dup)
    assert r.vendor_id == "V1009" and "V1098" in r.vendor_match_note


# Project and category --------------------------------------------------------


def test_project_system_conflict(run, ref) -> None:
    project = ref.projects["2410315"].model_copy(update={"ap_system": "Entrata"})
    changed = ref.model_copy(update={"projects": {**ref.projects, "2410315": project}})
    r = run("0001", ref=changed)
    assert kinds(r) == ["project_system_conflict"]
    assert r.project_id == "2410315" and r.category is None and r.posting_entity is None


def test_corporate_needs_every_vendor_field(run, ref) -> None:
    vendor = ref.vendors["V1008"].model_copy(update={"default_gl": None})
    changed = ref.model_copy(update={"vendors": {**ref.vendors, "V1008": vendor}})
    r = run("0002", ref=changed)
    assert r.category is None
    assert kinds(r) == ["project_unconfirmed", "reference_not_purchase_doc"]
    assert "Default GL" in r.issues[0].message


# Bill-to -----------------------------------------------------------------------


def test_bill_to_valid_through_care_of(run) -> None:
    r = run(edit(inv("0006"), bill_to_name="Pointe Grand Downtown"))
    assert (r.bill_to_entity_id, r.bill_to_valid, r.bill_to_corrected_from) == ("HPM", True, "HPM")


def test_bill_to_care_of_inside_the_name(run) -> None:
    r = run(edit(inv("0006"), bill_to_care_of=None,
                 bill_to_name="Pointe Grand Simpsonville c/o Hillpointe Property Management, LLC"))
    assert (r.bill_to_entity_id, r.bill_to_valid) == ("PGSIM", True)


def test_bill_to_missing(run) -> None:
    r = run(edit(inv("0001"), bill_to_name=None))
    assert kinds(r) == ["bill_to_missing"] and r.bill_to_valid is None


# Lines -------------------------------------------------------------------------


@pytest.mark.parametrize("description", ["Delivery and pickup", "Fuel surcharge", None])
def test_ambiguous_po_line_is_unmapped(run, description: str | None) -> None:
    r = run(edit(inv("0010"), lines__1__description=description))
    assert lines(r) == [1, None, 2, 2]
    assert kinds(r) == ["line_unmapped"] and "invoice line 2" in r.issues[0].message


def test_line_word_variants_still_map(run) -> None:
    r = run(edit(inv("0010"), lines__3__description="Scissor lifts pickup and delivery"))
    assert lines(r) == [1, 1, 2, 2]


def test_change_order_not_in_log(run) -> None:
    r = run(edit(inv("0009"), pay_app__lines__2__change_order_ref="Change Order 7",
                 pay_app__lines__2__description="Change Order 7: extra blocking"))
    assert kinds(r) == ["change_order_not_in_log"]
    assert "CO1, CO2" in r.issues[0].message
    assert r.line_matches[2].change_order_id is None


def test_change_order_named_only_in_the_description(run) -> None:
    r = run(edit(inv("0009"), pay_app__lines__2__change_order_ref=None))
    assert r.line_matches[2].change_order_id == "CO2"


# Likely purchase document -----------------------------------------------------


def test_no_suggestion_without_a_clear_winner(run) -> None:
    r = run(edit(inv("0012"), lines__0__rate="39.00"))  # neither PO's rate
    assert r.likely_purchase_doc_no is None and r.likely_purchase_doc_reason is None


def test_project_text_counts_for_the_suggestion(run) -> None:
    r = run(edit(inv("0012"), lines__0__rate="39.00",
                 ship_to="Pointe Grand Columbia, Columbia, SC"))
    assert r.likely_purchase_doc_no == "PO2410315-019"
    assert "Pointe Grand Columbia" in r.likely_purchase_doc_reason


# Names -------------------------------------------------------------------------


@pytest.mark.parametrize("a, b", [
    ("Sterling Grounds & Pest LLC", "Sterling Grounds and Pest, LLC"),
    ("Hillpointe, LLC", "HILLPOINTE"),
    ("Tri-County Drywall, Inc.", "Tri County Drywall"),
    ("Acme L.L.C.", "Acme"),
])
def test_name_key_equal(config, a: str, b: str) -> None:
    m, eq = config.settings.matching, config.settings.inputs.name_equivalents
    assert mt.name_key(a, m, eq) == mt.name_key(b, m, eq)


def test_name_key_keeps_a_lone_suffix(config) -> None:
    m, eq = config.settings.matching, config.settings.inputs.name_equivalents
    assert mt.name_key("Company", m, eq) == "company"


def test_pay_app_without_reference_gets_a_suggestion(run) -> None:
    r = run(edit(inv("0013"), reference_raw=None))  # ship-to "Pointe Grand Columbia"
    assert kinds(r) == ["no_reference", "project_unconfirmed"]
    assert r.likely_purchase_doc_no == "SC2410315-09"
    assert "Pointe Grand Columbia" in r.likely_purchase_doc_reason
    assert r.line_matches == [] and r.project_id is None
    # Without the project text, the scope fit alone is below min_score: no suggestion.
    r = run(edit(inv("0013"), reference_raw=None, ship_to="Hillpointe jobsite"))
    assert r.likely_purchase_doc_no is None
