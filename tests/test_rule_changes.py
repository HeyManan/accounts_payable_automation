"""Live rule-change rehearsal (docs/RULE_CHANGES.md): each likely change, applied to a
temporary copy of rules.yaml or of the master data workbook, run through the real pipeline
offline (cache seeded from the fixtures, no API), with its effect on the invoices checked.

Every test compares with a baseline run of the unchanged config, so it proves both that the
change does what RULE_CHANGES.md says and that nothing else moved.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from openpyxl import load_workbook

from ap_automation import cli
from ap_automation.config import Config, ConfigError, load_config
from ap_automation.core import coding as cd
from ap_automation.core.extract import (
    ExtractionResult,
    cache_path,
    llm_schema,
    load_prompt,
    schema_hash,
)
from ap_automation.core.reference import load_reference
from tests.test_pipeline import FIXTURES, RULES, make_sandbox, run_cli

# Every rehearsal compares a changed copy with a baseline run of the committed config, so the
# whole module pins today's results (pytest -m "not snapshot" leaves it out).
pytestmark = pytest.mark.snapshot

RulesEdit = Callable[[dict[str, Any]], None]
SheetEdit = Callable[[Any, Callable[[str], int]], None]   # (worksheet, column by field)


# ---------------------------------------------------------------------------
# Sandbox: settings with temporary outputs, an edited rules.yaml and master data copy
# ---------------------------------------------------------------------------


@dataclass
class Outcome:
    """The four CSVs of one run, keyed for easy comparison."""

    config: Config
    intacct: list[dict[str, str]]
    entrata: list[dict[str, str]]
    exceptions: dict[str, dict[str, str]]   # file stem -> row
    approvals: dict[str, dict[str, str]]    # file stem -> row

    def col(self, name: str) -> str:
        return self.config.settings.reports.exception_log_columns[name]

    def held(self) -> dict[str, list[str]]:
        sep = self.config.settings.reports.list_separator
        return {k: r[self.col("exception_codes")].split(sep) for k, r in self.exceptions.items()
                if r[self.col("status")] == "HOLD"}

    def entered(self) -> list[str]:
        return sorted({r["SUPDOC_ID"] for r in self.intacct} | {r["SUPDOC_ID"] for r in self.entrata})

    def lines(self, supdoc: str) -> list[dict[str, str]]:
        return [r for r in self.intacct if r["SUPDOC_ID"] == supdoc]

    def reasons(self, stem: str) -> str:
        return self.exceptions[stem][self.col("reasons")]

    def comparable(self) -> tuple[Any, ...]:
        """Everything in the four files, with run ids (they hold the start time) blanked."""
        def blank(rows: Any) -> str:
            return re.sub(r"\d{8}T\d{6}Z_\w+", "<run>", repr(rows))
        return tuple(blank(x) for x in (self.intacct, self.entrata, self.exceptions,
                                        self.approvals))


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def edit_sheet(path: Path, config: Config, sheet_key: str, edit: SheetEdit) -> None:
    """Edit one master data sheet of a workbook copy; columns are found by header."""
    layout = config.settings.inputs.master_data
    wb = load_workbook(path)
    ws = wb[getattr(layout.sheets, sheet_key)]
    headers = getattr(layout.columns, sheet_key).headers()
    index = {str(c.value).strip(): c.column for c in ws[1] if c.value is not None}
    edit(ws, lambda field: index[headers[field]])
    wb.save(path)


def row_of(ws, column: int, value: str) -> int:
    (row,) = [c.row for c in next(ws.iter_cols(min_col=column, max_col=column))
              if c.value == value]
    return row


def edit_cached_invoice(settings: Path, stem: str, **changes: Any) -> None:
    """Change fields of one seeded cache entry's invoice, as if the document printed them."""
    config = load_config(settings, RULES)
    llm = config.settings.llm
    fixture = ExtractionResult.model_validate_json((FIXTURES / f"{stem}.json").read_text())
    path = cache_path(config.settings.outputs.cache_dir, fixture.source_sha256, llm.model,
                      load_prompt(llm).sha256, llm.input_mode, schema_hash(llm_schema()))
    cached = ExtractionResult.model_validate_json(path.read_text(encoding="utf-8"))
    assert cached.invoice is not None
    invoice = type(cached.invoice).model_validate({**cached.invoice.model_dump(), **changes})
    path.write_text(cached.model_copy(update={"invoice": invoice}).model_dump_json(indent=2),
                    encoding="utf-8")


