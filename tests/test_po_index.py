"""Tests for the PO index (core/po_index.py).

Part 1 parses the real contracts folder (read only). Part 2 runs sync_po_index on copies
in tmp_path; edited documents are made with tests/pdf_render.py, which re-renders a real
PDF with one change, so the parser reads them through the normal pdfplumber path.
No test calls the LLM.
"""

from __future__ import annotations

import ast
import json
import shutil
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from ap_automation.config import Config, load_config
from ap_automation.core import po_index as pi
from ap_automation.core.po_index import (
    InactivePurchaseDocError,
    POIndexError,
    POIndexSync,
    PurchaseDocParseError,
    TextLine,
    Word,
    get_purchase_doc,
    sync_po_index,
    usable_purchase_doc,
)
from ap_automation.core.reference import load_reference
from ap_automation.log import ExecutionLogger
from ap_automation.models import PurchaseDoc, PurchaseDocIndexEntry, ReferenceData
from tests.pdf_render import chain, drop_line_starting, replace_word, rewrite_pdf

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src" / "ap_automation"
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"

ALL_DOCS = {
    "PO2410315-008", "PO2410315-011", "PO2410315-014", "PO2410315-019",
    "PO241088-009", "PO241088-022", "PO241088-031",
    "SC2410315-03", "SC2410315-06", "SC2410315-09",
    "SA-PGSIM-2026", "SA-PGATH-2026",
}


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(SETTINGS, RULES)


@pytest.fixture(scope="module")
def ref(config: Config) -> ReferenceData:
    return load_reference(config).data


@pytest.fixture(scope="module")
def real(config: Config, ref: ReferenceData, tmp_path_factory) -> POIndexSync:
    """The real folder indexed into a temporary index file (never the configured one)."""
    out = tmp_path_factory.mktemp("reference") / config.settings.outputs.po_index_file
    return sync_po_index(config, ref, index_path=out)


def _doc(result: POIndexSync, doc_no: str) -> PurchaseDoc:
    """The active document with this number (fails the test if missing or inactive)."""
    entry = get_purchase_doc(result.index, doc_no)
    assert entry is not None, f"{doc_no} not indexed"
    assert entry.active, f"{doc_no} is inactive: {entry.inactive_reason}"
    return entry.doc


def _inactive(result: POIndexSync, doc_no: str) -> PurchaseDocIndexEntry:
    entry = get_purchase_doc(result.index, doc_no)
    assert entry is not None, f"{doc_no} not in the index"
    assert entry.active is False and entry.inactive_reason
    return entry


def _src(config: Config, doc_no: str) -> Path:
    (path,) = [p for p in config.settings.inputs.contracts_dir.glob("*.pdf")
               if p.name.startswith(doc_no)]
    return path


# ===========================================================================
# Part 1: the real documents
# ===========================================================================


def test_all_twelve_index_without_failures(real: POIndexSync) -> None:
    assert real.counts == {"added": 12, "updated": 0, "unchanged": 0, "deactivated": 0, "failed": 0}
    assert real.warnings == []
    assert real.skipped == []
    assert {e.doc.doc_no for e in real.index.entries.values() if e.active} == ALL_DOCS


def test_po_2410315_014_two_lines(real: POIndexSync) -> None:
    doc = _doc(real, "PO2410315-014")
    assert doc.doc_type == "purchase_order"
    assert [(ln.line_no, ln.cost_code, ln.cost_type, ln.amount) for ln in doc.lines] == [
        (1, "06100", "E", Decimal("15000.00")),
        (2, "09250", "E", Decimal("10000.00")),
    ]
    assert doc.total == Decimal("25000.00")
    assert doc.vendor_id == "V1002" and doc.vendor_name == "Ridgeway Equipment Rental Inc"
    assert doc.project_id == "2410315" and doc.project_name == "Pointe Grand Columbia"
    assert doc.doc_date.isoformat() == "2026-08-25"
    assert doc.status == "Open"
    assert doc.issuer_name == "Hillpointe Construction, LLC"
    assert doc.description == "Blanket PO: equipment rental, Pointe Grand Columbia"
    # wrapped descriptions and pricing, one row each
    assert doc.lines[0].description == (
        "Telehandler, 10,000 lb class, incl. delivery and pickup (framing scope)"
    )
    assert doc.lines[1].pricing == "Rate per rental agreement"
    assert doc.lines[1].unit_rate is None


def test_po_2410315_008_wrapped_description_is_one_line(real: POIndexSync) -> None:
    doc = _doc(real, "PO2410315-008")
    assert len(doc.lines) == 1
    line = doc.lines[0]
    assert line.description == (
        "Framing lumber package (studs, plates, joists, sheathing), delivered in phases"
    )
    assert line.pricing == "Lump sum, billed per delivery"
    assert line.unit_rate is None and line.unit is None  # no "$rate per unit" printed
    assert line.amount == doc.total == Decimal("180000.00")


