"""Tests for the reference data loader (core/reference.py).

Part 1 runs against the real workbooks in ground_truth/. Part 2 builds small synthetic
workbooks in tmp_path, with headers and sheet names taken from settings.yaml.
"""

from __future__ import annotations

import copy
import json
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from openpyxl import Workbook, load_workbook

from ap_automation.config import Config, load_config
from ap_automation.core import reference as r
from ap_automation.core.reference import ReferenceDataError, ReferenceLoad, load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import HistoryBill, ReferenceData

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(SETTINGS, RULES)


@pytest.fixture(scope="module")
def loaded(config: Config) -> ReferenceLoad:
    return load_reference(config)


@pytest.fixture(scope="module")
def ref(loaded: ReferenceLoad) -> ReferenceData:
    return loaded.data


def _bill(ref: ReferenceData, bill_no: str) -> HistoryBill:
    (bill,) = [b for b in ref.history if b.bill_no == bill_no]
    return bill


# ===========================================================================
# Part 1: real workbooks
# ===========================================================================


@pytest.mark.snapshot
def test_counts_per_sheet(ref: ReferenceData) -> None:
    counts = {
        "entities": 11,
        "projects": 5,
        "departments": 16,
        "gl_intacct": 17,
        "gl_entrata": 10,
        "cost_codes": 14,
        "cost_types": 4,
        "vendors": 15,
        "allocation": 3,
        "periods": 4,
        "history": 25,
    }
    assert {name: len(getattr(ref, name)) for name in counts} == counts


def test_report_counts_and_skipped_rows(loaded: ReferenceLoad, config: Config) -> None:
    master, history = loaded.reports
    sheets = config.settings.inputs.master_data.sheets
    by_sheet = {s.sheet: s for s in master.sheets}
    alloc = by_sheet[sheets.allocation]
    assert alloc.rows_loaded == 3
    assert [(s.row, s.reason) for s in alloc.skipped] == [
        (5, "total row"),
        (7, "note below the table"),
    ]
    (bill_sheet,) = history.sheets
    assert bill_sheet.rows_loaded == 25
    assert [s.row for s in bill_sheet.skipped] == [28, 29, 30]
    assert all(s.reason == "note below the table" for s in bill_sheet.skipped)


@pytest.mark.snapshot
def test_inactive_vendor_loaded_but_not_active(
    loaded: ReferenceLoad, ref: ReferenceData, config: Config
) -> None:
    v = r.vendor(ref, "V1092")
    assert v is not None and v.status == "Inactive"
    assert not r.is_active_vendor(v, config.rules)
    assert "V1092" in r.all_vendors(ref)
    assert "V1092" not in r.active_vendors(ref, config.rules)
    assert "V1002" in r.active_vendors(ref, config.rules)  # the surviving record
    assert len(r.active_vendors(ref, config.rules)) == 14
    assert [w.key for w in loaded.warnings_for("inactive_vendor")] == ["V1092"]


def test_only_expected_warnings_on_real_data(loaded: ReferenceLoad) -> None:
    assert {w.kind for w in loaded.warnings} == {"inactive_vendor"}


def test_cost_codes_keep_leading_zeros(ref: ReferenceData) -> None:
    assert "01540" in ref.cost_codes
    assert "1540" not in ref.cost_codes
    assert r.allowed_cost_types(ref, "03300") == ["S", "M"]
    assert r.allowed_cost_types(ref, "06100") == ["S", "M", "E"]
    assert r.allowed_cost_types(ref, "99999") is None
    assert r.is_cost_type_allowed(ref, "01540", "O")
    assert not r.is_cost_type_allowed(ref, "01540", "S")
    assert _bill(ref, "CSS-87790").task_id == "01540"


def test_bank_last4_stays_text(ref: ReferenceData) -> None:
    assert ref.vendors["V1002"].bank_last4 == "0918"
    assert ref.vendors["V1092"].bank_last4 == "0918"


def test_ids_are_text(ref: ReferenceData) -> None:
    assert "2410315" in ref.projects and "241088" in ref.projects
    assert _bill(ref, "20417").vendor_id == "V1002"  # invoice number stays text
    assert all(isinstance(k, str) for k in ref.gl_intacct)
    assert ref.cost_types["S"].cogs_account == "51000"


@pytest.mark.snapshot
def test_allocation_sums_to_one(ref: ReferenceData) -> None:
    shares = {s.entity_id: s.fraction for s in ref.allocation}
    assert shares == {"HCM": Decimal("0.4"), "HPC": Decimal("0.35"), "HPM": Decimal("0.25")}
    assert sum(shares.values()) == 1
    assert all(isinstance(v, Decimal) for v in shares.values())


