"""Tests for the JSON Lines execution logger."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from ap_automation.log import ExecutionLogger

FIELDS = {"timestamp", "run_id", "doc_id", "step", "result", "details"}
FIXED = datetime(2026, 10, 15, 9, 30, tzinfo=timezone.utc)


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_writes_one_valid_json_line_per_event(tmp_path: Path) -> None:
    path = tmp_path / "run" / "execution_log.jsonl"
    logger = ExecutionLogger(path, run_id="RUN-1", clock=lambda: FIXED)
    logger.log_event("APINBOX_0001", "extract", "ok", {"pages": 2})
    logger.log_event("APINBOX_0002", "rules", "hold", {"code": "X"})

    records = _lines(path)
    assert len(records) == 2
    for record in records:
        assert set(record) == FIELDS
        assert record["run_id"] == "RUN-1"
        assert record["timestamp"] == FIXED.isoformat()
    assert records[0]["doc_id"] == "APINBOX_0001"
    assert records[0]["step"] == "extract"
    assert records[0]["result"] == "ok"
    assert records[0]["details"] == {"pages": 2}


def test_appends_across_logger_instances(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    ExecutionLogger(path, "RUN-1").log_event("A", "s", "ok", {})
    ExecutionLogger(path, "RUN-2").log_event("B", "s", "ok", {})
    assert [r["run_id"] for r in _lines(path)] == ["RUN-1", "RUN-2"]


def test_default_timestamp_is_utc_iso(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    ExecutionLogger(path, "RUN-1").log_event(None, "run", "start")
    ts = datetime.fromisoformat(_lines(path)[0]["timestamp"])
    assert ts.utcoffset() is not None and ts.utcoffset().total_seconds() == 0


def test_run_level_event_without_doc_or_details(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    ExecutionLogger(path, "RUN-1").log_event(None, "run", "start")
    record = _lines(path)[0]
    assert record["doc_id"] is None
    assert record["details"] == {}


def test_decimals_dates_and_paths_serialise_exactly(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    logger = ExecutionLogger(path, "RUN-1", clock=lambda: FIXED)
    returned = logger.log_event(
        "D1",
        "coding",
        "ok",
        {"amount": Decimal("9697.59"), "bill_date": date(2026, 9, 18), "file": Path("a/b.pdf")},
    )
    details = _lines(path)[0]["details"]
    assert details == {"amount": "9697.59", "bill_date": "2026-09-18", "file": "a/b.pdf"}
    assert returned["details"] == details


def test_unserialisable_value_raises(tmp_path: Path) -> None:
    logger = ExecutionLogger(tmp_path / "log.jsonl", "RUN-1")
    with pytest.raises(TypeError):
        logger.log_event("D1", "s", "ok", {"bad": object()})