@pytest.mark.parametrize(
    ("doc_no", "rate", "unit", "pricing"),
    [
        ("PO241088-022", "38.40", "ton", "$38.40 per ton plus tax"),
        ("PO2410315-019", "41.10", "ton", "$41.10 per ton plus tax"),
        ("PO2410315-011", "1240.00", "month", "$1,240.00 per month"),
        ("PO241088-009", "2180.00", "month", "$2,180.00 per month"),
    ],
)
def test_pricing_unit_rates(real: POIndexSync, doc_no: str, rate: str, unit: str, pricing: str) -> None:
    (line,) = _doc(real, doc_no).lines
    assert line.pricing == pricing  # kept as printed
    assert line.unit_rate == Decimal(rate)
    assert line.unit == unit


def test_po_2410315_011_sanitation(real: POIndexSync) -> None:
    (line,) = _doc(real, "PO2410315-011").lines
    assert (line.cost_code, line.cost_type) == ("01540", "O")
    assert line.description == "Portable restrooms (6) and handwash stations (2), weekly service"


def test_sc_2410315_06_change_orders(real: POIndexSync) -> None:
    doc = _doc(real, "SC2410315-06")
    assert doc.doc_type == "subcontract"
    co1, co2 = doc.change_orders
    assert (co1.co_id, co1.status, co1.executed, co1.amount) == (
        "CO1", "Executed", True, Decimal("22500.00"))
    assert co1.co_date.isoformat() == "2026-07-15" and co1.note is None
    assert (co2.co_id, co2.status, co2.executed, co2.amount) == (
        "CO2", "Pending, not executed", False, Decimal("18400.00"))
    assert co2.description == "Cabinet and grab bar blocking"
    assert co2.note == "Submitted 09/28/2026. Under review by PM. Not approved."
    assert doc.original_contract == Decimal("884000.00")
    assert doc.revised_contract == Decimal("906500.00")
    assert doc.retainage_pct == Decimal("10")
    (line,) = doc.lines
    assert (line.cost_code, line.cost_type) == ("06100", "S")
    assert doc.vendor_id == "V1005"
    assert doc.doc_date.isoformat() == "2026-05-20"
    assert doc.lien_waiver_required is True
    assert "conditional lien waiver" in doc.lien_waiver_clause


def test_sc_2410315_03_zero_dollar_executed_co(real: POIndexSync) -> None:
    doc = _doc(real, "SC2410315-03")
    (co1,) = doc.change_orders
    assert co1.executed is True and co1.amount == Decimal("0.00")
    assert co1.description == "Thickened slab edges, Bldg 6, RFI 044"
    assert co1.note == "No cost change"  # italic note, not part of the description
    assert doc.original_contract == doc.revised_contract == Decimal("612000.00")
    assert (doc.lines[0].cost_code, doc.lines[0].cost_type) == ("03300", "S")


def test_sc_2410315_09_no_change_orders(real: POIndexSync) -> None:
    doc = _doc(real, "SC2410315-09")
    assert doc.change_orders == []
    assert doc.revised_contract == doc.original_contract == Decimal("458000.00")
    assert doc.vendor_id == "V1010"


def test_service_agreement_simpsonville(real: POIndexSync) -> None:
    doc = _doc(real, "SA-PGSIM-2026")
    assert doc.doc_type == "service_agreement"
    assert doc.vendor_id == "V1011" and doc.project_id == "3206040"
    assert doc.monthly_fee == Decimal("3850.00")
    assert [(ln.description, ln.amount) for ln in doc.lines] == [
        ("Grounds maintenance", Decimal("3150.00")),
        ("monthly pest service", Decimal("700.00")),
    ]
    assert all(ln.cost_code is None for ln in doc.lines)
    assert doc.owner_name.startswith("Pointe Grand Simpsonville, LLC")
    assert (doc.term_start.isoformat(), doc.term_end.isoformat()) == ("2026-01-01", "2026-12-31")
    assert doc.issuer_name == "Hillpointe Property Management, LLC"


def test_service_agreement_athens(real: POIndexSync) -> None:
    doc = _doc(real, "SA-PGATH-2026")
    assert doc.vendor_id == "V1012" and doc.project_id == "310522"
    assert doc.monthly_fee == Decimal("1475.00")
    assert doc.lines == []  # the scope lists no fee components


def test_lookup_ignores_case_and_surrounding_spaces(real: POIndexSync) -> None:
    assert _doc(real, "  sc2410315-06 ").doc_no == "SC2410315-06"
    assert get_purchase_doc(real.index, "Subcontract SC2410315-03") is None  # matching's job
    assert get_purchase_doc(real.index, "SC2410315-3") is None


def test_index_file_entries(real: POIndexSync) -> None:
    data = json.loads(real.index_path.read_text(encoding="utf-8"))
    assert len(data["entries"]) == 12
    entry = data["entries"]["PO2410315-014.pdf"]
    assert {"source_file", "source_sha256", "indexed_at", "active", "doc"} <= set(entry)
    assert entry["active"] is True
    assert entry["doc"]["total"] == "25000.00"  # money as an exact string
    assert len(entry["source_sha256"]) == 64
    assert list(real.index_path.parent.iterdir()) == [real.index_path]  # no temp file left