@pytest.mark.snapshot
def test_open_period_and_posting_date(ref: ReferenceData, config: Config) -> None:
    current = r.current_open_period(ref, config.rules)
    assert current.label == "October 2026"
    assert (current.start_date, current.end_date) == (date(2026, 10, 1), date(2026, 10, 31))
    assert r.period_status(ref, date(2026, 9, 30)) == "Closed"
    assert r.first_day_of_open_period(ref, config.rules) == date(2026, 10, 1)
    assert r.period_status(ref, date(2026, 10, 15)) == "Open"
    assert r.period_status(ref, date(2027, 1, 1)) is None


def test_history_money_is_exact_decimal(ref: ReferenceData) -> None:
    bill = _bill(ref, "55102")
    assert bill.gross_amount == Decimal("9697.59")
    assert bill.bill_total == Decimal("9697.59")
    assert str(bill.bill_total) == "9697.59"
    assert _bill(ref, "HPA-30954").gross_amount == Decimal("12326.40")
    assert _bill(ref, "GCP-0301").retainage == Decimal("-9600.00")
    for b in ref.history:
        for amount in (b.gross_amount, b.retainage, b.bill_total):
            assert isinstance(amount, Decimal)
            assert amount.as_tuple().exponent == -2


def test_footnote_rows_are_not_bills(ref: ReferenceData) -> None:
    assert all(b.record_id.startswith(("AP-", "EN-")) for b in ref.history)
    assert not any("extract" in b.record_id.casefold() for b in ref.history)


def test_history_dates_parsed(ref: ReferenceData) -> None:
    bill = _bill(ref, "55388")
    assert bill.bill_date == date(2026, 9, 30)
    assert bill.entered_on == date(2026, 10, 5)


def test_history_multiple_entity_and_entrata_invoice(ref: ReferenceData) -> None:
    allocated = _bill(ref, "LL-2026-1059")
    assert allocated.entity == "Multiple"
    assert allocated.project_id is None and allocated.task_id is None
    entrata = _bill(ref, "SGP-10861")
    assert entrata.doc_type == "Invoice" and entrata.system == "Entrata"
    assert entrata.primary_gl == "6200-0055"


def test_ledgerloop_coi_is_not_applicable(ref: ReferenceData, config: Config) -> None:
    fmt = config.settings.inputs.workbook_format
    ll = ref.vendors["V1008"]
    assert ll.coi_expiration is None
    assert ll.coi_note == "N/A"
    assert r.coi_status(ll, fmt) == "not_applicable"
    assert r.coi_not_applicable(ll, fmt)
    gulf = ref.vendors["V1001"]
    assert gulf.coi_expiration == date(2027, 3, 31)
    assert r.coi_status(gulf, fmt) == "date"
    assert not r.coi_not_applicable(gulf, fmt)


def test_vendor_flags(ref: ReferenceData) -> None:
    gulf = ref.vendors["V1001"]
    assert gulf.is_1099 is True and gulf.lien_waiver_required is True
    assert ref.vendors["V1002"].lien_waiver_required is False
    assert gulf.email is None  # no email column in the vendor master
    assert ref.vendors["V1008"].default_gl == "66025"
    assert ref.vendors["V1008"].owner_dept == "IT"


def test_gl_range_and_forbidden(ref: ReferenceData, config: Config) -> None:
    rules = config.rules
    assert r.gl_bounds("25000-25120") == (25000, 25120)
    assert r.gl_account(ref, "25010").acct_no == "25000-25120"
    assert r.is_gl_known(ref, "25120")
    assert not r.is_gl_known(ref, "25121")
    assert r.is_gl_forbidden(rules, "25010")
    assert r.is_gl_forbidden(rules, "20000")
    assert not r.is_gl_valid(ref, rules, "25010")
    assert not r.is_gl_valid(ref, rules, "20000")
    assert r.is_gl_valid(ref, rules, "51000")
    assert r.is_gl_valid(ref, rules, "20500")  # retainage payable is allowed
    assert not r.is_gl_valid(ref, rules, "99999")
    assert r.is_entrata_gl_valid(ref, "6200-0055")
    assert not r.is_entrata_gl_valid(ref, "51000")