def run_change(root: Path, *, rules: RulesEdit | None = None,
               sheets: dict[str, SheetEdit] | None = None,
               cached: dict[str, dict[str, Any]] | None = None,
               batches: tuple[str, ...] = ("batch_01",)) -> list[Outcome]:
    """Run the batches in order (one ledger) with the change applied; one Outcome per run.
    `cached` changes invoice fields of seeded cache entries (file stem -> fields)."""
    root = root.resolve()
    settings = make_sandbox(root)
    for stem, changes in (cached or {}).items():
        edit_cached_invoice(settings, stem, **changes)
    raw_rules = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    if rules is not None:
        rules(raw_rules)
    rules_path = root / "rules.yaml"
    rules_path.write_text(yaml.safe_dump(raw_rules, sort_keys=False), encoding="utf-8")
    if sheets:
        base = load_config(settings, rules_path)
        master = root / base.settings.inputs.master_data.path.name
        master.write_bytes(base.settings.inputs.master_data.path.read_bytes())
        for sheet_key, edit in sheets.items():
            edit_sheet(master, base, sheet_key, edit)
        raw = yaml.safe_load(settings.read_text(encoding="utf-8"))
        raw["inputs"]["master_data"]["path"] = str(master)
        settings.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    config = load_config(settings, rules_path)
    outcomes = []
    for n, name in enumerate(batches):
        code, _, stderr = run_cli(cli.main, "--inbox", str(config.settings.inputs.invoice_batches[name]),
                                  "--label", f"run{n + 1}", "--settings", str(settings),
                                  "--rules", str(rules_path), "--offline")
        assert code == 0, stderr
        (run_dir,) = config.settings.outputs.runs_dir.glob(f"*_run{n + 1}")
        files = config.settings.outputs.files
        cols = config.settings.reports
        stem = lambda r, c: Path(r[c["source_file"]]).stem  # noqa: E731
        outcomes.append(Outcome(
            config, _read(run_dir / files.intacct_import), _read(run_dir / files.entrata_handoff),
            {stem(r, cols.exception_log_columns): r
             for r in _read(run_dir / files.exception_log)},
            {stem(r, cols.approvals_columns): r for r in _read(run_dir / files.approvals)}))
    return outcomes


@pytest.fixture(scope="module")
def baseline(tmp_path_factory) -> list[Outcome]:
    """Batch 01 then Batch 02 with the config as committed."""
    return run_change(tmp_path_factory.mktemp("baseline"), batches=("batch_01", "batch_02_rerun"))


@pytest.fixture(scope="module")
def base1(baseline) -> Outcome:
    return baseline[0]


def code(config: Config, purpose: str) -> str:
    return getattr(config.rules.exception_codes, purpose).code


def without(rows: dict[str, Any], *stems: str) -> dict[str, Any]:
    return {k: v for k, v in rows.items() if k not in stems}


def lines_except(o: Outcome, *stems: str) -> list[dict[str, str]]:
    return [r for r in o.intacct if r["SUPDOC_ID"] not in stems]


def total(rows: list[dict[str, str]], column: str) -> Decimal:
    return sum((Decimal(r[column]) for r in rows), Decimal(0))


def test_baseline_is_the_committed_result(baseline) -> None:
    run1, run2 = baseline
    assert run1.entered() == [f"APINBOX_{n}" for n in
                              ("0002", "0003", "0005", "0008", "0010", "0011", "0014")]
    assert run1.held()["APINBOX_0001"] == [code(run1.config, "over_po")]
    assert run2.entered() == ["APINBOX_0016", "APINBOX_0018"]