def test_sync_writes_one_log_event(config: Config, ref: ReferenceData, tmp_path: Path) -> None:
    log = ExecutionLogger(tmp_path / config.settings.logging.execution_log_file, "run-1")
    sync_po_index(config, ref, log, index_path=tmp_path / "index.json")
    events = [json.loads(x) for x in log.path.read_text(encoding="utf-8").splitlines()]
    assert len(events) == 1
    assert events[0]["step"] == pi.LOG_STEP and events[0]["result"] == "OK"
    assert events[0]["details"]["counts"]["added"] == 12
    assert events[0]["details"]["active_documents"] == 12


def test_configured_index_path(config: Config) -> None:
    out = config.settings.outputs
    assert config.settings.po_index_path == out.reference_dir / out.po_index_file


# ===========================================================================
# Part 2: sync on copies in tmp_path
# ===========================================================================


class Folder:
    """A copy of the contracts folder plus an index path, both in tmp_path."""

    def __init__(self, config: Config, ref: ReferenceData, tmp_path: Path) -> None:
        self.config, self.ref = config, ref
        self.dir = tmp_path / "contracts"
        shutil.copytree(config.settings.inputs.contracts_dir, self.dir)
        self.index = tmp_path / "reference" / config.settings.outputs.po_index_file
        self.time = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)

    def sync(self, config: Config | None = None) -> POIndexSync:
        self.time += timedelta(minutes=1)
        return sync_po_index(
            config or self.config, self.ref, contracts_dir=self.dir, index_path=self.index,
            clock=lambda: self.time,
        )

    def path(self, doc_no: str) -> Path:
        (p,) = [p for p in self.dir.glob("*.pdf") if p.name.startswith(doc_no)]
        return p

    def edit(self, doc_no: str, edit) -> Path:
        """Replace a document in the copy with an edited rendering of the original."""
        target = self.path(doc_no)
        return rewrite_pdf(_src(self.config, doc_no), target, edit)


@pytest.fixture
def folder(config: Config, ref: ReferenceData, tmp_path: Path) -> Folder:
    return Folder(config, ref, tmp_path)


@pytest.fixture
def parse_calls(monkeypatch) -> list[str]:
    """Records every file the sync actually parses."""
    calls: list[str] = []
    original = pi.parse_purchase_doc

    def spy(path: Path, sha256: str, layout) -> PurchaseDoc:
        calls.append(path.name)
        return original(path, sha256, layout)

    monkeypatch.setattr(pi, "parse_purchase_doc", spy)
    return calls


def test_unchanged_files_are_not_reparsed(folder: Folder, parse_calls: list[str]) -> None:
    first = folder.sync()
    assert len(parse_calls) == 12
    parse_calls.clear()
    before = folder.index.stat().st_mtime_ns
    second = folder.sync()
    assert parse_calls == []
    assert second.counts == {"added": 0, "updated": 0, "unchanged": 12, "deactivated": 0, "failed": 0}
    assert second.index == first.index  # entries and indexed_at kept
    assert folder.index.stat().st_mtime_ns == before  # nothing changed, file not rewritten


def test_modified_file_is_reparsed_and_replaced(folder: Folder, parse_calls: list[str]) -> None:
    first = folder.sync()
    parse_calls.clear()
    name = folder.edit("PO2410315-011", replace_word("Open", "Closed")).name
    result = folder.sync()
    assert parse_calls == [name]
    assert result.updated == [name] and len(result.unchanged) == 11
    entry = result.index.entries[name]
    assert entry.doc.status == "Closed"
    assert entry.source_sha256 != first.index.entries[name].source_sha256
    assert entry.indexed_at > first.index.entries[name].indexed_at


def test_new_file_is_added(folder: Folder) -> None:
    held = folder.path("SA-PGATH-2026")
    parked = folder.dir.parent / held.name
    held.rename(parked)
    assert folder.sync().counts["added"] == 11
    parked.rename(held)
    result = folder.sync()
    assert result.added == [held.name] and len(result.unchanged) == 11
    _doc(result, "SA-PGATH-2026")


def test_removed_file_becomes_inactive(folder: Folder) -> None:
    folder.sync()
    path = folder.path("PO241088-009")
    path.unlink()
    result = folder.sync()
    assert result.deactivated == [path.name]
    entry = result.index.entries[path.name]
    assert entry.active is False and entry.deactivated_at == folder.time
    assert "removed" in entry.inactive_reason
    kept = _inactive(result, "PO241088-009")  # still found, flagged inactive
    assert kept == entry and kept.doc.total == Decimal("8000.00")
    assert pi.active_purchase_docs(result.index) == [
        e.doc for e in result.index.entries.values() if e.doc.doc_no != "PO241088-009"]
    # a later sync keeps the inactive entry unchanged
    again = folder.sync()
    assert again.counts["deactivated"] == 0
    assert again.index.entries[path.name] == entry