def test_lookups(ref: ReferenceData, config: Config) -> None:
    assert r.project(ref, "241088").ap_posting_entity == "HPC"
    assert r.project(ref, "000000") is None
    assert r.entity(ref, "PGSIM").legal_name == "Pointe Grand Simpsonville, LLC"
    assert r.department(ref, "PRJ").name == "Projects & Compliance"
    assert r.cogs_account(ref, "O") == "54000"
    assert r.cogs_account(ref, "X") is None
    assert len(r.history_for_vendor(ref, "V1005")) == 4
    assert {b.bill_no for b in r.history_for_reference(ref, "PO2410315-008")} == {
        "PBS-601220",
        "PBS-602845",
        "PBS-603977",
    }
    assert len(r.history_for_reference(ref, " sa-pgsim-2026 ")) == 2
    assert r.category_for_status(config.rules.categories, "Stabilized Operations") == "stabilized"


def test_real_projects_have_no_system_conflict(ref: ReferenceData, config: Config) -> None:
    for pid in ref.projects:
        assert r.project_system_conflict(ref, config.rules.categories, pid) is None


@pytest.mark.snapshot
def test_one_log_event_per_workbook(config: Config, tmp_path: Path) -> None:
    log_path = tmp_path / "log.jsonl"
    load_reference(config, ExecutionLogger(log_path, "test-run"))
    events = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert [e["details"]["workbook"] for e in events] == [
        config.settings.inputs.master_data.path.name,
        config.settings.inputs.history.path.name,
    ]
    master, history = events
    assert master["step"] == r.LOG_STEP and master["result"] == "WARN"
    vendors = master["details"]["sheets"][config.settings.inputs.master_data.sheets.vendors]
    assert vendors["rows_loaded"] == 15
    assert master["details"]["warnings"][0]["kind"] == "inactive_vendor"
    assert history["result"] == "OK"
    bills = history["details"]["sheets"][config.settings.inputs.history.sheets.bill_history]
    assert bills["rows_loaded"] == 25 and bills["rows_skipped"] == 3


def _config_with_rules(tmp_path: Path, edit) -> Config:
    data = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    edit(data)
    path = tmp_path / "rules.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(SETTINGS, path)


def test_forbidden_gls_must_agree_with_usage_notes(tmp_path: Path) -> None:
    cfg = _config_with_rules(tmp_path, lambda d: d["gl"]["forbidden_accounts"].pop(0))
    with pytest.raises(ReferenceDataError) as exc:
        load_reference(cfg)
    assert "gl.forbidden_accounts" in str(exc.value)
    assert "20000" in str(exc.value)


def test_status_change_in_rules_raises_system_conflict(tmp_path: Path) -> None:
    def edit(d: dict[str, Any]) -> None:
        d["categories"]["stabilized"]["system"] = "Sage Intacct"

    cfg = _config_with_rules(tmp_path, edit)
    loaded = load_reference(cfg)
    conflicts = loaded.warnings_for("project_system_conflict")
    assert {w.key for w in conflicts} == {"310522", "3206040", "231138"}
    msg = r.project_system_conflict(loaded.data, cfg.rules.categories, "310522")
    assert msg is not None and "Entrata" in msg


def test_load_error_is_logged(tmp_path: Path) -> None:
    cfg = _config_with_rules(tmp_path, lambda d: d["gl"]["forbidden_accounts"].pop(0))
    log_path = tmp_path / "log.jsonl"
    with pytest.raises(ReferenceDataError):
        load_reference(cfg, ExecutionLogger(log_path, "test-run"))
    (event,) = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert event["result"] == "ERROR" and "forbidden_accounts" in event["details"]["error"]


# ===========================================================================
# Part 2: synthetic workbooks
# ===========================================================================


@dataclass(frozen=True)
class Fmt:
    """A cell value with an Excel number format."""

    value: Any
    number_format: str


