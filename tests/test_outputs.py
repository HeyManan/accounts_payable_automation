"""Tests for the output writers (core/outputs.py). No test calls the LLM.

Decisions are built from the committed extraction fixtures with the existing modules, the way
the pipeline (Task 11) will: match, rule checks, duplicate check, summary, then coding for a
document that passed. Batch 01 documents 0001-0014 (a subset) are decided in file order, so
each one sees the documents decided before it.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from ap_automation.config import Config, load_config
from ap_automation.core import coding as cd
from ap_automation.core import dedupe as dd
from ap_automation.core import match as mt
from ap_automation.core import outputs as out
from ap_automation.core import rules as rl
from ap_automation.core.ledger import make_record
from ap_automation.core.po_index import sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import Decision, Ledger, PurchaseDocIndex, ReferenceData
from tests.test_rules import RULES, SETTINGS, extraction

D = Decimal
T0 = datetime(2026, 10, 15, tzinfo=timezone.utc)
ENTERED = ["0002", "0003", "0008", "0010", "0011", "0014"]
HELD = ["0001", "0004", "0006", "0009"]
NAMES = sorted(ENTERED + HELD)


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(SETTINGS, RULES)


@pytest.fixture(scope="module")
def ref(config: Config) -> ReferenceData:
    return load_reference(config).data


@pytest.fixture(scope="module")
def index(config: Config, ref: ReferenceData, tmp_path_factory) -> PurchaseDocIndex:
    path = tmp_path_factory.mktemp("reference") / config.settings.outputs.po_index_file
    return sync_po_index(config, ref, index_path=path).index


def decide(names: list[str], ref: ReferenceData, index: PurchaseDocIndex,
           config: Config) -> dict[str, Decision]:
    """What the pipeline will do per document (test helper; Task 11 builds the real one)."""
    prior = dd.PriorDocuments.build(ref, Ledger(), config)
    decisions: dict[str, Decision] = {}
    for name in names:
        e = extraction(name)
        invoice = e.invoice
        assert invoice is not None
        m = mt.match_invoice(invoice, ref, index, config)
        dup = dd.check_duplicate(e, m, prior, config)
        checks = [*rl.run_checks(e, m, ref, index, prior.for_document(invoice, m), config), dup]
        s = rl.summarize(checks, config.rules)
        coded = None if s.held else cd.code_document(invoice, m, ref, index, config)
        decisions[name] = Decision(
            supdoc_id=cd.supdoc_id(invoice), source_file=invoice.source_file,
            vendor_id=m.vendor_id, vendor_name=invoice.vendor.name,
            invoice_no=invoice.invoice_no, amount=invoice.total, doc_type=invoice.doc_type,
            category=m.category, system=m.system,
            status="HELD" if s.held else "ENTERED", checks=checks, routes=s.routes,
            confidence=s.confidence, confidence_reason=s.confidence_reason,
            approvers=coded.approvers if coded else [],
            approval_basis=coded.approval_basis if coded else [],
            bill_lines=coded.bill_lines if coded else [],
            entrata_rows=coded.entrata_rows if coded else [],
            info_notes=s.info, match=m,
        )
        prior = prior.plus_run(make_record(
            e, m, "HELD" if s.held else "ENTERED", s.exception_keys, run_id="R1",
            supdoc_id=cd.supdoc_id(invoice), config=config, recorded_at=T0))
    return decisions


@pytest.fixture(scope="module")
def decisions(ref, index, config) -> dict[str, Decision]:
    return decide(NAMES, ref, index, config)


@pytest.mark.snapshot
def test_fixture_decisions_enter_the_expected_documents(decisions) -> None:
    """Today's result on the fixtures (kept out of the fixture, so that a rule change fails
    only the tests that pin a value, not every writer test)."""
    assert [n for n in NAMES if decisions[n].status == "ENTERED"] == ENTERED


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def header_of(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as fh:
        return next(csv.reader(fh))


@pytest.fixture(scope="module")
def written(decisions, ref, config, tmp_path_factory) -> dict[str, Any]:
    run_dir = tmp_path_factory.mktemp("run") / "R1"
    log = ExecutionLogger(run_dir / config.settings.logging.execution_log_file, "R1")
    # shuffled: the writer puts documents in SUPDOC_ID order itself
    paths = out.write_outputs(list(reversed(decisions.values())), run_dir, config, ref, log)
    files = config.settings.outputs.files
    return dict(run_dir=run_dir, paths=paths, log=log.path,
                intacct=run_dir / files.intacct_import, entrata=run_dir / files.entrata_handoff,
                exceptions=run_dir / files.exception_log, approvals=run_dir / files.approvals,
                xlsx=run_dir / files.filled_template)


def template_headers(config: Config, sheet: str) -> list[str]:
    wb = openpyxl.load_workbook(config.settings.inputs.import_template.path, read_only=True)
    try:
        return [c.value for c in next(wb[sheet].iter_rows(max_row=1)) if c.value is not None]
    finally:
        wb.close()


def rows_for(rows: list[dict[str, str]], column: str, value: str) -> list[dict[str, str]]:
    return [r for r in rows if r[column] == value]


# ---------------------------------------------------------------------------
# Sage Intacct import
# ---------------------------------------------------------------------------


def test_intacct_header_is_the_template_header(written, config) -> None:
    sheet = config.settings.inputs.import_template.sheets.intacct_import
    assert header_of(written["intacct"]) == template_headers(config, sheet)


@pytest.mark.snapshot
def test_intacct_rows_in_document_order(written, decisions) -> None:
    rows = read_csv(written["intacct"])
    intacct_docs = [d for d in decisions.values() if d.bill_lines]
    assert len(rows) == sum(len(d.bill_lines) for d in intacct_docs)
    supdocs = [r["SUPDOC_ID"] for r in rows]
    assert supdocs == sorted(supdocs)
    assert list(dict.fromkeys(supdocs)) == [
        "APINBOX_0002", "APINBOX_0003", "APINBOX_0010", "APINBOX_0011", "APINBOX_0014"]
    for supdoc in set(supdocs):  # LINE_NO 1, 2, 3 within each bill
        assert [int(r["LINE_NO"]) for r in rows_for(rows, "SUPDOC_ID", supdoc)] == list(
            range(1, supdocs.count(supdoc) + 1))
    assert "APINBOX_0008" not in supdocs  # stabilized: Entrata only


@pytest.mark.snapshot
def test_0003_pay_app_two_lines_with_header_repeated(written) -> None:
    rows = rows_for(read_csv(written["intacct"]), "SUPDOC_ID", "APINBOX_0003")
    assert [(r["LINE_NO"], r["ACCT_NO"], r["AMOUNT"]) for r in rows] == [
        ("1", "51000", "148500.00"), ("2", "20500", "-14850.00")]
    header = ["BILL_NO", "DOC_TYPE", "VENDOR_ID", "BILL_DATE", "GL_POSTING_DATE", "DUE_DATE",
              "TERM_NAME", "REFERENCE_NO", "DESCRIPTION", "SUPDOC_ID"]
    assert {tuple(r[h] for h in header) for r in rows} == {(
        "GCP-0303", "Bill", "V1001", "09/30/2026", "10/01/2026", "10/30/2026", "Net 30",
        "SC2410315-03", "Gulfline Concrete Pay App 3 Pointe Grand Columbia", "APINBOX_0003")}
    assert {(r["PROJECT_ID"], r["TASK_ID"], r["COST_TYPE_ID"]) for r in rows} == {
        ("2410315", "03300", "S")}


def test_0011_credit_is_a_negative_adjustment(written) -> None:
    (row,) = rows_for(read_csv(written["intacct"]), "SUPDOC_ID", "APINBOX_0011")
    assert (row["DOC_TYPE"], row["AMOUNT"]) == ("Adjustment", "-2160.00")
    assert row["DUE_DATE"] == row["BILL_DATE"]


@pytest.mark.snapshot
def test_amounts_are_plain_two_decimal_numbers(written) -> None:
    rows = read_csv(written["intacct"])
    ledgerloop = rows_for(rows, "SUPDOC_ID", "APINBOX_0002")
    assert "1271.29" in [r["AMOUNT"] for r in ledgerloop]
    for r in rows:
        amount = r["AMOUNT"]
        assert "," not in amount and "$" not in amount
        assert D(amount).as_tuple().exponent == -2 and amount == format(D(amount), "f")


def test_dates_are_mm_dd_yyyy(written) -> None:
    for r in read_csv(written["intacct"]):
        for col in ("BILL_DATE", "GL_POSTING_DATE", "DUE_DATE"):
            datetime.strptime(r[col], "%m/%d/%Y")
            assert len(r[col]) == 10


def test_conditional_fields_blank_for_corporate(written) -> None:
    for r in rows_for(read_csv(written["intacct"]), "SUPDOC_ID", "APINBOX_0002"):
        assert (r["PROJECT_ID"], r["TASK_ID"], r["COST_TYPE_ID"]) == ("", "", "")


def test_csv_values_equal_the_bill_lines(written, decisions, config) -> None:
    rows = read_csv(written["intacct"])
    lines = [ln for n in sorted(decisions) for ln in decisions[n].bill_lines]
    expected = [{h: out.cell_text(getattr(ln, out.field_name(h)), config.settings)
                 for h in rows[0]} for ln in lines]
    assert rows == expected


# ---------------------------------------------------------------------------
# Entrata handoff
# ---------------------------------------------------------------------------


def test_entrata_has_0008(written, config) -> None:
    sheet = config.settings.inputs.import_template.sheets.entrata_handoff
    assert header_of(written["entrata"]) == template_headers(config, sheet)
    (row,) = read_csv(written["entrata"])
    assert (row["SUPDOC_ID"], row["Entrata GL"], row["Amount"]) == (
        "APINBOX_0008", "6200-0085", "1475.00")
    assert row["Post Month"].endswith("/01/2026") and row["Owner Entity"] == "PGATH"


def test_entrata_split_rows_stay_separate(ref, index, config, tmp_path) -> None:
    (sterling,) = decide(["0006"], ref, index, config).values()  # held for BANKCHG
    assert sterling.status == "HELD"
    coded = cd.code_document(extraction("0006").invoice, sterling.match, ref, index, config)
    entered = sterling.model_copy(update=dict(
        status="ENTERED", checks=[], routes=[], approvers=coded.approvers,
        entrata_rows=coded.entrata_rows))
    out.write_outputs([entered], tmp_path, config, ref)
    rows = read_csv(tmp_path / config.settings.outputs.files.entrata_handoff)
    assert [(r["Entrata GL"], r["Amount"]) for r in rows] == [
        (r.entrata_gl, out.money_text(r.amount)) for r in coded.entrata_rows]
    assert len(rows) == 2


# ---------------------------------------------------------------------------
# Exception log
# ---------------------------------------------------------------------------


def log_columns(config: Config) -> dict[str, str]:
    return config.settings.reports.exception_log_columns


@pytest.mark.snapshot
def test_exception_log_one_row_per_held_document(written, config) -> None:
    c = log_columns(config)
    rows = read_csv(written["exceptions"])
    assert header_of(written["exceptions"]) == list(c.values())
    held = [r for r in rows if r[c["status"]] == "HOLD"]
    assert [r[c["source_file"]] for r in held] == [f"APINBOX_{n}.pdf" for n in HELD]
    codes = {r[c["source_file"]]: r[c["exception_codes"]] for r in held}
    assert codes == {"APINBOX_0001.pdf": "OVERPO", "APINBOX_0004.pdf": "NEWVEND; OTHER",
                     "APINBOX_0006.pdf": "BANKCHG", "APINBOX_0009.pdf": "UNAPPCO; LIEN"}


@pytest.mark.snapshot
def test_0004_new_vendor_shows_the_printed_name(written, decisions, config) -> None:
    c = log_columns(config)
    (row,) = rows_for(read_csv(written["exceptions"]), c["source_file"], "APINBOX_0004.pdf")
    d = decisions["0004"]
    assert row[c["vendor_id"]] == "" and row[c["vendor_name"]] == d.vendor_name
    assert row[c["invoice_no"]] == d.invoice_no
    assert row[c["amount"]] == out.money_text(d.amount)
    reasons = row[c["reasons"]]
    assert reasons.startswith("NEWVEND: ") and "; OTHER: " in reasons
    assert row[c["primary_route"]] == config.rules.exception_codes.new_vendor.route
    assert row[c["routes"]] == "; ".join(d.routes)
    assert row[c["confidence"]] == d.confidence and row[c["confidence_reason"]]


def test_0009_reasons_in_route_priority_order(written, config) -> None:
    c = log_columns(config)
    (row,) = rows_for(read_csv(written["exceptions"]), c["source_file"], "APINBOX_0009.pdf")
    reasons = row[c["reasons"]]
    assert reasons.index("UNAPPCO: ") < reasons.index("LIEN: ")
    codes = config.rules.exception_codes
    assert row[c["primary_route"]] == codes.unapproved_change_order.route
    assert row[c["routes"]] == "; ".join(
        [codes.unapproved_change_order.route, codes.lien_waiver_missing.route])
    assert row[c["vendor_name"]] == "Summit Framing Group LLC"  # vendor master name


@pytest.mark.snapshot
def test_0014_bill_to_correction_is_an_info_row(written, config) -> None:
    c = log_columns(config)
    rows = read_csv(written["exceptions"])
    info = [r for r in rows if r[c["status"]] == "INFO"]
    assert [r[c["source_file"]] for r in info] == ["APINBOX_0014.pdf"]
    (row,) = info
    assert row[c["exception_codes"]] == "" and row[c["primary_route"]] == ""
    assert "Hillpointe, LLC" in row[c["reasons"]] and "HPC" in row[c["reasons"]]
    assert len(rows) == len(HELD) + 1  # clean entered documents get no row


def test_previously_held_note_is_an_info_row(decisions, ref, config, tmp_path) -> None:
    d = decisions["0002"].model_copy(update={"info_notes": ["previously held in run R0 for NOPO"]})
    out.write_outputs([d], tmp_path, config, ref)
    c = log_columns(config)
    (row,) = read_csv(tmp_path / config.settings.outputs.files.exception_log)
    assert (row[c["status"]], row[c["reasons"]]) == ("INFO", "previously held in run R0 for NOPO")


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------


@pytest.mark.snapshot
def test_approvals_one_row_per_entered_document(written, config) -> None:
    c = config.settings.reports.approvals_columns
    rows = read_csv(written["approvals"])
    assert header_of(written["approvals"]) == list(c.values())
    assert [r[c["source_file"]] for r in rows] == [f"APINBOX_{n}.pdf" for n in ENTERED]
    systems = {r[c["source_file"]]: r[c["system"]] for r in rows}
    assert systems["APINBOX_0008.pdf"] == "Entrata"
    assert systems["APINBOX_0003.pdf"] == "Sage Intacct"


@pytest.mark.snapshot
def test_0003_approvers_and_basis(written, config) -> None:
    c = config.settings.reports.approvals_columns
    (row,) = rows_for(read_csv(written["approvals"]), c["source_file"], "APINBOX_0003.pdf")
    assert row[c["approvers"]] == "Project Manager, Pointe Grand Columbia; VP Construction"
    assert "gross work $148,500.00 exceeds $100,000.00" in row[c["approval_basis"]]
    assert (row[c["doc_type"]], row[c["category"]], row[c["amount"]], row[c["vendor_id"]]) == (
        "Pay Application", "Construction", "133650.00", "V1001")


def test_credit_goes_to_ap_manager_without_basis(written, config) -> None:
    c = config.settings.reports.approvals_columns
    (row,) = rows_for(read_csv(written["approvals"]), c["source_file"], "APINBOX_0011.pdf")
    assert row[c["approvers"]] == config.rules.approvals.vendor_credit.primary.title
    assert row[c["approval_basis"]] == "" and row[c["doc_type"]] == "Credit Memo"


# ---------------------------------------------------------------------------
# Files, encoding, the filled template, the log
# ---------------------------------------------------------------------------


def test_every_file_is_utf8_and_listed(written, config) -> None:
    files = config.settings.outputs.files
    assert [p.name for p in written["paths"]] == [
        files.intacct_import, files.entrata_handoff, files.exception_log, files.approvals,
        files.filled_template]
    for p in written["paths"][:4]:
        p.read_bytes().decode("utf-8")
    assert sorted(p.name for p in written["run_dir"].iterdir()) == sorted(
        [*(p.name for p in written["paths"]), config.settings.logging.execution_log_file])


def test_non_ascii_text_round_trips(decisions, ref, config, tmp_path) -> None:
    d = decisions["0002"]
    lines = [ln.model_copy(update={"line_memo": "Café licence — 12 seats"}) if i == 0 else ln
             for i, ln in enumerate(d.bill_lines)]
    out.write_outputs([d.model_copy(update={"bill_lines": lines})], tmp_path, config, ref)
    rows = read_csv(tmp_path / config.settings.outputs.files.intacct_import)
    assert rows[0]["LINE_MEMO"] == "Café licence — 12 seats"


def test_filled_template_has_both_tabs(written, config) -> None:
    sheets = config.settings.inputs.import_template.sheets
    wb = openpyxl.load_workbook(written["xlsx"])
    intacct = list(wb[sheets.intacct_import].iter_rows(values_only=True))
    csv_rows = read_csv(written["intacct"])
    assert list(intacct[0]) == header_of(written["intacct"])
    assert len(intacct) == len(csv_rows) + 1
    for xl, row in zip(intacct[1:], csv_rows):
        for header, value in zip(intacct[0], xl):
            if header == "AMOUNT":
                assert out.money_text(D(str(value))) == row[header]
            else:
                assert ("" if value is None else str(value)) == row[header]
    entrata = list(wb[sheets.entrata_handoff].iter_rows(values_only=True))
    (row,) = read_csv(written["entrata"])
    assert entrata[1][-1] == row["SUPDOC_ID"] == "APINBOX_0008"
    notes = [r[0] for r in entrata[2:] if r[0]]  # the template's notes stay under the data
    assert len(notes) == 2 and notes[0].startswith("One row per invoice")


def test_filled_template_other_tabs_unchanged(written, config) -> None:
    sheets = config.settings.inputs.import_template.sheets
    before = openpyxl.load_workbook(config.settings.inputs.import_template.path)
    after = openpyxl.load_workbook(written["xlsx"])
    assert after.sheetnames == before.sheetnames
    for name in (sheets.field_guide, sheets.example_completed):
        assert list(after[name].iter_rows(values_only=True)) == list(
            before[name].iter_rows(values_only=True))


def test_filled_template_can_be_turned_off(decisions, ref, config, tmp_path) -> None:
    off = config.model_copy(update={"settings": config.settings.model_copy(update={
        "reports": config.settings.reports.model_copy(update={"write_filled_template": False})})})
    paths = out.write_outputs(list(decisions.values()), tmp_path, off, ref)
    assert len(paths) == 4
    assert not (tmp_path / config.settings.outputs.files.filled_template).exists()


@pytest.mark.snapshot
def test_one_log_event_with_row_counts(written, config) -> None:
    events = [json.loads(line) for line in written["log"].read_text().splitlines()]
    (event,) = [e for e in events if e["step"] == out.LOG_STEP]
    files = config.settings.outputs.files
    counts = {f["file"]: f["rows"] for f in event["details"]["files"]}
    assert event["result"] == "OK"
    assert counts == {files.intacct_import: 10, files.entrata_handoff: 1,
                      files.exception_log: 5, files.approvals: 6, files.filled_template: 11}


def test_no_decisions_writes_header_only_files(ref, config, tmp_path) -> None:
    paths = out.write_outputs([], tmp_path, config, ref)
    assert len(paths) == 5 and all(p.exists() for p in paths)
    for p in paths[:4]:
        with p.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        assert len(rows) == 1 and rows[0]
    wb = openpyxl.load_workbook(paths[4])
    sheets = config.settings.inputs.import_template.sheets
    assert wb[sheets.intacct_import].max_row == 1


# ---------------------------------------------------------------------------
# Validation: nothing is written
# ---------------------------------------------------------------------------


def _with_line(d: Decision, i: int, **changes: Any) -> Decision:
    lines = [ln.model_copy(update=changes) if n == i else ln for n, ln in enumerate(d.bill_lines)]
    return d.model_copy(update={"bill_lines": lines})


@pytest.mark.snapshot
@pytest.mark.parametrize("name, changes, message", [
    ("0003", {"acct_no": "20000"}, "APINBOX_0003 (bill {bill}) line 1: ACCT_NO 20000 is a "
                                   "forbidden account"),
    ("0003", {"acct_no": "25010"}, "ACCT_NO 25010 is a forbidden account"),
    ("0003", {"cost_type_id": None}, "line 1: TASK_ID 03300 needs a COST_TYPE_ID"),
    ("0003", {"project_id": None}, "line 1: TASK_ID 03300 needs a PROJECT_ID"),
    ("0003", {"reference_no": None}, "line 1: TASK_ID 03300 needs a REFERENCE_NO"),
    ("0003", {"task_id": None}, "line 1: PROJECT_ID 2410315 needs a TASK_ID"),
    ("0003", {"amount": D("148500.01")}, "AMOUNT lines add up to $133,650.01, not the amount "
                                         "owed $133,650.00"),
    ("0002", {"line_memo": "x" * 81}, "line 1: LINE_MEMO is 81 characters (max 80)"),
    ("0002", {"description": "y" * 81}, "line 1: DESCRIPTION is 81 characters (max 80)"),
    ("0010", {"vendor_id": ""}, "line 1: VENDOR_ID is required"),
    ("0010", {"line_no": 3}, "LINE_NO must be 1, 2, 3"),
])
def test_invalid_bill_line_writes_nothing(decisions, ref, config, tmp_path, name, changes,
                                          message) -> None:
    bad = _with_line(decisions[name], 0, **changes)
    log = ExecutionLogger(tmp_path / "log.jsonl", "R9")
    run_dir = tmp_path / "R9"
    with pytest.raises(out.OutputValidationError) as err:
        out.write_outputs([*decisions.values(), bad], run_dir, config, ref, log)
    assert message.format(bill=bad.bill_lines[0].bill_no) in str(err.value)
    assert not run_dir.exists()
    (event,) = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert event["result"] == "ERROR" and event["details"]["errors"] == err.value.errors


def test_every_failure_is_listed(decisions, ref, config, tmp_path) -> None:
    bad = [_with_line(decisions["0003"], 0, acct_no="20000"),
           _with_line(decisions["0002"], 1, line_memo="z" * 90)]
    with pytest.raises(out.OutputValidationError) as err:
        out.write_outputs(bad, tmp_path, config, ref)
    assert err.value.errors == [
        "APINBOX_0002 (bill LL-2026-1184) line 2: LINE_MEMO is 90 characters (max 80)",
        "APINBOX_0003 (bill GCP-0303) line 1: ACCT_NO 20000 is a forbidden account"]
    assert not any(tmp_path.iterdir())


def test_retainage_line_needs_the_job_cost_fields_too(decisions, ref, config, tmp_path) -> None:
    bad = _with_line(decisions["0003"], 1, project_id=None, cost_type_id=None,
                     reference_no=None)  # line 2 is the 20500 retainage line
    with pytest.raises(out.OutputValidationError) as err:
        out.write_outputs([bad], tmp_path, config, ref)
    where = "APINBOX_0003 (bill GCP-0303) line 2: TASK_ID 03300 needs a"
    assert err.value.errors == [f"{where} PROJECT_ID", f"{where} COST_TYPE_ID",
                                f"{where} REFERENCE_NO"]
    assert not any(tmp_path.iterdir())


def test_lines_without_cost_code_or_project_pass(decisions, ref, config, tmp_path) -> None:
    d = decisions["0002"]  # corporate: PROJECT_ID, TASK_ID, COST_TYPE_ID blank
    assert all(ln.task_id is None and ln.project_id is None for ln in d.bill_lines)
    assert len(out.write_outputs([d], tmp_path, config, ref)) == 5


def test_entrata_rows_must_add_up(decisions, ref, config, tmp_path) -> None:
    d = decisions["0008"]
    rows = [r.model_copy(update={"amount": D("1475.01")}) for r in d.entrata_rows]
    with pytest.raises(out.OutputValidationError, match="APINBOX_0008"):
        out.write_outputs([d.model_copy(update={"entrata_rows": rows})], tmp_path, config, ref)
    assert not any(tmp_path.iterdir())


def test_a_failed_write_leaves_no_outputs(decisions, ref, config, tmp_path, monkeypatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(out, "write_filled_template", boom)
    with pytest.raises(OSError, match="disk full"):
        out.write_outputs(list(decisions.values()), tmp_path, config, ref)
    assert list(tmp_path.iterdir()) == []  # no CSVs, no staging folder


@pytest.mark.snapshot
def test_file_names_and_columns_are_config(decisions, ref, config, tmp_path) -> None:
    s = config.settings
    files = s.outputs.files.model_copy(update={"exception_log": "holds.csv"})
    columns = {"reasons": "Why", **{k: v for k, v in s.reports.exception_log_columns.items()
                                    if k != "reasons"}}
    changed = config.model_copy(update={"settings": s.model_copy(update={
        "outputs": s.outputs.model_copy(update={"files": files}),
        "reports": s.reports.model_copy(update={"exception_log_columns": columns})})})
    out.write_outputs([decisions["0001"]], tmp_path, changed, ref)
    path = tmp_path / "holds.csv"
    assert header_of(path)[0] == "Why"
    assert read_csv(path)[0]["Why"].startswith("OVERPO: ")
