"""Tests for the ledger (core/ledger.py): load, atomic append, reset with a backup, and the
records built for decided documents. Ledgers live in tmp_path. No test calls the LLM."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from ap_automation.config import Config, ConfigError, load_config
from ap_automation.core import ledger as lg
from ap_automation.core import match as mt
from ap_automation.core.po_index import sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.models import Ledger, LedgerBilling, LedgerRecord, PurchaseDocIndex, ReferenceData
from tests.test_rules import RULES, SETTINGS, extraction

T0 = datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc)
SHA = "a" * 64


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


@pytest.fixture
def path(tmp_path: Path, config: Config) -> Path:
    return tmp_path / config.settings.outputs.ledger_file


def record(status: str = "ENTERED", key: str = "RER77310", vendor: str = "V1002",
           run_id: str = "R1", **changes) -> LedgerRecord:
    data = dict(vendor_id=vendor, invoice_key=key, invoice_no_raw=key, amount="7068.60",
                status=status, run_id=run_id, supdoc_id="APINBOX_0010",
                source_file="APINBOX_0010.pdf", source_sha256=SHA, recorded_at=T0)
    if status == "HELD":
        data.update(exception_keys=["duplicate"], hold_codes=["DUP"])
    return LedgerRecord.model_validate({**data, **changes})


def make(name: str, ref, index, config, status: str = "ENTERED", keys=()) -> LedgerRecord:
    e = extraction(name)
    m = mt.match_invoice(e.invoice, ref, index, config) if e.invoice else None
    return lg.make_record(e, m, status, list(keys), run_id="R1", supdoc_id=f"APINBOX_{name}",
                          config=config, recorded_at=T0)


# --- load and append -----------------------------------------------------------


def test_missing_ledger_is_empty(path: Path) -> None:
    assert lg.load_ledger(path) == Ledger()
    assert not path.exists()  # loading never creates it


def test_append_keeps_earlier_records(path: Path) -> None:
    first = record()
    lg.append_records(path, [first])
    before = lg.load_ledger(path)
    held = record("HELD", run_id="R2", supdoc_id="APINBOX_0017")
    after = lg.append_records(path, [held])
    assert after.records == [first, held]
    assert lg.load_ledger(path) == after
    assert after.records[0] == before.records[0]  # never edited


def test_append_nothing_does_not_write(path: Path) -> None:
    assert lg.append_records(path, []) == Ledger()
    assert not path.exists()


def test_append_is_atomic(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lg.append_records(path, [record()])
    original = path.read_bytes()

    def boom(*_args, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        lg.append_records(path, [record("HELD", run_id="R2")])
    assert path.read_bytes() == original
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]  # no temp file left


def test_corrupt_ledger_stops(path: Path) -> None:
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(lg.LedgerError, match="restore it from a backup"):
        lg.load_ledger(path)
    with pytest.raises(lg.LedgerError):
        lg.append_records(path, [record()])
    assert path.read_text(encoding="utf-8") == "{not json"  # left alone


# --- reset ---------------------------------------------------------------------


def test_reset_keeps_a_timestamped_backup(path: Path, config: Config) -> None:
    outputs = config.settings.outputs
    lg.append_records(path, [record()])
    content = path.read_bytes()
    backup = lg.reset_ledger(path, outputs, clock=lambda: T0)
    assert backup is not None and backup.parent == path.parent
    assert backup.name == outputs.ledger_backup_name.format(
        stem=path.stem, suffix=path.suffix, timestamp=T0.strftime(outputs.ledger_backup_timestamp))
    assert backup.read_bytes() == content
    assert not path.exists() and lg.load_ledger(path) == Ledger()


def test_reset_without_a_ledger_and_never_overwrites_a_backup(path: Path, config: Config) -> None:
    outputs = config.settings.outputs
    assert lg.reset_ledger(path, outputs) is None
    lg.append_records(path, [record()])
    lg.reset_ledger(path, outputs, clock=lambda: T0)
    lg.append_records(path, [record(run_id="R9")])
    with pytest.raises(lg.LedgerError, match="already exists"):
        lg.reset_ledger(path, outputs, clock=lambda: T0)
    assert lg.load_ledger(path).records[0].run_id == "R9"


@pytest.mark.parametrize("name, value, error", [
    ("ledger_backup_name", "{stem}.bak{suffix}", "must contain {timestamp}"),
    ("ledger_backup_name", "{stem}.{when}{suffix}", "use only"),
    ("ledger_backup_name", "old/{stem}.{timestamp}{suffix}", "not a path"),
    ("ledger_backup_timestamp", "today", "strftime"),
])
def test_backup_settings_are_validated(tmp_path: Path, name: str, value: str, error: str) -> None:
    text = SETTINGS.read_text(encoding="utf-8")
    current = load_config(SETTINGS, RULES).settings.outputs
    old = f'{name}: "{getattr(current, name)}"'
    assert old in text
    bad = tmp_path / SETTINGS.name
    root = SETTINGS.parent.parent
    bad.write_text(text.replace(old, f'{name}: "{value}"').replace(
        "project_root: ..", f"project_root: {root}"), encoding="utf-8")
    with pytest.raises(ConfigError, match=error):
        load_config(bad, RULES)


# --- is_entered: entered wins --------------------------------------------------


def test_entered_wins_over_a_later_held_record() -> None:
    ledger = Ledger(records=[record(), record("HELD", run_id="R2")])
    assert lg.is_entered(ledger, "V1002", "RER77310")
    assert not lg.is_entered(Ledger(records=[record("HELD")]), "V1002", "RER77310")
    assert not lg.is_entered(ledger, "V1007", "RER77310")


# --- records -------------------------------------------------------------------


def test_record_for_a_pay_application(ref, index, config) -> None:
    r = make("0003", ref, index, config)
    assert (r.vendor_id, r.invoice_no_raw, r.invoice_key, r.doc_type) == (
        "V1001", "GCP-0303", "GCP0303", "pay_application")
    assert (r.gross_amount, r.retainage, r.amount) == (
        Decimal("148500.00"), Decimal("-14850.00"), Decimal("133650.00"))
    assert r.billed_against == [LedgerBilling(doc_no="SC2410315-03", amount=Decimal("133650.00"))]
    assert r.source_sha256 == extraction("0003").source_sha256


def test_record_for_a_credit_and_an_invoice(ref, index, config) -> None:
    credit = make("0011", ref, index, config)
    assert credit.billed_against == [LedgerBilling(doc_no="PO2410315-008",
                                                   amount=Decimal("-2160.00"))]
    assert credit.gross_amount is None and credit.retainage is None
    assert make("0015", ref, index, config, "HELD", ["duplicate"]).invoice_key == "20417"


@pytest.mark.snapshot
def test_record_for_a_held_document(ref, index, config) -> None:
    r = make("0004", ref, index, config, "HELD", ["new_vendor", "other"])
    assert r.vendor_id is None and r.vendor_name == "Brightline Landscape Design LLC"
    assert r.hold_codes == [config.rules.exception_codes.new_vendor.code,
                            config.rules.exception_codes.other.code]
    assert r.billed_against == []


def test_record_without_an_invoice(config) -> None:
    e = extraction("0004").model_copy(update={"invoice": None})
    r = lg.make_record(e, None, "HELD", ["other"], run_id="R1", supdoc_id="APINBOX_0004",
                       config=config, recorded_at=T0)
    assert r.invoice_key is None and r.amount is None and r.source_file == e.source_file


def test_entered_record_must_be_consistent() -> None:
    with pytest.raises(ValidationError, match="add up to amount"):
        record(billed_against=[{"doc_no": "PO2410315-014", "amount": "1.00"}])
    with pytest.raises(ValidationError, match="gross_amount"):
        record(gross_amount="8000.00", retainage="-800.00")
    with pytest.raises(ValidationError, match="hold codes"):
        record(hold_codes=["DUP"])
    held = record("HELD", gross_amount="1.00", retainage="-5.00")  # held: kept as printed
    assert held.gross_amount == Decimal("1.00")


def test_ledger_roundtrips_exactly(path: Path, ref, index, config) -> None:
    records = [make("0003", ref, index, config), make("0011", ref, index, config),
               make("0004", ref, index, config, "HELD", ["new_vendor", "other"])]
    lg.append_records(path, records)
    assert lg.load_ledger(path).records == records


def test_merged_into_must_not_cycle(tmp_path: Path) -> None:
    text = RULES.read_text(encoding="utf-8")
    assert "    V1092: V1002\n" in text
    bad = tmp_path / RULES.name
    bad.write_text(text.replace("    V1092: V1002\n", "    V1092: V1002\n    V1002: V1092\n"),
                   encoding="utf-8")
    with pytest.raises(ConfigError, match="merge cycle"):
        load_config(SETTINGS, bad)