def test_restored_file_is_active_again(folder: Folder, parse_calls: list[str]) -> None:
    folder.sync()
    path = folder.path("PO241088-009")
    data = path.read_bytes()
    path.unlink()
    folder.sync()
    parse_calls.clear()
    path.write_bytes(data)
    result = folder.sync()
    assert result.added == [path.name] and parse_calls == []  # same SHA-256: reused
    assert result.index.entries[path.name].active is True


def test_unparseable_file_warns_and_the_rest_index(folder: Folder) -> None:
    (folder.dir / "Scan_0001.pdf").write_bytes(b"this is not a pdf")
    (folder.dir / "~$PO2410315-014.pdf").write_bytes(b"lock")
    (folder.dir / "notes.txt").write_text("not a document")
    result = folder.sync()
    assert result.failed == ["Scan_0001.pdf"]
    assert result.counts["added"] == 12
    assert result.skipped == ["notes.txt", "~$PO2410315-014.pdf"]
    (warning,) = result.warnings
    assert warning.kind == "unreadable" and warning.message.startswith("Scan_0001.pdf: not indexed")
    assert warning.files == ["Scan_0001.pdf"] and warning.doc_no is None
    assert "Scan_0001.pdf" not in result.index.entries  # number never read: no entry


def test_document_without_a_template_title_is_unreadable(folder: Folder) -> None:
    folder.edit("PO2410315-019", replace_word("PURCHASE", "CHANGE"))
    result = folder.sync()
    (warning,) = result.warnings
    assert warning.kind == "unreadable" and "template title" in warning.message
    assert "PO2410315-019.pdf" not in result.index.entries  # template unknown: no number


@pytest.mark.parametrize(
    ("doc_no", "edit", "problem"),
    [
        ("PO2410315-014", replace_word("$25,000.00", "$26,000.00"),
         "PO lines sum to $25,000.00 but the PO total is $26,000.00"),
        ("PO2410315-014", replace_word("(V1002)", "(V9999)"), "V9999 is not in the vendor master"),
        ("PO2410315-014", replace_word("(V1002)", "(V1092)"),
         "vendor V1092 is Inactive in the vendor master"),
        ("PO2410315-014", replace_word("Ridgeway", "Ridgeline"), "does not match"),
        ("PO2410315-014", replace_word("(V1002)", "V1002"), "no vendor ID printed"),
        ("PO2410315-014", replace_word("2410315", "2499999"), "project 2499999 is not on the"),
        ("PO2410315-014", replace_word("06100", "99999"), "cost code 99999 is not on"),
        ("PO2410315-019", replace_word("M", "E"), "cost type E is not allowed for cost code 31230"),
        ("SC2410315-06", replace_word("$906,500.00", "$925,000.00"),
         "= $906,500.00, but the revised contract is $925,000.00"),
        ("SC2410315-06", replace_word("Executed", "Signed"), "not recognised as executed or not: CO1"),
        ("SA-PGSIM-2026", replace_word("($700)", "($750)"),
         "fee components sum to $3,900.00 but the monthly fee is $3,850.00"),
    ],
    ids=["po_total", "unknown_vendor", "inactive_vendor", "vendor_name", "no_vendor_id",
         "unknown_project", "unknown_cost_code", "cost_type_not_allowed", "revised_contract",
         "unclear_co_status", "fee_components"],
)
def test_invalid_document_is_stored_inactive(
    folder: Folder, doc_no: str, edit, problem: str
) -> None:
    """A parsed document that fails validation is kept as an inactive entry with the reason."""
    name = folder.edit(doc_no, edit).name
    result = folder.sync()
    assert result.failed == [name]
    assert result.counts["added"] == 11
    entry = _inactive(result, doc_no)
    assert entry.source_file == name and problem in entry.inactive_reason
    assert entry.parse_error is None and entry.doc.lines  # the parsed document is kept
    assert entry.deactivated_at == entry.indexed_at == folder.time
    (warning,) = [w for w in result.warnings if w.kind == "invalid"]
    assert warning.source_file == name
    assert warning.message.startswith(f"{name}: indexed as inactive: ")
    assert problem in warning.message


def test_ampersand_vendor_name_still_matches(folder: Folder) -> None:
    folder.edit("SA-PGSIM-2026", replace_word("and", "&", nth=0))  # "Sterling Grounds & Pest LLC"
    result = folder.sync()
    assert result.failed == []
    doc = _doc(result, "SA-PGSIM-2026")
    assert doc.vendor_name == "Sterling Grounds & Pest LLC"


def test_changed_file_that_fails_deactivates_the_old_entry(folder: Folder) -> None:
    folder.sync()
    name = folder.edit("PO2410315-014", replace_word("$25,000.00", "$26,000.00")).name
    result = folder.sync()
    assert result.failed == [name] and result.counts["deactivated"] == 0
    entry = result.index.entries[name]
    assert entry.active is False and "PO lines sum" in entry.inactive_reason
    assert _inactive(result, "PO2410315-014") == entry
    assert entry.doc.total == Decimal("26000.00")  # the current file, as a rebuild would read it
    assert entry.deactivated_at == entry.indexed_at == folder.time
    (warning,) = result.warnings
    assert warning.message.startswith(f"{name}: made inactive: PO lines sum")