# ---------------------------------------------------------------------------
# rules.yaml changes
# ---------------------------------------------------------------------------


def test_over_po_tolerance_5000_enters_0001(base1, tmp_path) -> None:
    """po_matching.over_po_tolerance "500.00" -> "5000.00": 0001 is $3,552.07 over its PO,
    now within the tolerance, so it is entered; nothing else changes."""
    def change(r):
        r["po_matching"]["over_po_tolerance"] = "5000.00"
    (after,) = run_change(tmp_path, rules=change)
    assert "APINBOX_0001" not in after.held()
    assert [(r["ACCT_NO"], r["AMOUNT"]) for r in after.lines("APINBOX_0001")] == \
        [("50000", "15102.07")]
    assert after.approvals["APINBOX_0001"]["Approvers"] == "Project Manager, Pointe Grand Columbia"
    assert after.held() == without(base1.held(), "APINBOX_0001")
    assert lines_except(after, "APINBOX_0001") == base1.intacct


def test_vp_construction_threshold_150000_drops_the_vp_on_0003(base1, tmp_path) -> None:
    """approvals.construction.additional[0].threshold "100000.00" -> "150000.00": 0003's
    gross work $148,500.00 no longer exceeds it, so VP Construction is not required."""
    def change(r):
        r["approvals"]["construction"]["additional"][0]["threshold"] = "150000.00"
    (after,) = run_change(tmp_path, rules=change)
    assert "VP Construction" in base1.approvals["APINBOX_0003"]["Approvers"]
    assert after.approvals["APINBOX_0003"]["Approvers"] == \
        "Project Manager, Pointe Grand Columbia"
    assert after.approvals["APINBOX_0003"]["Additional Approver Basis"] == ""
    assert without(after.approvals, "APINBOX_0003") == without(base1.approvals, "APINBOX_0003")
    assert after.intacct == base1.intacct and after.held() == base1.held()


@pytest.mark.parametrize("action", ["hold", "post_to_open"])
def test_future_dated_action_on_a_november_bill(tmp_path, action) -> None:
    """periods.future_dated_action. None of the 20 invoices is dated in a Future period, so
    the switch alone changes nothing; here 0005 is re-dated 11/02/2026 (November: Future)."""
    def change(r):
        r["periods"]["future_dated_action"] = action
    (after,) = run_change(tmp_path, rules=change,
                          cached={"APINBOX_0005": {"invoice_date": "2026-11-02"}})
    if action == "hold":
        assert after.held()["APINBOX_0005"] == [code(after.config, "other")]
        assert "11/02/2026 is in November 2026, a Future period" in after.reasons("APINBOX_0005")
        assert after.exceptions["APINBOX_0005"][after.col("confidence")] == "medium"
    else:
        (line,) = after.lines("APINBOX_0005")
        assert (line["BILL_DATE"], line["GL_POSTING_DATE"], line["DUE_DATE"]) == \
            ("11/02/2026", "10/01/2026", "11/17/2026")


def test_future_dated_action_alone_changes_nothing_on_the_20(baseline, tmp_path) -> None:
    def change(r):
        r["periods"]["future_dated_action"] = "post_to_open"
    after = run_change(tmp_path, rules=change, batches=("batch_01", "batch_02_rerun"))
    assert [o.comparable() for o in after] == [o.comparable() for o in baseline]


def test_route_change_for_bankchg(base1, tmp_path) -> None:
    """exception_codes.bank_change.route "Treasury" -> "Treasury and AP Manager": 0006 goes
    to the new route; codes and everything else stay."""
    def change(r):
        r["exception_codes"]["bank_change"]["route"] = "Treasury and AP Manager"
    (after,) = run_change(tmp_path, rules=change)
    row = after.exceptions["APINBOX_0006"]
    assert row[after.col("primary_route")] == row[after.col("routes")] == \
        "Treasury and AP Manager"
    assert after.held() == base1.held()
    assert without(after.exceptions, "APINBOX_0006") == without(base1.exceptions, "APINBOX_0006")