def _master_rows() -> dict[str, list[dict[str, Any]]]:
    """A minimal master data set that satisfies rules.yaml."""
    return {
        "entities": [
            {"entity_id": e, "legal_name": f"{e} LLC", "role": "r", "entity_type": "t", "ap_system": s}
            for e, s in (("HCM", "Sage Intacct"), ("HPC", "Sage Intacct"), ("PGX", "Entrata"))
        ],
        "projects": [
            {
                "project_id": "241088",
                "name": "Build",
                "state": "GA",
                "owner_entity": "HCM",
                "ap_posting_entity": "HPC",
                "status": "Active Construction",
                "ap_system": "Sage Intacct",
                "approver": "PM",
            },
            {
                "project_id": "310522",
                "name": "Community",
                "state": "GA",
                "owner_entity": "PGX",
                "ap_posting_entity": "PGX",
                "status": "Stabilized Operations",
                "ap_system": "Entrata",
                "approver": "CM",
            },
        ],
        "departments": [
            {"department_id": "OPS", "name": "Operations", "primary_entity": "HPC"},
            {"department_id": "IT", "name": "IT", "primary_entity": "HCM"},
        ],
        "gl_intacct": [
            {"acct_no": "20000", "name": "AP", "account_type": "L", "system": "SI",
             "usage_notes": "System controlled. Never code here."},
            {"acct_no": "20500", "name": "Retainage", "account_type": "L", "system": "SI",
             "usage_notes": None},
            {"acct_no": "25000-25120", "name": "Due to", "account_type": "L", "system": "SI",
             "usage_notes": "System controlled."},
            {"acct_no": "51000", "name": "COGS S", "account_type": "E", "system": "SI",
             "usage_notes": None},
            {"acct_no": "54000", "name": "COGS O", "account_type": "E", "system": "SI",
             "usage_notes": None},
            {"acct_no": "65010", "name": "Consulting", "account_type": "E", "system": "SI",
             "usage_notes": None},
        ],
        "gl_entrata": [{"gl_account": "6200-0055", "name": "Landscaping"}],
        "cost_codes": [
            {"cost_code": "01540", "description": "Sanitation", "allowed_cost_types": "O"},
            {"cost_code": "22000", "description": "Plumbing", "allowed_cost_types": "S, O"},
        ],
        "cost_types": [
            {"cost_type_id": "S", "description": "Sub", "cogs_account": "51000"},
            {"cost_type_id": "O", "description": "Other", "cogs_account": "54000"},
        ],
        "vendors": [
            {
                "vendor_id": "V1",
                "name": "Vendor One",
                "status": "Active",
                "vendor_type": "Sub",
                "is_1099": "Y",
                "terms": "Net 30",
                "remit_address": "1 Main St",
                "phone": "(555) 555-0100",
                "bank_last4": "0918",
                "coi_expiration": datetime(2027, 3, 31),
                "w9_on_file": "Y",
                "lien_waiver_required": "N",
                "default_gl": None,
                "owner_dept": None,
                "notes": None,
            },
            {
                "vendor_id": "V2",
                "name": "Vendor Two",
                "status": "Active",
                "vendor_type": "Software",
                "is_1099": "N",
                "terms": "Net 30",
                "remit_address": "2 Main St",
                "phone": "(555) 555-0200",
                "bank_last4": "1234",
                "coi_expiration": None,  # blank: missing, not "not applicable"
                "w9_on_file": "Y",
                "lien_waiver_required": None,
                "default_gl": "65010",
                "owner_dept": "IT",
                "notes": None,
            },
        ],
        "allocation": [
            {"entity_id": "HCM", "fraction": 0.6},
            {"entity_id": "HPC", "fraction": 0.4},
        ],
        "periods": [
            {"label": "September 2026", "status": "Closed"},
            {"label": "October 2026", "status": "Open"},
        ],
    }


def _history_rows() -> list[dict[str, Any]]:
    return [
        {
            "record_id": "AP-1",
            "system": "Sage Intacct",
            "vendor_id": "V1",
            "vendor_name": "Vendor One",
            "bill_no": "INV-1",
            "doc_type": "Bill",
            "bill_date": "2026-09-30",
            "entity": "HPC",
            "project_id": "241088",
            "task_id": "01540",
            "cost_type_id": "O",
            "primary_gl": "54000",
            "reference": "PO241088-001",
            "gross_amount": 1240.1,
            "retainage": 0,
            "bill_total": 1240.1,
            "status": "Paid",
            "entered_on": datetime(2026, 10, 2),
        }
    ]


def _write_sheet(ws, headers: dict[str, str], rows: list[dict[str, Any]], extra: list[list[Any]]):
    ws.append(list(headers.values()))
    for row in rows:
        ws.append([_plain(row.get(f)) for f in headers])
        for col, f in enumerate(headers, start=1):
            if isinstance(row.get(f), Fmt):
                ws.cell(row=ws.max_row, column=col).number_format = row[f].number_format
    for line in extra:
        ws.append(line)


def _plain(value: Any) -> Any:
    return value.value if isinstance(value, Fmt) else value