def _with_vendor_status(ref: ReferenceData, vendor_id: str, status: str) -> ReferenceData:
    vendors = dict(ref.vendors)
    vendors[vendor_id] = vendors[vendor_id].model_copy(update={"status": status})
    return ref.model_copy(update={"vendors": vendors})


def test_unchanged_file_is_revalidated_against_current_reference(
    folder: Folder, ref: ReferenceData, parse_calls: list[str]
) -> None:
    folder.sync()
    parse_calls.clear()
    folder.ref = _with_vendor_status(ref, "V1009", "Inactive")
    result = folder.sync()
    assert parse_calls == []  # not parsed again
    assert sorted(result.failed) == ["PO2410315-019.pdf", "PO241088-022.pdf"]
    assert result.counts["deactivated"] == 0  # deactivated counts removed files only
    _inactive(result, "PO241088-022")


def test_unchanged_doc_failing_recheck_stays_inactive_with_reason(
    folder: Folder, ref: ReferenceData, parse_calls: list[str]
) -> None:
    """An unchanged PO whose vendor is now Inactive keeps its entry, flagged inactive with
    the real reason, so matching can hold the invoice for that instead of "PO not found"."""
    first = folder.sync()
    parse_calls.clear()
    folder.ref = _with_vendor_status(ref, "V1002", "Inactive")
    result = folder.sync()

    entry = _inactive(result, "PO2410315-014")
    assert entry.inactive_reason == "vendor V1002 is Inactive in the vendor master"
    assert entry.deactivated_at == folder.time
    assert entry.doc == first.index.entries["PO2410315-014.pdf"].doc  # kept as indexed
    assert result.failed == ["PO2410315-014.pdf"]
    (warning,) = result.warnings
    assert warning.kind == "invalid" and warning.message == (
        "PO2410315-014.pdf: made inactive: vendor V1002 is Inactive in the vendor master")
    assert pi.load_po_index(folder.index).entries["PO2410315-014.pdf"] == entry  # saved
    assert parse_calls == []

    # still failing on the next run: unchanged, same reason, no new deactivation time
    again = folder.sync()
    assert _inactive(again, "PO2410315-014") == entry

    # a different reason now replaces the old one, keeping the deactivation time
    folder.ref = ref.model_copy(update={"vendors": {
        k: v for k, v in ref.vendors.items() if k != "V1002"}})
    moved = _inactive(folder.sync(), "PO2410315-014")
    assert moved.inactive_reason == "vendor V1002 is not in the vendor master"
    assert moved.deactivated_at == entry.deactivated_at

    # vendor active again: the entry is reused (not parsed) and active again
    folder.ref = ref
    back = folder.sync()
    assert back.added == ["PO2410315-014.pdf"] and parse_calls == []
    restored = back.index.entries["PO2410315-014.pdf"]
    assert restored.active and restored.inactive_reason is None
    assert _doc(back, "PO2410315-014").total == Decimal("25000.00")


def test_first_time_validation_failure_is_indexed_inactive(
    folder: Folder, ref: ReferenceData, parse_calls: list[str]
) -> None:
    """ASSUMPTIONS #51: a document seen for the first time whose vendor is Inactive gets an
    inactive entry, the same as one that was active before (no 'PO not found')."""
    folder.ref = _with_vendor_status(ref, "V1002", "Inactive")
    result = folder.sync()  # empty index: every file is new
    entry = _inactive(result, "PO2410315-014")
    assert entry.inactive_reason == "vendor V1002 is Inactive in the vendor master"
    assert entry.doc.total == Decimal("25000.00") and entry.parse_error is None
    assert result.failed == ["PO2410315-014.pdf"] and result.counts["added"] == 11
    (warning,) = result.warnings
    assert warning.message == (
        "PO2410315-014.pdf: indexed as inactive: vendor V1002 is Inactive in the vendor master")

    # once the vendor is active again the saved entry is reused, not parsed, and active
    parse_calls.clear()
    folder.ref = ref
    back = folder.sync()
    assert back.added == ["PO2410315-014.pdf"] and parse_calls == []
    assert _doc(back, "PO2410315-014") == entry.doc


def test_parse_failure_after_the_number_is_read_is_indexed_inactive(
    folder: Folder, parse_calls: list[str]
) -> None:
    # "PO Total" relabelled: the total row now reads as a stray row inside the line table
    name = folder.edit("PO2410315-019", replace_word("Total", "Sum")).name
    result = folder.sync()
    entry = _inactive(result, "PO2410315-019")
    assert entry.parse_error == (
        "line 'PO Sum $52,000.00' has no line_no but has text in amount, cost_code, cost_type")
    assert entry.inactive_reason == f"cannot be parsed: {entry.parse_error}"
    assert (entry.doc.doc_type, entry.doc.lines, entry.doc.total, entry.doc.vendor_id) == (
        "purchase_order", [], None, None)  # only the number and type were read
    (warning,) = result.warnings
    assert warning.kind == "unreadable" and warning.doc_no == "PO2410315-019"
    assert warning.message.startswith(f"{name}: indexed as inactive: cannot be parsed")
    # a file that failed to parse is parsed again next time; the entry is unchanged
    parse_calls.clear()
    again = folder.sync()
    assert parse_calls == [name]
    assert again.index.entries[name] == entry


