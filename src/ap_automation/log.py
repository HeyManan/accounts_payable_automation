"""JSON Lines execution log: one line per pipeline event, for audit and rerun evidence.

Each line: {"timestamp", "run_id", "doc_id", "step", "result", "details"}.
The caller supplies the file path (from settings) and the run id.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_json(value: Any) -> Any:
    """json.dumps fallback for the types the pipeline uses."""
    if isinstance(value, Decimal):
        return str(value)  # keep exact cents; never via float
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    raise TypeError(f"cannot write {type(value).__name__} to the execution log")


class ExecutionLogger:
    """Append-only JSON Lines writer for one run."""

    def __init__(
        self,
        path: str | Path,
        run_id: str,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self._clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log_event(
        self,
        doc_id: str | None,
        step: str,
        result: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write one event and return it as written (after JSON conversion)."""
        record = {
            "timestamp": self._clock().isoformat(),
            "run_id": self.run_id,
            "doc_id": doc_id,
            "step": step,
            "result": result,
            "details": dict(details) if details else {},
        }
        line = json.dumps(record, default=_to_json, ensure_ascii=False, sort_keys=False)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return json.loads(line)