def _write_master(
    path: Path,
    cfg: Config,
    rows: dict[str, list[dict[str, Any]]],
    extra: dict[str, list[list[Any]]] | None = None,
    drop: tuple[str, str] | None = None,
) -> Path:
    layout = cfg.settings.inputs.master_data
    extra = extra if extra is not None else {"allocation": [["Total", 1], [], ["A note."]]}
    wb = Workbook()
    wb.remove(wb.active)
    for sheet_key, sheet_rows in rows.items():
        headers = getattr(layout.columns, sheet_key).headers()
        if drop and drop[0] == sheet_key:
            headers = {f: h for f, h in headers.items() if f != drop[1]}
        _write_sheet(
            wb.create_sheet(getattr(layout.sheets, sheet_key)),
            headers,
            sheet_rows,
            extra.get(sheet_key, []),
        )
    wb.save(path)
    return path


def _write_history(
    path: Path, cfg: Config, rows: list[dict[str, Any]], extra: list[list[Any]] | None = None
) -> Path:
    layout = cfg.settings.inputs.history
    wb = Workbook()
    ws = wb.active
    ws.title = layout.sheets.bill_history
    _write_sheet(ws, layout.columns.bill_history.headers(), rows, extra or [[], ["Footnote."]])
    wb.save(path)
    return path


def _load(
    tmp_path: Path,
    cfg: Config,
    master: dict[str, list[dict[str, Any]]] | None = None,
    history: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> ReferenceLoad:
    master_path = _write_master(tmp_path / "master.xlsx", cfg, master or _master_rows(), **kwargs)
    history_path = _write_history(tmp_path / "history.xlsx", cfg, history or _history_rows())
    return load_reference(cfg, master_path=master_path, history_path=history_path)


def test_synthetic_workbook_loads(tmp_path: Path, config: Config) -> None:
    loaded = _load(tmp_path, config)
    ref = loaded.data
    assert set(ref.cost_codes) == {"01540", "22000"}
    assert ref.vendors["V1"].coi_expiration == date(2027, 3, 31)  # date object cell
    assert ref.vendors["V2"].coi_expiration is None
    assert r.coi_status(ref.vendors["V2"], config.settings.inputs.workbook_format) == "missing"
    assert ref.vendors["V2"].lien_waiver_required is None
    (bill,) = ref.history
    assert bill.gross_amount == Decimal("1240.10")
    assert bill.bill_date == date(2026, 9, 30)  # text date
    assert bill.entered_on == date(2026, 10, 2)  # date object
    assert loaded.warnings == []


def test_missing_column_fails_with_clear_message(tmp_path: Path, config: Config) -> None:
    header = config.settings.inputs.master_data.columns.vendors.phone
    sheet = config.settings.inputs.master_data.sheets.vendors
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, drop=("vendors", "phone"))
    msg = str(exc.value)
    assert f"sheet '{sheet}'" in msg
    assert f"'{header}'" in msg
    assert "inputs.master_data.columns.vendors.phone" in msg


def test_missing_sheet_fails(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    del rows["periods"]
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, master=rows)
    assert f"sheet '{config.settings.inputs.master_data.sheets.periods}' not found" in str(exc.value)


def test_renamed_column_is_a_config_edit(tmp_path: Path) -> None:
    data = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    data["project_root"] = str(REPO_ROOT)
    data["inputs"]["master_data"]["columns"]["vendors"]["phone"] = "Phone Number"
    settings = tmp_path / "settings.yaml"
    settings.write_text(yaml.safe_dump(data), encoding="utf-8")
    cfg = load_config(settings, RULES)
    loaded = _load(tmp_path, cfg)
    assert loaded.data.vendors["V1"].phone == "(555) 555-0100"


def test_columns_found_by_header_not_position(tmp_path: Path, config: Config) -> None:
    """Reversed column order and different header case still load."""
    layout = config.settings.inputs.master_data
    path = _write_master(tmp_path / "master.xlsx", config, _master_rows())
    wb = load_workbook(path)
    ws = wb[layout.sheets.cost_codes]
    rows = [list(reversed(row)) for row in ws.iter_rows(values_only=True)]
    rows[0] = [f"  {str(h).upper()} " for h in rows[0]]
    ws.delete_rows(1, ws.max_row)
    for row in rows:
        ws.append(row)
    wb.save(path)
    history = _write_history(tmp_path / "history.xlsx", config, _history_rows())
    ref = load_reference(config, master_path=path, history_path=history).data
    assert r.allowed_cost_types(ref, "22000") == ["S", "O"]