def test_lookup_returns_none_only_for_unknown_numbers(folder: Folder) -> None:
    (folder.dir / "Scan_0001.pdf").write_bytes(b"not a pdf")
    folder.edit("PO2410315-014", replace_word("$25,000.00", "$26,000.00"))
    result = folder.sync()
    assert get_purchase_doc(result.index, "PO2410315-014") is not None  # inactive, flagged
    assert get_purchase_doc(result.index, "PO9999999-001") is None


def test_duplicate_document_numbers_index_neither(folder: Folder) -> None:
    copy = folder.dir / "PO2410315-014_copy.pdf"
    shutil.copy(folder.path("PO2410315-014"), copy)
    result = folder.sync()
    assert result.failed == ["PO2410315-014.pdf", "PO2410315-014_copy.pdf"]
    (warning,) = result.warnings  # one warning naming both files
    assert warning.kind == "duplicate_doc_no" and warning.doc_no == "PO2410315-014"
    assert warning.files == ["PO2410315-014.pdf", "PO2410315-014_copy.pdf"]
    assert warning.message.startswith("PO2410315-014.pdf, PO2410315-014_copy.pdf: ")
    assert "neither is indexed" in warning.message
    assert get_purchase_doc(result.index, "PO2410315-014") is None  # neither has an entry
    assert result.counts["added"] == 11


def test_duplicate_of_an_active_entry_deactivates_it(folder: Folder) -> None:
    folder.sync()
    shutil.copy(folder.path("PO2410315-014"), folder.dir / "PO2410315-014_copy.pdf")
    result = folder.sync()
    entry = _inactive(result, "PO2410315-014")
    assert entry.inactive_reason == (
        "document number PO2410315-014 is also in PO2410315-014_copy.pdf")
    assert "PO2410315-014_copy.pdf" not in result.index.entries


def _comparable(result: POIndexSync) -> dict[str, dict]:
    """Entries without their timestamps (a rebuild runs at a different time)."""
    return {
        name: e.model_dump(mode="json", exclude={"indexed_at", "deactivated_at"})
        for name, e in result.index.entries.items()
    }


def test_rebuild_from_scratch_matches_incremental_sync(
    folder: Folder, ref: ReferenceData, tmp_path: Path
) -> None:
    folder.sync()  # all 12 active
    # then, before the next run:
    folder.edit("PO2410315-011", replace_word("Open", "Closed"))  # changed, valid
    folder.edit("PO2410315-014", replace_word("$25,000.00", "$26,000.00"))  # changed, invalid
    folder.edit("PO2410315-019", replace_word("Total", "Sum"))  # parse fails, number known
    rewrite_pdf(  # new file, invalid (unknown vendor)
        _src(folder.config, "PO241088-009"), folder.dir / "PO241088-010.pdf",
        chain(replace_word("PO241088-009", "PO241088-010"), replace_word("(V1003)", "(V9999)")),
    )
    rewrite_pdf(  # new file, valid
        _src(folder.config, "PO241088-022"), folder.dir / "PO241088-023.pdf",
        replace_word("PO241088-022", "PO241088-023"),
    )
    (folder.dir / "Scan_0001.pdf").write_bytes(b"not a pdf")  # number never read
    folder.path("SA-PGATH-2026").unlink()  # removed
    folder.ref = _with_vendor_status(ref, "V1011", "Inactive")  # unchanged SA now invalid

    incremental = folder.sync()
    rebuild = sync_po_index(
        folder.config, folder.ref, contracts_dir=folder.dir,
        index_path=tmp_path / "rebuild" / folder.index.name, clock=lambda: folder.time,
    )

    removed = "SA-PGATH-2026_Service_Agreement.pdf"
    inc, reb = _comparable(incremental), _comparable(rebuild)
    assert set(inc) - set(reb) == {removed}  # history of a removed file: incremental only
    del inc[removed]
    assert inc == reb
    assert sorted(incremental.failed) == sorted(rebuild.failed)
    assert {n: e["active"] for n, e in reb.items() if not e["active"]} == {
        "PO2410315-014.pdf": False, "PO2410315-019.pdf": False, "PO241088-010.pdf": False,
        "SA-PGSIM-2026_Service_Agreement.pdf": False,
    }
    assert "Scan_0001.pdf" not in reb


