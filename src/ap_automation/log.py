"""JSON Lines execution log: one line per pipeline event, for audit and rerun evidence.

Each line: {"timestamp", "run_id", "doc_id", "step", "result", "details"}.
The caller supplies the file path (from settings) and the run id.

With `root` (the project root), no absolute machine path is written: every Path becomes
relative to the root (`relative_path`), and the root prefix is removed from text such as
error messages (`relativize`). The manifest uses the same helpers.
"""

from __future__ import annotations

import json
import os
import sys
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


# Where the code and Python live: frames in a traceback name these. The package's own folder
# is shown from `src/`; Python's folders from below their prefix.
_CODE_ROOT = Path(__file__).resolve().parents[2]
_PYTHON_ROOTS = {Path(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix)}


def _prefixes(root: Path) -> list[tuple[str, str]]:
    """(prefix, replacement) pairs, longest first: the project root, the code root and
    Python's folders are removed; the home folder becomes "~". Each as written and resolved
    (they differ through symlinks, e.g. /var -> /private/var)."""
    pairs: dict[str, str] = {}
    for base in (root, _CODE_ROOT, *_PYTHON_ROOTS):
        for form in {str(base), str(base.resolve())}:
            pairs.setdefault(form.rstrip(os.sep) + os.sep, "")
    for form in {str(Path.home()), str(Path.home().resolve())}:
        pairs.setdefault(form.rstrip(os.sep) + os.sep, "~" + os.sep)
    return sorted(pairs.items(), key=lambda kv: len(kv[0]), reverse=True)


def relative_path(path: str | Path, root: Path) -> str:
    """`path` relative to `root` with "/" separators; `..` steps when it is outside the root."""
    p = Path(path)
    if not p.is_absolute():
        return p.as_posix()
    for base in {root, root.resolve()}:
        try:
            return p.relative_to(base).as_posix() or "."
        except ValueError:
            pass
    try:
        return Path(os.path.relpath(p.resolve(), root.resolve())).as_posix()
    except ValueError:  # another drive on Windows: no relative form; keep only the name
        return p.name


def relativize(value: Any, root: Path) -> Any:
    """A JSON-ready copy of `value` with every Path relative to `root`, and in strings
    (messages, tracebacks) the root, code and Python folder prefixes removed."""
    if isinstance(value, Path):
        return relative_path(value, root)
    if isinstance(value, str):
        for prefix, replacement in _prefixes(root):
            value = value.replace(prefix, replacement)
        return value
    if isinstance(value, Mapping):
        return {k: relativize(v, root) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [relativize(v, root) for v in value]
    if isinstance(value, BaseModel):
        return relativize(value.model_dump(mode="json"), root)
    return value


class ExecutionLogger:
    """Append-only JSON Lines writer for one run."""

    def __init__(
        self,
        path: str | Path,
        run_id: str,
        clock: Callable[[], datetime] = _utc_now,
        root: Path | None = None,
    ) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self._clock = clock
        self.root = root   # project root: paths are written relative to it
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
        if self.root is not None:
            record = relativize(record, self.root)
        line = json.dumps(record, default=_to_json, ensure_ascii=False, sort_keys=False)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return json.loads(line)