def test_coi_applies_to_pay_applications_changes_nothing_on_the_20(baseline, tmp_path) -> None:
    """coi.applies_to all -> pay_applications: the only COI hold (0013) is a pay application,
    and every other vendor's COI is current, so the 20 invoices give the same files."""
    def change(r):
        r["coi"]["applies_to"] = "pay_applications"
    after = run_change(tmp_path, rules=change, batches=("batch_01", "batch_02_rerun"))
    assert [o.comparable() for o in after] == [o.comparable() for o in baseline]


def expire_coastal_coi(ws, col) -> None:
    ws.cell(row=row_of(ws, col("vendor_id"), "V1003"), column=col("coi_expiration")).value = \
        "2026-09-30"


@pytest.mark.parametrize("applies_to", ["all", "pay_applications"])
def test_coi_applies_to_with_an_expired_supplier_coi(tmp_path, applies_to) -> None:
    """With V1003 Coastal's COI expired 09/30/2026 (workbook copy), its invoice 0005 dated
    10/01/2026 is held COI under `all` and entered under `pay_applications`; 0013 (a pay
    application) is held COI under both."""
    def change(r):
        r["coi"]["applies_to"] = applies_to
    (after,) = run_change(tmp_path, rules=change, sheets={"vendors": expire_coastal_coi})
    coi = code(after.config, "coi_expired")
    assert coi in after.held()["APINBOX_0013"]
    if applies_to == "all":
        assert after.held()["APINBOX_0005"] == [coi]
        assert "V1003's COI expired 09/30/2026" in after.reasons("APINBOX_0005")
    else:
        assert "APINBOX_0005" in after.entered()


def test_new_entrata_gl_keyword(base1, tmp_path) -> None:
    """coding.entrata_gl_keywords + {gl: "6300-0095", keywords: [irrigation]}: no agreement
    of the 20 invoices mentions irrigation, so nothing changes; an agreement fee component
    that says irrigation now codes to 6300-0095 instead of being held."""
    def change(r):
        r["coding"]["entrata_gl_keywords"].append({"gl": "6300-0095", "keywords": ["irrigation"]})
    (after,) = run_change(tmp_path, rules=change)
    assert after.comparable() == base1.comparable()
    ref = load_reference(base1.config).data
    text = "Irrigation system inspection and repairs"
    assert cd.entrata_gl(text, ref, after.config, "fee component") == "6300-0095"
    with pytest.raises(cd.CodingError, match="no Entrata GL keyword"):
        cd.entrata_gl(text, ref, base1.config, "fee component")


def test_entrata_keyword_that_overlaps_holds_the_invoice(base1, tmp_path) -> None:
    """A keyword that also appears in another service's text makes it match two GLs: 0008's
    agreement 'Pool and spa maintenance ...' with `maintenance` -> 6300-0160 is held OTHER."""
    def change(r):
        r["coding"]["entrata_gl_keywords"].append({"gl": "6300-0160", "keywords": ["maintenance"]})
    (after,) = run_change(tmp_path, rules=change)
    assert after.entrata == []
    assert after.held()["APINBOX_0008"] == [code(after.config, "other")]
    assert "matches several Entrata GLs" in after.reasons("APINBOX_0008")


# ---------------------------------------------------------------------------
# Master data workbook changes (a copy; the original is never written)
# ---------------------------------------------------------------------------


def allocation_50_30_20(ws, col) -> None:
    for entity, fraction in {"HCM": 0.5, "HPC": 0.3, "HPM": 0.2}.items():
        ws.cell(row=row_of(ws, col("entity_id"), entity), column=col("fraction")).value = fraction