def test_inactive_entries_cannot_be_used_for_coding_or_balances(
    folder: Folder, ref: ReferenceData
) -> None:
    """Inactive entries explain holds only: their lines and amounts are not reachable
    through the index API, and no code outside the index module reads `entry.doc`."""
    folder.ref = _with_vendor_status(ref, "V1002", "Inactive")
    result = folder.sync()
    entry = _inactive(result, "PO2410315-014")
    assert entry.doc.lines and entry.doc.total  # the data is there, for the audit trail...

    with pytest.raises(InactivePurchaseDocError, match="vendor V1002 is Inactive"):
        usable_purchase_doc(entry)  # ...but the only accessor refuses it
    assert "PO2410315-014" not in {d.doc_no for d in pi.active_purchase_docs(result.index)}
    active = get_purchase_doc(result.index, "PO2410315-008")
    assert usable_purchase_doc(active) is active.doc


ENTRY_MODULES = {SRC / "core" / "po_index.py", SRC / "models" / "purchase.py"}


def _doc_attribute_uses(source: str) -> list[int]:
    """Lines that read an attribute named `doc` (an index entry's document)."""
    return [
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr == "doc"
    ]


def test_scanner_detects_entry_doc_access() -> None:
    planted = "def f(entry):\n    return entry.doc.lines\n"
    assert _doc_attribute_uses(planted) == [2]


def test_only_the_index_module_reads_entry_documents() -> None:
    """Coding, matching and PO balance code must go through usable_purchase_doc() or
    active_purchase_docs(), which never return an inactive entry's document."""
    hits = [
        f"{py.relative_to(REPO_ROOT)}:{line}"
        for py in sorted(SRC.rglob("*.py")) if py not in ENTRY_MODULES
        for line in _doc_attribute_uses(py.read_text(encoding="utf-8"))
    ]
    assert hits == [], "use usable_purchase_doc(entry) instead of entry.doc:\n" + "\n".join(hits)



def test_project_in_doc_no_mismatch_warns_but_indexes(folder: Folder) -> None:
    folder.edit("PO2410315-014", replace_word("PO2410315-014", "PO241088-014"))
    result = folder.sync()
    assert result.failed == []
    (warning,) = result.warnings
    assert warning.kind == "project_in_doc_no"
    assert "names project 241088 but the project field is 2410315" in warning.message
    _doc(result, "PO241088-014")


def test_missing_retainage_clause_warns_but_indexes(folder: Folder) -> None:
    folder.edit("SC2410315-09", drop_line_starting("5.2"))
    result = folder.sync()
    assert result.failed == []
    (warning,) = result.warnings
    assert warning.kind == "retainage_unknown"
    assert _doc(result, "SC2410315-09").retainage_pct is None


def test_layout_change_reparses_everything(
    folder: Folder, parse_calls: list[str], monkeypatch
) -> None:
    folder.sync()
    parse_calls.clear()
    monkeypatch.setattr(pi, "PARSER_VERSION", pi.PARSER_VERSION + "-next")
    result = folder.sync()
    assert len(parse_calls) == 12
    assert result.counts["unchanged"] == 12  # same documents, so nothing updated


def test_renamed_label_is_a_config_change(folder: Folder, tmp_path: Path) -> None:
    """Rehearse a template change: 'PO Number' printed as 'PO No.' is a settings edit."""
    pos = sorted(p.name for p in folder.dir.glob("PO*.pdf"))
    for name in pos:
        folder.edit(name.removesuffix(".pdf"), replace_word("Number", "No."))
    assert folder.sync().failed == pos  # label not found -> not indexed
    raw = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    raw["project_root"] = str(REPO_ROOT)
    raw["inputs"]["contract_layout"]["purchase_order"]["fields"]["doc_no"] = "PO No."
    settings = tmp_path / "settings.yaml"
    settings.write_text(yaml.safe_dump(raw), encoding="utf-8")
    result = folder.sync(load_config(settings, RULES))
    assert result.failed == []
    _doc(result, "PO2410315-014")


def test_corrupt_index_fails_loudly(folder: Folder) -> None:
    folder.index.parent.mkdir(parents=True)
    folder.index.write_text("{not json", encoding="utf-8")
    with pytest.raises(POIndexError, match="Delete it to rebuild"):
        folder.sync()


def test_originals_are_untouched(config: Config, folder: Folder) -> None:
    folder.edit("PO2410315-014", replace_word("$25,000.00", "$26,000.00"))
    folder.sync()
    original = _src(config, "PO2410315-014")
    assert pi.file_sha256(original) != pi.file_sha256(folder.path("PO2410315-014"))


# ===========================================================================
# Part 3: parsing helpers
# ===========================================================================


@pytest.mark.parametrize(
    ("text", "rate", "unit"),
    [
        ("$38.40 per ton plus tax", "38.40", "ton"),
        ("$1,240.00 per month", "1240.00", "month"),
        ("$12.5/hour", "12.5", "hour"),
        ("Lump sum, billed per delivery", None, None),
        ("Rate per rental agreement", None, None),
        ("Per quote Q-88310", None, None),
        ("$10 per ton or $12 per yard", None, None),  # two rates: ambiguous
        ("$5 person", None, None),
        (None, None, None),
    ],
)
def test_parse_unit_rate(config: Config, text, rate, unit) -> None:
    seps = config.settings.inputs.contract_layout.unit_rate_separators
    got = pi.parse_unit_rate(text, seps)
    assert got == ((Decimal(rate) if rate else None), unit)


