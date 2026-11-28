"""Tests for the duplicate check and the real prior billings (core/dedupe.py).

Part 1 plays the runs end to end on the committed extraction fixtures, with a ledger in
tmp_path: run 1 (Batch 01, empty ledger), its entries appended to the ledger, a rerun of
Batch 01, then Batch 02. Each document is matched, checked (Task 7, with PriorDocuments as
the prior billings) and checked for duplicates, the way the pipeline (Task 11) will. Part 2
covers each rule on its own. No test calls the LLM.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest

from ap_automation.config import Config, ConfigError, load_config
from ap_automation.core import dedupe as dd
from ap_automation.core import match as mt
from ap_automation.core import rules as rl
from ap_automation.core.extract import ExtractionResult
from ap_automation.core.ledger import append_records, load_ledger, make_record
from ap_automation.core.po_index import sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    CheckResult,
    HistoryBill,
    Ledger,
    LedgerRecord,
    MatchResult,
    PurchaseDocIndex,
    ReferenceData,
)
from tests.test_rules import RULES, SETTINGS, edit, extraction, with_rules

T0 = datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc)
BATCH_01 = [f"{n:04d}" for n in range(1, 16)]
BATCH_02 = [f"{n:04d}" for n in range(16, 21)]
ENTERED_RUN_1 = ["0002", "0003", "0005", "0008", "0010", "0011", "0014"]
HELD_RUN_1 = ["0001", "0004", "0006", "0009", "0012", "0013"]
DUP_RUN_1 = ["0007", "0015"]
# Task 7 holds of the held documents (unchanged on the rerun: they are checked again).
TASK_7_HOLDS = {
    "0001": {"over_po"},
    "0004": {"new_vendor", "other"},
    "0006": {"bank_change"},
    "0009": {"unapproved_change_order", "lien_waiver_missing"},
    "0012": {"no_po"},
    "0013": {"lien_waiver_missing", "coi_expired"},
}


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


def code(config: Config, key: str) -> str:
    return getattr(config.rules.exception_codes, key).code


# ===========================================================================
# Part 1: run 1, the rerun of Batch 01, Batch 02
# ===========================================================================


@dataclass
class Outcome:
    name: str
    extraction: ExtractionResult
    match: MatchResult | None
    dup: CheckResult
    checks: list[CheckResult]
    summary: rl.CheckSummary
    record: LedgerRecord

    @property
    def keys(self) -> set[str]:
        return set(self.summary.exception_keys)


def process(names: list[str], run_id: str, prior: dd.PriorDocuments, ref, index, config,
            logger: ExecutionLogger | None = None) -> tuple[dict[str, Outcome], dd.PriorDocuments]:
    """What the pipeline does per document: match, Task 7 checks, duplicate check, decide,
    then add the record to the in-run list before the next document."""
    out: dict[str, Outcome] = {}
    for name in names:
        e = extraction(name)
        m = mt.match_invoice(e.invoice, ref, index, config) if e.invoice else None
        dup = dd.check_duplicate(e, m, prior, config, logger)
        checks = [*rl.run_checks(e, m, ref, index, prior.for_document(e.invoice, m), config), dup]
        summary = rl.summarize(checks, config.rules)
        status = "HELD" if summary.held else "ENTERED"
        rec = make_record(e, m, status, summary.exception_keys, run_id=run_id,
                          supdoc_id=f"APINBOX_{name}", config=config, recorded_at=T0)
        prior = prior.plus_run(rec)
        out[name] = Outcome(name, e, m, dup, checks, summary, rec)
    return out, prior


@pytest.fixture(scope="module")
def runs(ref, index, config, tmp_path_factory) -> dict[str, Any]:
    state = tmp_path_factory.mktemp("state")
    ledger_path = state / config.settings.outputs.ledger_file
    log_path = state / config.settings.logging.execution_log_file
    run1, prior1 = process(BATCH_01, "R1", dd.PriorDocuments.build(ref, load_ledger(ledger_path),
                                                                   config), ref, index, config)
    append_records(ledger_path, [o.record for o in run1.values()])
    prior = dd.PriorDocuments.build(ref, load_ledger(ledger_path), config)
    logger = ExecutionLogger(log_path, "R2")
    rerun, _ = process(BATCH_01, "R2", prior, ref, index, config, logger)
    run1_only = Ledger(records=[o.record for o in run1.values()])
    batch2, _ = process(BATCH_02, "R3", dd.PriorDocuments.build(ref, run1_only, config),
                        ref, index, config)
    return dict(run1=run1, prior1=prior1, rerun=rerun, batch2=batch2, ledger_path=ledger_path,
                log_path=log_path, prior=prior)


@pytest.mark.snapshot
def test_run_1_statuses(runs) -> None:
    run1 = runs["run1"]
    assert sorted(n for n, o in run1.items() if o.record.status == "ENTERED") == ENTERED_RUN_1
    assert sorted(n for n, o in run1.items() if "duplicate" in o.keys) == DUP_RUN_1
    held = sorted(n for n, o in run1.items() if o.record.status == "HELD")
    assert held == sorted(HELD_RUN_1 + DUP_RUN_1)
    for name in HELD_RUN_1:
        assert run1[name].keys == TASK_7_HOLDS[name]


def test_run_1_0007_duplicate_of_history(runs, config) -> None:
    o = runs["run1"]["0007"]
    assert o.keys == {"duplicate"} and o.dup.exception_key == "duplicate"
    assert "already entered as AP-260922 in Sage Intacct" in o.dup.reason
    assert o.summary.confidence == "high" and o.summary.codes == [code(config, "duplicate")]
    assert o.summary.primary_route == config.rules.exception_codes.duplicate.route


def test_run_1_0015_prefix_ignored(runs) -> None:
    o = runs["run1"]["0015"]
    assert o.dup.details["invoice_key"] == "20417"
    assert "INV-20417 (same invoice number as 20417)" in o.dup.reason
    assert "already entered as AP-260917 in Sage Intacct" in o.dup.reason
    assert o.keys == {"duplicate"}


def test_run_1_same_number_other_vendor_is_not_a_duplicate(runs) -> None:
    o = runs["run1"]["0014"]  # Copperline V1007 55388; history 55388 is Live Oak V1006
    assert o.dup.passed and o.match.vendor_id == "V1007"
    assert o.record.status == "ENTERED"


@pytest.mark.parametrize("name", ["0005", "0008"])
def test_run_1_recurring_same_amount_is_not_a_duplicate(runs, name: str) -> None:
    """Same vendor, same amount as earlier months, a different number (Policy §10)."""
    o = runs["run1"][name]
    assert o.dup.passed and o.record.status == "ENTERED"


@pytest.mark.snapshot
@pytest.mark.parametrize("name", ENTERED_RUN_1)
def test_rerun_entered_documents_are_dup_from_the_ledger(runs, name: str) -> None:
    o = runs["rerun"][name]
    assert o.dup.exception_key == "duplicate" and o.dup.severity == "HOLD"
    assert f"in run R1 from APINBOX_{name}" in o.dup.reason
    assert o.dup.details["found"]["source"] == "ledger"
    # Only DUP: the earlier entry of the same document is not counted against it again.
    assert o.keys == {"duplicate"}


@pytest.mark.parametrize("name", DUP_RUN_1)
def test_rerun_history_duplicates_stay_dup(runs, name: str) -> None:
    o = runs["rerun"][name]
    assert o.keys == {"duplicate"} and o.dup.details["found"]["source"] == "history"


@pytest.mark.snapshot
@pytest.mark.parametrize("name", HELD_RUN_1)
def test_rerun_held_documents_are_checked_again(runs, config, name: str) -> None:
    o = runs["rerun"][name]
    assert "duplicate" not in o.keys
    assert o.keys == TASK_7_HOLDS[name]  # the same holds as in run 1
    assert o.dup.severity == "INFO" and o.dup.exception_key is None
    codes = ", ".join(code(config, k) for k in runs["run1"][name].summary.exception_keys)
    assert f"previously held in run R1 for {codes}" in o.dup.reason
    assert o.dup.reason in o.summary.info


def test_rerun_logs_one_dedupe_event_per_document(runs) -> None:
    events = [json.loads(line) for line in runs["log_path"].read_text().splitlines()]
    dedupe = [e for e in events if e["step"] == dd.LOG_STEP]
    assert [e["doc_id"] for e in dedupe] == [f"APINBOX_{n}.pdf" for n in BATCH_01]
    by_doc = {e["doc_id"]: e for e in dedupe}
    e15 = by_doc["APINBOX_0015.pdf"]
    assert (e15["result"], e15["details"]["invoice_key"], e15["details"]["vendor_id"]) == (
        "WARN", "20417", "V1002")
    assert e15["details"]["result"]["exception_key"] == "duplicate"
    assert by_doc["APINBOX_0001.pdf"]["details"]["invoice_key"] == "PBS604418"


@pytest.mark.snapshot
def test_batch_02(runs) -> None:
    b2 = runs["batch2"]
    assert b2["0016"].dup.passed and b2["0016"].record.status == "ENTERED"
    for name, original in [("0017", "0010"), ("0019", "0003"), ("0020", "0005")]:
        o = b2[name]
        assert o.keys == {"duplicate"}, name
        assert f"in run R1 from APINBOX_{original}" in o.dup.reason


def test_batch_02_0019_is_the_same_file_as_0003(runs) -> None:
    o = runs["batch2"]["0019"]
    assert "same file as APINBOX_0003.pdf" in o.dup.reason


def test_batch_02_revision_of_a_held_invoice_is_not_a_duplicate(runs, config) -> None:
    o = runs["batch2"]["0018"]  # REVISED HPA-31877; the original 0012 was only held
    assert o.extraction.invoice.revised is True and o.extraction.invoice.stamps == []
    assert "duplicate" not in o.keys and o.record.status == "ENTERED"
    assert o.dup.severity == "INFO"
    assert f"previously held in run R1 for {code(config, 'no_po')}" in o.dup.reason
    assert "never entered" in o.dup.reason


def test_held_twice_lists_both_runs(runs, ref, config) -> None:
    """After the rerun the ledger holds 0012 twice; both runs are named once."""
    prior = dd.PriorDocuments.build(ref, load_ledger(runs["ledger_path"]), config).plus_run(
        runs["rerun"]["0012"].record)
    e = extraction("0012")
    r = dd.check_duplicate(e, runs["run1"]["0012"].match, prior, config)
    nopo = code(config, "no_po")
    assert f"previously held in run R1 for {nopo} and earlier in this run (R2) for {nopo}" \
        in r.reason


# --- prior billings ----------------------------------------------------------


@pytest.mark.snapshot
def test_prior_billings_after_the_credit(runs) -> None:
    prior = runs["prior"]  # history + the run 1 ledger
    assert prior.billed_against("PO2410315-008") == Decimal("168450.00") - Decimal("2160.00")
    assert prior.billed_against("PO2410315-008") == Decimal("166290.00")
    credit = [b for b in prior.bills_against("PO2410315-008") if b.source == "ledger"]
    assert [(b.bill_no, b.amount, b.run_id) for b in credit] == [
        ("CM-PBS-604102", Decimal("-2160.00"), "R1")]


@pytest.mark.snapshot
def test_prior_billings_include_run_1_entries(runs) -> None:
    for prior in (runs["prior"], runs["prior1"]):  # ledger, and in-run during run 1
        bills = {b.bill_no: b for b in prior.bills_against("PO2410315-014")}
        assert set(bills) == {"20417", "RER-77310"}
        assert bills["RER-77310"].amount == Decimal("7068.60")
        assert prior.billed_against("PO2410315-014") == Decimal("10308.60")
    assert runs["prior1"].bills_against("PO2410315-014")[1].source == "run"


def test_over_po_sees_the_credit_entered_earlier_in_run_1(runs) -> None:
    # 0001 is checked before 0011 in run 1, after it on the rerun (from the ledger).
    first = [c for c in runs["run1"]["0001"].checks if c.check == rl.OVER_PO][0]
    again = [c for c in runs["rerun"]["0001"].checks if c.check == rl.OVER_PO][0]
    assert first.details["over"] == "3552.07"
    assert again.details["over"] == "1392.07" and "-$2,160.00 in earlier runs" in again.reason


def test_pay_app_history_uses_bill_totals(runs) -> None:
    prior = runs["prior"]
    bills = prior.bills_for("V1001", "SC2410315-03")
    assert [b.bill_no for b in bills] == ["GCP-0301", "GCP-0302", "GCP-0303"]
    assert sum(b.amount for b in bills) == Decimal("317250.00")  # 86,400 + 97,200 + 133,650
    gcp3 = bills[-1]
    assert (gcp3.gross_amount, gcp3.retainage) == (Decimal("148500.00"), Decimal("-14850.00"))
    # The resent 0003 (0019) does not count itself: previous certificates still agree.
    o = runs["batch2"]["0019"]
    history = [c for c in o.checks if c.check == rl.PAY_APP_HISTORY][0]
    assert history.passed


def test_an_entered_bill_is_counted_once(ref, config) -> None:
    """A bill in the history and again in the ledger (entered, later found a duplicate) is
    counted once; so is a key with two ENTERED records."""
    led = Ledger(records=[
        record("ENTERED", invoice_no="INV-20417", key="20417", amount="3240.00",
               doc_no="PO2410315-014"),
        record("ENTERED", invoice_no="RER-77310", amount="7068.60", doc_no="PO2410315-014"),
        record("ENTERED", invoice_no="RER 77310", amount="7068.60", doc_no="PO2410315-014",
               run_id="R2"),
    ])
    prior = dd.PriorDocuments.build(ref, led, config)
    assert [(b.bill_no, b.source) for b in prior.bills_against("PO2410315-014")] == [
        ("20417", "history"), ("RER-77310", "ledger")]
    assert prior.billed_against("PO2410315-014") == Decimal("10308.60")


def test_held_records_are_not_billings(ref, config) -> None:
    led = Ledger(records=[record("HELD", invoice_no="RER-77310", amount="7068.60",
                                 doc_no="PO2410315-014")])
    prior = dd.PriorDocuments.build(ref, led, config)
    assert prior.billed_against("PO2410315-014") == Decimal("3240.00")


# ===========================================================================
# Part 2: each rule
# ===========================================================================

# --- invoice numbers -----------------------------------------------------------


@pytest.mark.parametrize("raw, key", [
    ("INV-20417", "20417"),
    ("inv 20417", "20417"),
    ("20417", "20417"),
    ("PBS-604418", "PBS604418"),
    ("Invoice No. 123", "123"),
    ("INVOICE #123", "123"),
    ("#20417", "20417"),
    ("INV20417", "20417"),
    ("NO 55", "55"),
    ("NOVA-12", "NOVA12"),       # NO is followed by a letter: not a prefix
    ("INVENTORY-7", "INVENTORY7"),
    ("INV", "INV"),              # nothing would be left
    ("RER 77310\t", "RER77310"),
    ("CM_PBS/604.102", "CMPBS604102"),
    ("--", None),
    (None, None),
])
def test_invoice_key(config: Config, raw: str | None, key: str | None) -> None:
    assert dd.invoice_key(raw, config.rules.duplicates.invoice_number) == key


@pytest.mark.parametrize("raw, core", [
    ("CSS-088502", "88502"), ("INV-20417", "20417"), ("SFG-2410-05", "241005"),
    ("000", "0"), ("ABC", None), (None, None),
])
def test_numeric_core(raw: str | None, core: str | None) -> None:
    assert dd.numeric_core(raw) == core


def test_prefixes_and_separators_are_config(config: Config) -> None:
    rules = with_rules(config, "duplicates.invoice_number.generic_prefixes", ["PBS"]).rules
    assert dd.invoice_key("PBS-604418", rules.duplicates.invoice_number) == "604418"
    assert dd.invoice_key("INV-20417", rules.duplicates.invoice_number) == "INV20417"
    rules = with_rules(config, "duplicates.invoice_number.separators", ["-"]).rules
    assert dd.invoice_key("RER 77310", rules.duplicates.invoice_number) == "RER 77310"


# --- merged vendors ------------------------------------------------------------


def test_surviving_vendor_follows_chains() -> None:
    assert dd.surviving_vendor("V1092", {"V1092": "V1002"}) == "V1002"
    assert dd.surviving_vendor("V1", {"V1": "V2", "V2": "V3"}) == "V3"
    assert dd.surviving_vendor("V1002", {"V1092": "V1002"}) == "V1002"
    assert dd.surviving_vendor(None, {"V1092": "V1002"}) is None


@pytest.mark.parametrize("merges, error", [
    ({"V9999": "V1002"}, "V9999 is not on the vendor master"),
    ({"V1001": "V1002"}, "V1001 is still Active"),
    ({"V1092": "V9999"}, "V9999 (surviving vendor of V1092) is not an active vendor"),
])
def test_merges_must_agree_with_the_vendor_master(ref, config, merges, error) -> None:
    cfg = with_rules(config, "vendors.merged_into", merges)
    with pytest.raises(ConfigError, match=error.replace("(", r"\(").replace(")", r"\)")):
        dd.PriorDocuments.build(ref, Ledger(), cfg)


def with_history(ref: ReferenceData, **changes: Any) -> ReferenceData:
    """The reference data with one more bill history row (a copy of AP-260917, changed)."""
    base = next(b for b in ref.history if b.record_id == "AP-260917")
    row = HistoryBill.model_validate({**base.model_dump(), **changes})
    return ref.model_copy(update={"history": [*ref.history, row]})


def test_merged_vendor_history_matches(ref, index, config) -> None:
    """A bill keyed under retired V1092 is a duplicate of the same number from V1002."""
    ref2 = with_history(ref, record_id="AP-250101", vendor_id="V1092",
                        vendor_name="Ridgeway Equipment Rentals", bill_no="RER-77310")
    r, _ = check("0010", ref2, index, config)
    assert r.exception_key == "duplicate" and "already entered as AP-250101" in r.reason
    assert r.details["vendor_id"] == "V1002"
    prior = dd.PriorDocuments.build(ref2, Ledger(), config)
    assert "RER-77310" in {b.bill_no for b in prior.bills_for("V1002")}
    assert {b.vendor_id for b in prior.bills_for("V1092")} == {"V1002"}
    # Without the mapping the old ID is another vendor: not a duplicate.
    unmerged = with_rules(config, "vendors.merged_into", {})
    r, _ = check("0010", ref2, index, unmerged)
    assert r.passed


# --- one document against chosen prior documents ---------------------------------


def record(status: str = "ENTERED", *, invoice_no: str, amount: str, key: str | None = None,
           vendor: str = "V1002", doc_no: str | None = None, run_id: str = "R1",
           supdoc_id: str = "APINBOX_0099", sha: str = "b" * 64,
           keys: list[str] | None = None, doc_type: str = "invoice") -> LedgerRecord:
    data: dict[str, Any] = dict(
        vendor_id=vendor, vendor_name=None, invoice_no_raw=invoice_no,
        invoice_key=key or invoice_no.replace("-", "").replace(" ", "").upper(),
        amount=amount, doc_type=doc_type, status=status, run_id=run_id, supdoc_id=supdoc_id,
        source_file=f"{supdoc_id}.pdf", source_sha256=sha, recorded_at=T0,
        billed_against=[{"doc_no": doc_no, "amount": amount}] if doc_no else [])
    if status == "HELD":
        data.update(exception_keys=keys or ["no_po"])
    return LedgerRecord.model_validate(data)


def check(name: str, ref, index, config, records=(), **changes: Any
          ) -> tuple[CheckResult, rl.CheckSummary]:
    e = extraction(name)
    if changes:
        e = e.model_copy(update={"invoice": edit(e.invoice, **changes)})
    m = mt.match_invoice(e.invoice, ref, index, config)
    prior = dd.PriorDocuments.build(ref, Ledger(records=list(records)), config)
    result = dd.check_duplicate(e, m, prior, config)
    return result, rl.summarize([result], config.rules)


def test_revision_of_an_entered_invoice_is_dup_with_both_amounts(ref, index, config) -> None:
    entered = record(invoice_no="HPA-31877", vendor="V1009", amount="16000.00",
                     supdoc_id="APINBOX_0012")
    r, s = check("0018", ref, index, config, [entered])
    assert r.exception_key == "duplicate" and s.confidence == "high"
    assert "is a revision of an invoice already entered in run R1 from APINBOX_0012" in r.reason
    assert "AP Manager to decide whether an adjustment is needed" in r.reason
    assert "revised amount $16,948.80, amount entered $16,000.00" in r.reason
    assert r.details["basis"] == dd.BASIS_REVISION


def test_revision_replacing_another_number(ref, index, config) -> None:
    entered = record(invoice_no="HPA-31800", vendor="V1009", amount="16948.80")
    r, _ = check("0018", ref, index, config, [entered], replaces_invoice_no="HPA 31800")
    assert r.exception_key == "duplicate"
    assert "revised amount" not in r.reason  # same amount: one amount shown
    r, _ = check("0018", ref, index, config, [entered], replaces_invoice_no="HPA-1")
    assert r.passed and "never entered" in r.reason


def test_revision_detected_by_replaces_without_the_flag(ref, index, config) -> None:
    entered = record(invoice_no="HPA-31800", vendor="V1009", amount="100.00")
    r, _ = check("0012", ref, index, config, [entered], replaces_invoice_no="HPA-31800")
    assert r.details["basis"] == dd.BASIS_REVISION


def test_stamps_do_not_make_a_revision(ref, index, config) -> None:
    r, _ = check("0012", ref, index, config, stamps=["REVISED"])
    assert r.passed and r.details["revised"] is False


def test_numeric_core_with_the_same_amount_is_dup(ref, index, config) -> None:
    entered = record(invoice_no="RER-077310", key="RER077310", amount="7068.60")
    r, s = check("0010", ref, index, config, [entered])
    assert r.exception_key == "duplicate" and s.confidence == "high"
    assert r.details["basis"] == dd.BASIS_CORE and "same number (77310) and amount" in r.reason


def test_numeric_core_with_another_amount_is_possible_duplicate(ref, index, config) -> None:
    entered = record(invoice_no="RER-077310", key="RER077310", amount="7000.00")
    r, s = check("0010", ref, index, config, [entered])
    assert r.exception_key == "other" and r.severity == "HOLD"
    assert r.reason.startswith("possible duplicate of RER-077310")
    assert "$7,068.60 against $7,000.00" in r.reason
    assert s.confidence == "medium" and s.codes == [code(config, "other")]


def test_numeric_core_does_not_compare_a_credit_with_a_bill(ref, index, config) -> None:
    entered = record(invoice_no="PBS-604102", vendor="V1004", amount="5000.00")
    r, _ = check("0011", ref, index, config, [entered])  # credit CM-PBS-604102
    assert r.passed


def test_other_vendor_same_number_and_same_vendor_same_amount(ref, index, config) -> None:
    other_vendor = record(invoice_no="RER-77310", vendor="V1007", amount="7068.60")
    other_number = record(invoice_no="RER-77311", amount="7068.60")
    r, _ = check("0010", ref, index, config, [other_vendor, other_number])
    assert r.passed


def test_same_file_is_dup_whatever_was_read(ref, index, config) -> None:
    e = extraction("0010")
    entered = record(invoice_no="XYZ-1", vendor="V1007", amount="1.00", sha=e.source_sha256,
                     supdoc_id="APINBOX_0010")
    r, _ = check("0010", ref, index, config, [entered])
    assert r.exception_key == "duplicate" and r.details["basis"] == dd.BASIS_FILE
    assert "same file as APINBOX_0010.pdf" in r.reason


def test_entered_wins_over_a_later_held_record(ref, index, config) -> None:
    entered = record(invoice_no="RER-77310", amount="7068.60", supdoc_id="APINBOX_0010")
    later_hold = record("HELD", invoice_no="RER-77310", amount="7068.60", run_id="R2",
                        keys=["duplicate"], supdoc_id="APINBOX_0017")
    r, _ = check("0010", ref, index, config, [entered, later_hold])
    assert r.exception_key == "duplicate" and "in run R1 from APINBOX_0010" in r.reason
    prior = dd.PriorDocuments.build(ref, Ledger(records=[entered, later_hold]), config)
    assert prior.is_entered("V1002", "rer 77310")
    held_only = dd.PriorDocuments.build(ref, Ledger(records=[later_hold]), config)
    assert not held_only.is_entered("V1002", "RER-77310")


def test_previously_held_new_vendor_found_by_name(ref, index, config) -> None:
    """0004 was held as a new vendor (no vendor ID). Once the vendor is set up, the resend
    is recognized by its printed name and number."""
    held = record("HELD", invoice_no="BLD-1007", vendor=None, amount="6500.00",
                  keys=["new_vendor", "other"]).model_copy(
        update={"vendor_id": None, "vendor_name": "Brightline Landscape Design, LLC"})
    e = extraction("0004")
    m = mt.match_invoice(e.invoice, ref, index, config)
    m = m.model_copy(update={"vendor_id": "V1003", "vendor_match_method": "exact_name"})
    prior = dd.PriorDocuments.build(ref, Ledger(records=[held]), config)
    r = dd.check_duplicate(e, m, prior, config)
    assert r.severity == "INFO" and "previously held in run R1 for NEWVEND, OTHER" in r.reason


def test_not_checked_without_number_or_invoice(ref, index, config) -> None:
    r, _ = check("0010", ref, index, config, invoice_no=None)
    assert r.passed and r.reason == "not checked: invoice number not read"
    e = extraction("0010").model_copy(update={"invoice": None})
    prior = dd.PriorDocuments.build(ref, Ledger(), config)
    assert dd.check_duplicate(e, None, prior, config).reason == "not checked: no invoice was read"


def test_not_a_bill_is_not_applicable(ref, index, config) -> None:
    r, _ = check("0010", ref, index, config, doc_type="other")
    assert r.passed and r.reason.startswith("not applicable")


def test_for_document_leaves_out_only_its_own_entries(ref, index, config) -> None:
    entered = record(invoice_no="RER-77310", amount="7068.60", doc_no="PO2410315-014")
    prior = dd.PriorDocuments.build(ref, Ledger(records=[entered]), config)
    e = extraction("0017")
    m = mt.match_invoice(e.invoice, ref, index, config)
    own = prior.for_document(e.invoice, m)
    assert own.billed_against("PO2410315-014") == Decimal("3240.00")
    assert prior.billed_against("PO2410315-014") == Decimal("10308.60")
    e16 = extraction("0016")
    other = prior.for_document(e16.invoice, mt.match_invoice(e16.invoice, ref, index, config))
    assert other.billed_against("PO2410315-014") == Decimal("10308.60")


def test_dedupe_exception_keys_exist(config: Config) -> None:
    for key in dd.EXCEPTION_KEYS_USED:
        assert hasattr(config.rules.exception_codes, key)