def test_allocation_50_30_20_changes_the_0002_split_not_its_total(base1, tmp_path) -> None:
    """Allocation_Table 40/35/25 -> 50/30/20: 0002's subscription $3,632.25 is split
    1,816.12 / 1,089.68 / 726.45 (the cent of rounding on HCM); the one-time service line
    and the total stay."""
    (after,) = run_change(tmp_path, sheets={"allocation": allocation_50_30_20})
    lines = after.lines("APINBOX_0002")
    assert [(r["LOCATION_ID"], r["ACCT_NO"], r["AMOUNT"]) for r in lines] == [
        ("HCM", "66025", "1816.12"), ("HPC", "66025", "1089.68"), ("HPM", "66025", "726.45"),
        ("HCM", "65010", "1050.00")]
    assert lines[0]["LINE_MEMO"].startswith("50% HCM share")
    assert total(lines, "AMOUNT") == total(base1.lines("APINBOX_0002"), "AMOUNT")
    assert lines_except(after, "APINBOX_0002") == lines_except(base1, "APINBOX_0002")
    assert after.held() == base1.held()


def october_closed_november_open(ws, col) -> None:
    for label, status in {"October 2026": "Closed", "November 2026": "Open"}.items():
        ws.cell(row=row_of(ws, col("label"), label), column=col("status")).value = status


def test_october_closed_november_open_moves_posting_dates(baseline, tmp_path) -> None:
    """Periods tab: October Closed, November Open. Every entered bill is dated September or
    October, so every GL_POSTING_DATE and Entrata Post Month becomes 11/01/2026. Bill and
    due dates, amounts and holds do not change."""
    after = run_change(tmp_path, sheets={"periods": october_closed_november_open},
                       batches=("batch_01", "batch_02_rerun"))
    for new, old in zip(after, baseline):
        assert {r["GL_POSTING_DATE"] for r in new.intacct} == {"11/01/2026"}
        assert {r["Post Month"] for r in new.entrata} <= {"11/01/2026"}
        unchanged = [{k: v for k, v in r.items() if k != "GL_POSTING_DATE"} for r in new.intacct]
        assert unchanged == [{k: v for k, v in r.items() if k != "GL_POSTING_DATE"}
                             for r in old.intacct]
        assert new.held() == old.held()
    assert after[0].entrata[0]["Post Month"] == "11/01/2026"


BRIGHTLINE = {   # as APINBOX_0004 prints it: the Vendor Master team would set it up so
    "vendor_id": "V1015", "name": "Brightline Landscape Design LLC", "status": "Active",
    "vendor_type": "Service: Site", "is_1099": "Y", "terms": "Net 30",
    "remit_address": "77 Gloucester St, Brunswick, GA 31520", "phone": "(912) 555-0131",
    "bank_last4": "4417", "coi_expiration": "2027-06-30", "w9_on_file": "Y",
    "lien_waiver_required": "N",
}


def add_brightline(ws, col) -> None:
    row = ws.max_row + 1
    for field, value in BRIGHTLINE.items():
        ws.cell(row=row, column=col(field)).value = value


def test_adding_the_vendor_clears_newvend_on_0004(base1, tmp_path) -> None:
    """Vendors tab + V1015 Brightline: 0004 is no longer NEWVEND. It is still held OTHER,
    because it prints no PO and is addressed to 'Hillpointe Development', not an entity."""
    (after,) = run_change(tmp_path, sheets={"vendors": add_brightline})
    assert code(base1.config, "new_vendor") in base1.held()["APINBOX_0004"]
    assert after.held()["APINBOX_0004"] == [code(after.config, "other")]
    row = after.exceptions["APINBOX_0004"]
    assert row[after.col("vendor_id")] == "V1015"
    assert "not in the vendor master" not in row[after.col("reasons")]
    assert "'Hillpointe Development' is not a Hillpointe legal entity" in row[after.col("reasons")]
    assert without(after.held(), "APINBOX_0004") == without(base1.held(), "APINBOX_0004")