def test_numeric_cost_code_with_zero_pad_format(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["cost_codes"][0]["cost_code"] = Fmt(1540, "00000")  # shows as 01540 in Excel
    rows["cost_codes"][1]["cost_code"] = 22000.0  # float from Excel, no ".0"
    ref = _load(tmp_path, config, master=rows).data
    assert set(ref.cost_codes) == {"01540", "22000"}


def test_numeric_history_cost_code_that_lost_its_zero_fails(
    tmp_path: Path, config: Config
) -> None:
    history = _history_rows()
    history[0]["task_id"] = 1540  # General format: leading zero lost
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, history=history)
    msg = str(exc.value)
    assert config.settings.inputs.history.columns.bill_history.task_id in msg
    assert "'1540'" in msg and "leading zeros" in msg


def test_text_history_id_not_in_master_is_a_warning(tmp_path: Path, config: Config) -> None:
    history = _history_rows()
    history[0]["task_id"] = "09999"
    loaded = _load(tmp_path, config, history=history)
    (w,) = loaded.warnings_for("history_unmatched_id")
    assert w.key == "AP-1" and "09999" in w.message


def test_numeric_bank_last4(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["vendors"][0]["bank_last4"] = Fmt(918, "0000")
    assert _load(tmp_path, config, master=rows).data.vendors["V1"].bank_last4 == "0918"

    rows["vendors"][0]["bank_last4"] = 918  # zero lost, no format to restore it
    loaded = _load(tmp_path, config, master=rows)
    assert loaded.data.vendors["V1"].bank_last4 is None  # unknown, never "0918" by guess
    (w,) = loaded.warnings_for("vendor_data_unreadable", "V1")
    assert w.field == "bank_last4"
    assert config.settings.inputs.master_data.columns.vendors.bank_last4 in w.message


def test_not_applicable_coi(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["vendors"][1]["coi_expiration"] = "n/a"
    v = _load(tmp_path, config, master=rows).data.vendors["V2"]
    fmt = config.settings.inputs.workbook_format
    assert v.coi_expiration is None and v.coi_note == "n/a" and r.coi_not_applicable(v, fmt)


def test_unreadable_vendor_flag_is_a_warning(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["vendors"][0]["lien_waiver_required"] = "maybe"
    loaded = _load(tmp_path, config, master=rows)
    assert loaded.data.vendors["V1"].lien_waiver_required is None  # unknown: rule must hold
    (w,) = loaded.warnings_for("vendor_data_unreadable", "V1")
    assert w.field == "lien_waiver_required" and "maybe" in w.message


def test_bad_required_vendor_field_still_fails(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["vendors"][0]["vendor_id"] = None
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, master=rows)
    assert config.settings.inputs.master_data.columns.vendors.vendor_id in str(exc.value)


def test_bad_date_text_in_history_fails(tmp_path: Path, config: Config) -> None:
    history = _history_rows()
    history[0]["bill_date"] = "soon"
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, history=history)
    assert "'soon' is not a date" in str(exc.value)


def test_allocation_not_summing_to_one_fails(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["allocation"][1]["fraction"] = 0.3
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, master=rows)
    msg = str(exc.value)
    assert config.settings.inputs.master_data.sheets.allocation in msg
    assert "sum to 0.9" in msg


def test_allocation_total_row_disagreeing_is_a_warning(tmp_path: Path, config: Config) -> None:
    loaded = _load(tmp_path, config, extra={"allocation": [["Total", 0.9]]})
    (w,) = loaded.warnings_for("allocation_total")
    assert "0.9" in w.message


def test_allocation_percent_text(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["allocation"][0]["fraction"] = "60%"
    rows["allocation"][1]["fraction"] = "40%"
    shares = _load(tmp_path, config, master=rows).data.allocation
    assert [s.fraction for s in shares] == [Decimal("0.6"), Decimal("0.4")]


def test_data_below_the_table_fails(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    with pytest.raises(ReferenceDataError) as exc:
        _load(
            tmp_path,
            config,
            master=rows,
            extra={"allocation": [[], ["HPM", 0.1]]},
        )
    assert "below the end of the table" in str(exc.value)


def test_project_entity_must_exist(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["projects"][0]["owner_entity"] = "NOPE"
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, master=rows)
    assert "241088" in str(exc.value) and "'NOPE'" in str(exc.value)


def test_cost_type_cogs_account_must_exist(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["cost_types"][0]["cogs_account"] = "59999"
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, master=rows)
    assert "COGS account '59999'" in str(exc.value)


def test_ap_system_disagreement_is_recorded(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["projects"][0]["ap_system"] = "Entrata"  # status is Active Construction
    loaded = _load(tmp_path, config, master=rows)
    (w,) = loaded.warnings_for("project_system_conflict")
    assert w.key == "241088"
    assert r.project_system_conflict(loaded.data, config.rules.categories, "241088") == w.message


def test_inactive_vendor_is_kept_and_warned(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["vendors"][1]["status"] = "Inactive"
    loaded = _load(tmp_path, config, master=rows)
    assert "V2" in loaded.data.vendors
    assert "V2" not in r.active_vendors(loaded.data, config.rules)
    assert [w.key for w in loaded.warnings_for("inactive_vendor")] == ["V2"]


def test_duplicate_id_fails(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["vendors"].append(copy.deepcopy(rows["vendors"][0]))
    with pytest.raises(ReferenceDataError) as exc:
        _load(tmp_path, config, master=rows)
    assert "duplicate" in str(exc.value) and "'V1'" in str(exc.value)


def test_period_label_stored_as_date(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["periods"][1]["label"] = datetime(2026, 10, 1)  # Excel turned the text into a date
    ref = _load(tmp_path, config, master=rows).data
    assert r.current_open_period(ref, config.rules).label == "October 2026"


def test_no_open_period_warns_and_lookup_raises(tmp_path: Path, config: Config) -> None:
    rows = _master_rows()
    rows["periods"][1]["status"] = "Closed"
    loaded = _load(tmp_path, config, master=rows)
    assert loaded.warnings_for("open_periods")
    with pytest.raises(ReferenceDataError):
        r.first_day_of_open_period(loaded.data, config.rules)


def test_money_with_fraction_of_cent_is_rounded_and_warned(tmp_path: Path, config: Config) -> None:
    history = _history_rows()
    history[0]["gross_amount"] = 1240.105
    history[0]["bill_total"] = 1240.105
    loaded = _load(tmp_path, config, history=history)
    assert loaded.data.history[0].gross_amount == Decimal("1240.11")  # ROUND_HALF_UP
    assert len(loaded.warnings_for("amount_rounded")) == 2


# ===========================================================================
# Part 3: rehearsing live master-data changes on copies of the real workbooks
# ===========================================================================


def _real_copies(tmp_path: Path, config: Config) -> tuple[Path, Path]:
    """Copies of the real workbooks in tmp_path; the originals are never opened for writing."""
    master = shutil.copy(config.settings.inputs.master_data.path, tmp_path / "master_copy.xlsx")
    history = shutil.copy(config.settings.inputs.history.path, tmp_path / "history_copy.xlsx")
    return Path(master), Path(history)


def _edit(path: Path, config: Config, sheet_key: str, edit) -> None:
    """Open a copy, call edit(ws, col) where col(field) is the column number by header."""
    layout = config.settings.inputs.master_data
    wb = load_workbook(path)
    ws = wb[getattr(layout.sheets, sheet_key)]
    headers = getattr(layout.columns, sheet_key).headers()
    index = {str(c.value).strip(): c.column for c in ws[1] if c.value is not None}

    def col(field: str) -> int:
        return index[headers[field]]

    edit(ws, col)
    wb.save(path)


def _row_of(ws, column: int, value: str) -> int:
    (cells,) = ws.iter_cols(min_col=column, max_col=column)
    (row,) = [c.row for c in cells if c.value == value]
    return row


def _load_copies(config: Config, master: Path, history: Path) -> ReferenceLoad:
    return load_reference(config, master_path=master, history_path=history)


@pytest.mark.snapshot
def test_rehearsal_add_active_vendor(tmp_path: Path, config: Config) -> None:
    master, history = _real_copies(tmp_path, config)
    new = {
        "vendor_id": "V1015",
        "name": "Palmetto Roofing Co",
        "status": "Active",
        "vendor_type": "Subcontractor",
        "is_1099": "Y",
        "terms": "Net 30",
        "remit_address": "12 King St, Columbia, SC 29201",
        "phone": "(803) 555-0199",
        "bank_last4": "0072",
        "coi_expiration": "2027-08-31",
        "w9_on_file": "Y",
        "lien_waiver_required": "Y",
    }

    def edit(ws, col) -> None:
        row = ws.max_row + 1
        for name, value in new.items():
            ws.cell(row=row, column=col(name)).value = value

    _edit(master, config, "vendors", edit)
    loaded = _load_copies(config, master, history)
    v = loaded.data.vendors["V1015"]
    assert v.bank_last4 == "0072" and v.coi_expiration == date(2027, 8, 31)
    assert v.lien_waiver_required is True
    assert "V1015" in r.active_vendors(loaded.data, config.rules)
    assert len(loaded.data.vendors) == 16
    assert {w.kind for w in loaded.warnings} == {"inactive_vendor"}  # nothing new


@pytest.mark.parametrize("new_coi", ["2026-10-31", datetime(2026, 10, 31)])
def test_rehearsal_change_vendor_coi_date(tmp_path: Path, config: Config, new_coi) -> None:
    master, history = _real_copies(tmp_path, config)

    def edit(ws, col) -> None:
        ws.cell(row=_row_of(ws, col("vendor_id"), "V1003"), column=col("coi_expiration")).value = (
            new_coi
        )

    _edit(master, config, "vendors", edit)
    loaded = _load_copies(config, master, history)
    assert loaded.data.vendors["V1003"].coi_expiration == date(2026, 10, 31)
    assert {w.kind for w in loaded.warnings} == {"inactive_vendor"}


def test_rehearsal_change_allocation_to_50_30_20(tmp_path: Path, config: Config) -> None:
    master, history = _real_copies(tmp_path, config)
    new = {"HCM": 0.5, "HPC": 0.3, "HPM": 0.2}

    def edit(ws, col) -> None:
        for entity_id, share in new.items():
            ws.cell(row=_row_of(ws, col("entity_id"), entity_id), column=col("fraction")).value = (
                share
            )

    _edit(master, config, "allocation", edit)
    loaded = _load_copies(config, master, history)
    shares = {s.entity_id: s.fraction for s in loaded.data.allocation}
    assert shares == {"HCM": Decimal("0.5"), "HPC": Decimal("0.3"), "HPM": Decimal("0.2")}
    assert {w.kind for w in loaded.warnings} == {"inactive_vendor"}  # Total row still 1


@pytest.mark.snapshot
def test_rehearsal_allocation_typo_still_stops_the_load(tmp_path: Path, config: Config) -> None:
    master, history = _real_copies(tmp_path, config)

    def edit(ws, col) -> None:
        ws.cell(row=_row_of(ws, col("entity_id"), "HPM"), column=col("fraction")).value = 0.1

    _edit(master, config, "allocation", edit)
    with pytest.raises(ReferenceDataError) as exc:
        _load_copies(config, master, history)
    assert "sum to 0.85" in str(exc.value)


@pytest.mark.snapshot
def test_rehearsal_pending_coi_does_not_stop_the_load(tmp_path: Path, config: Config) -> None:
    master, history = _real_copies(tmp_path, config)

    def edit(ws, col) -> None:
        ws.cell(row=_row_of(ws, col("vendor_id"), "V1010"), column=col("coi_expiration")).value = (
            "pending"
        )

    _edit(master, config, "vendors", edit)
    loaded = _load_copies(config, master, history)
    fmt = config.settings.inputs.workbook_format
    tri = loaded.data.vendors["V1010"]
    assert tri.coi_expiration is None and tri.coi_note == "pending"
    assert r.coi_status(tri, fmt) == "unreadable"  # not "not_applicable", not a date
    assert not r.coi_not_applicable(tri, fmt)
    (w,) = loaded.warnings_for("vendor_data_unreadable")
    assert (w.key, w.field) == ("V1010", "coi_expiration") and "pending" in w.message
    # Only that vendor is affected.
    assert r.coi_status(loaded.data.vendors["V1008"], fmt) == "not_applicable"
    assert r.coi_status(loaded.data.vendors["V1001"], fmt) == "date"
    assert "V1010" in r.active_vendors(loaded.data, config.rules)
    assert len(loaded.data.vendors) == 15


def test_rehearsal_duplicate_vendor_still_stops_the_load(tmp_path: Path, config: Config) -> None:
    master, history = _real_copies(tmp_path, config)

    def edit(ws, col) -> None:
        source = _row_of(ws, col("vendor_id"), "V1001")
        target = ws.max_row + 1
        for c in ws[source]:
            ws.cell(row=target, column=c.column).value = c.value

    _edit(master, config, "vendors", edit)
    with pytest.raises(ReferenceDataError) as exc:
        _load_copies(config, master, history)
    assert "duplicate" in str(exc.value) and "'V1001'" in str(exc.value)


@pytest.mark.snapshot
def test_rehearsal_leaves_originals_untouched(config: Config) -> None:
    """Runs last in this module: the real workbooks still load with the original values."""
    ref = load_reference(config).data
    assert ref.vendors["V1010"].coi_expiration == date(2026, 9, 15)
    assert ref.vendors["V1003"].coi_expiration == date(2026, 12, 31)
    assert "V1015" not in ref.vendors
    assert {s.entity_id: s.fraction for s in ref.allocation}["HCM"] == Decimal("0.4")