@pytest.mark.parametrize(
    ("text", "value"),
    [("$180,000.00", "180000.00"), ("$0.00", "0.00"), ("($1,000.50)", "-1000.50"),
     ("-$25.00", "-25.00"), ("1240", "1240")],
)
def test_parse_money(text: str, value: str) -> None:
    assert pi.parse_money(text) == Decimal(value)


@pytest.mark.parametrize("text", ["$1,00.00", "abc", "$", "12 34"])
def test_parse_money_rejects(text: str) -> None:
    with pytest.raises(PurchaseDocParseError):
        pi.parse_money(text)


def test_fee_components(config: Config) -> None:
    joiners = config.settings.inputs.contract_layout.service_agreement.component_joiners
    assert pi.parse_fee_components("Grounds ($3,150), pest ($700); and trash ($1,000.50)", joiners) == [
        ("Grounds", Decimal("3150")), ("pest", Decimal("700")), ("trash", Decimal("1000.50"))]
    assert pi.parse_fee_components("Pool and spa maintenance", joiners) == []
    with pytest.raises(PurchaseDocParseError):
        pi.parse_fee_components("($500) and pest ($700)", joiners)


@pytest.mark.parametrize(
    ("status", "executed"),
    [("Executed", True), ("executed", True), ("Pending, not executed", False),
     ("Proposed", False), ("Void", False), ("Signed", None), ("Executed in part", None)],
)
def test_classify_executed(config: Config, status: str, executed) -> None:
    log = config.settings.inputs.contract_layout.subcontract.change_orders
    assert pi.classify_executed(status, log) is executed


def test_normalize_name(config: Config) -> None:
    eq = config.settings.inputs.name_equivalents
    assert pi.normalize_name("Sterling Grounds & Pest, LLC", eq) == pi.normalize_name(
        "sterling grounds and pest llc", eq)
    assert pi.normalize_name("Ridgeway Equipment Rentals", eq) != pi.normalize_name(
        "Ridgeway Equipment Rental Inc", eq)


def _line(top: float, *cells: tuple[float, str], font: str = "Helvetica") -> TextLine:
    words = []
    for x, text in cells:
        for i, part in enumerate(text.split()):
            x0 = x + i * 30
            words.append(Word(part, x0, x0 + 20, top, font))
    return TextLine(1, top, tuple(words))


HEADERS = {"line_no": "Ln", "description": "Description", "amount": "Amount"}


def _table(config: Config, rows: list[TextLine]):
    layout = config.settings.inputs.contract_layout
    header = _line(10, (40, "Ln"), (70, "Description"), (400, "Amount"), font="Helvetica-Bold")
    end = _line(200, (300, "Total $1.00"))
    lines = [header, *rows, end]
    start, cols = pi.find_header(lines, HEADERS)
    return pi.read_table(lines, start + 1, cols, "Total", {"description"}, layout)


def test_continuation_lines_join_the_row_above(config: Config) -> None:
    rows, end = _table(config, [
        _line(20, (40, "1"), (70, "first part"), (400, "$1.00")),
        _line(31, (70, "second part")),
        _line(42, (40, "2"), (70, "next row"), (400, "$2.00")),
    ])
    assert [r.get("description") for r in rows] == ["first part second part", "next row"]
    assert end.text.startswith("Total")


def test_continuation_with_an_amount_stops_the_parse(config: Config) -> None:
    with pytest.raises(PurchaseDocParseError, match="has text in amount"):
        _table(config, [
            _line(20, (40, "1"), (70, "first"), (400, "$1.00")),
            _line(31, (70, "more"), (400, "$2.00")),
        ])


def test_italic_line_is_a_note(config: Config) -> None:
    rows, _ = _table(config, [
        _line(20, (40, "1"), (70, "first"), (400, "$1.00")),
        _line(31, (70, "a remark"), font="Helvetica-Oblique"),
    ])
    assert rows[0].get("description") == "first" and rows[0].notes == ["a remark"]


def test_missing_table_end_stops_the_parse(config: Config) -> None:
    layout = config.settings.inputs.contract_layout
    header = _line(10, (40, "Ln"), (70, "Description"), (400, "Amount"))
    lines = [header, _line(20, (40, "1"), (70, "x"), (400, "$1.00"))]
    start, cols = pi.find_header(lines, HEADERS)
    with pytest.raises(PurchaseDocParseError, match="end of table"):
        pi.read_table(lines, start + 1, cols, "Total", {"description"}, layout)


def test_group_lines_by_top(config: Config) -> None:
    tol = config.settings.inputs.contract_layout.line_tolerance
    words = [Word("b", 50, 60, 30.5, "f"), Word("a", 10, 20, 30.0, "f"),
             Word("c", 10, 20, 41.0, "f")]
    lines = pi.group_lines(words, 1, tol)
    assert [ln.text for ln in lines] == ["a b", "c"]