def test_adding_a_vendor_with_other_contact_details_holds_bankchg(tmp_path) -> None:
    """The remit address and phone on file must be the vendor's own: details that differ
    from the invoice are a payment-detail change (Policy §8)."""
    def add(ws, col):
        row = ws.max_row + 1
        for field, value in {**BRIGHTLINE, "phone": "(912) 555-0000"}.items():
            ws.cell(row=row, column=col(field)).value = value
    (after,) = run_change(tmp_path, sheets={"vendors": add})
    assert code(after.config, "bank_change") in after.held()["APINBOX_0004"]


# ---------------------------------------------------------------------------
# A new kind of rule: rules.yaml vendor_type_limits (docs/RULE_CHANGES.md)
# ---------------------------------------------------------------------------


def limit(vendor_types: list[str], threshold: str, exception: str = "other") -> RulesEdit:
    def change(r):
        r["vendor_type_limits"] = [{"vendor_types": vendor_types, "threshold": threshold,
                                    "exception": exception}]
    return change


def test_vendor_type_limit_holds_bills_over_the_limit(base1, tmp_path) -> None:
    """Hold any bill over $5,000 from a 'Supplier: Equipment' vendor: 0010 Ridgeway
    ($7,068.60) is held OTHER with the reason; 0015 Ridgeway ($3,240.00) is under it (and
    DUP anyway); nothing else changes."""
    (after,) = run_change(tmp_path, rules=limit(["Supplier: Equipment"], "5000.00"))
    assert after.held()["APINBOX_0010"] == [code(after.config, "other")]
    assert after.reasons("APINBOX_0010") == (
        "OTHER: bill total $7,068.60 exceeds $5,000.00 for V1002's Vendor Type "
        "'Supplier: Equipment' (rules.yaml vendor_type_limits)")
    assert after.held()["APINBOX_0015"] == base1.held()["APINBOX_0015"]
    assert without(after.held(), "APINBOX_0010") == base1.held()
    assert lines_except(after) == lines_except(base1, "APINBOX_0010")


def test_vendor_type_limit_uses_the_configured_exception_and_skips_credits(base1, tmp_path) -> None:
    """'Supplier: Material' over $1,000 raised as over_po: 0014 ($8,081.71) is held OVERPO,
    0001 gets the limit hold next to its own OVERPO, and the 0011 credit is still entered."""
    (after,) = run_change(tmp_path, rules=limit(["supplier: material"], "1000.00", "over_po"))
    overpo = code(after.config, "over_po")
    assert after.held()["APINBOX_0014"] == [overpo]
    assert after.held()["APINBOX_0001"] == [overpo]
    assert "exceeds $1,000.00" in after.reasons("APINBOX_0001")
    assert "APINBOX_0011" in after.entered()


def test_vendor_type_limit_with_a_blank_vendor_type_holds(tmp_path) -> None:
    def blank(ws, col):
        ws.cell(row=row_of(ws, col("vendor_id"), "V1002"), column=col("vendor_type")).value = None
    (after,) = run_change(tmp_path, rules=limit(["Supplier: Equipment"], "5000.00"),
                          sheets={"vendors": blank})
    assert "V1002's Vendor Type is blank" in after.reasons("APINBOX_0010")


def test_vendor_type_limits_are_off_as_committed(base1) -> None:
    """The committed rules.yaml lists none, so the baseline above is the policy alone."""
    assert base1.config.rules.vendor_type_limits == []


@pytest.mark.parametrize("entry, error", [
    ({"vendor_types": ["Software"], "threshold": "100.00", "exception": "big_bill"},
     "not an exception_codes key"),
    ({"vendor_types": ["Software"], "threshold": 100.5, "exception": "other"}, "float"),
    ({"vendor_types": [], "threshold": "100.00", "exception": "other"}, "at least 1"),
])
def test_bad_vendor_type_limits_are_rejected(tmp_path, entry, error) -> None:
    raw = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    raw["vendor_type_limits"] = [entry]
    rules = tmp_path / "rules.yaml"
    rules.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match=error):
        load_config(RULES.parent / "settings.yaml", rules)
