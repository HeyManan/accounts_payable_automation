"""The ledger: the persistent record of every document this tool processed (Task 8).

    ledger = load_ledger(config.settings.ledger_path)          # empty when there is no file
    record = make_record(extraction, match, status, exception_keys, run_id=..., supdoc_id=...,
                         config=config, recorded_at=...)
    append_records(config.settings.ledger_path, run_records)   # Task 11, after the outputs
    reset_ledger(config.settings.ledger_path, config.settings.outputs)   # keeps a backup

The file is `outputs.state_dir / outputs.ledger_file` (state/ledger.json, git-ignored): the
`Ledger` model as JSON. It is append-only: records are never edited or removed, and a
status change is a new record. A key is entered when any of its records is ENTERED
(`is_entered`), so a later HELD record (e.g. the DUP hold of a resend) never undoes an
entry. Every write is atomic (a temp file in the same folder, then a rename), so a crash
leaves the old ledger or the new one, never half of one.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from pydantic import AwareDatetime, ValidationError

from ap_automation.config import Config, Outputs
from ap_automation.core.dedupe import ENTERED, invoice_key
from ap_automation.core.extract import ExtractionResult
from ap_automation.models import Ledger, LedgerBilling, LedgerRecord, MatchResult
from ap_automation.models.types import DecisionStatus


class LedgerError(Exception):
    """The ledger file cannot be read or written safely."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _file_mode() -> int:
    """The mode a new file gets under the current umask (mkstemp creates 0600)."""
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


def load_ledger(path: Path) -> Ledger:
    """The ledger at `path`; an empty one when the file does not exist (first run).

    A file that cannot be read stops the run: it is the record of what was entered, so it
    is never replaced silently. Restore it from a backup, or reset it on purpose."""
    if not path.exists():
        return Ledger()
    try:
        return Ledger.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError) as exc:
        raise LedgerError(f"ledger {path} cannot be read: {exc}. It records what has been "
                          f"entered: restore it from a backup rather than deleting it") from exc


def _write_atomic(path: Path, ledger: Ledger) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(ledger.model_dump_json(indent=2))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, _file_mode())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def append_records(path: Path, records: Sequence[LedgerRecord]) -> Ledger:
    """Add records after the existing ones and write the file atomically. Returns the new
    ledger. Existing records are kept exactly as they were."""
    current = load_ledger(path)
    if not records:
        return current
    updated = Ledger(records=[*current.records, *records])
    _write_atomic(path, updated)
    return updated


def reset_ledger(
    path: Path, outputs: Outputs, clock: Callable[[], datetime] = _utc_now
) -> Path | None:
    """Start over with an empty ledger. The old file is renamed to
    `outputs.ledger_backup_name` in the same folder (never deleted) and its new path is
    returned; None when there was no ledger."""
    if not path.exists():
        return None
    stamp = clock().astimezone(timezone.utc).strftime(outputs.ledger_backup_timestamp)
    backup = path.with_name(outputs.ledger_backup_name.format(
        stem=path.stem, suffix=path.suffix, timestamp=stamp))
    if backup.exists():
        raise LedgerError(f"ledger backup {backup} already exists; not overwriting it")
    path.rename(backup)
    return backup


def is_entered(ledger: Ledger, vendor_id: str, key: str) -> bool:
    """True when any record for this vendor and invoice key (as stored) is ENTERED.
    The duplicate check uses `PriorDocuments.is_entered`, which also maps merged vendors
    and recomputes keys with the current rules."""
    return any(r.status == ENTERED and r.vendor_id == vendor_id and r.invoice_key == key
               for r in ledger.records)


def make_record(
    extraction: ExtractionResult,
    match: MatchResult | None,
    status: DecisionStatus,
    exception_keys: Sequence[str],
    *,
    run_id: str,
    supdoc_id: str,
    config: Config,
    recorded_at: AwareDatetime,
) -> LedgerRecord:
    """The ledger record for one decided document (Task 11 calls it for every document).

    What it billed: the matched purchase document with the bill total (net of retainage;
    negative for a credit). For a pay application also the gross work this period and the
    retainage withheld (negative). `hold_codes` are the codes of `exception_keys` today, so
    the record still reads right if a code is renamed later."""
    rules = config.rules
    codes = [getattr(rules.exception_codes, k).code for k in exception_keys]
    base = dict(status=status, exception_keys=list(exception_keys), hold_codes=codes,
                run_id=run_id, supdoc_id=supdoc_id, source_file=extraction.source_file,
                source_sha256=extraction.source_sha256, recorded_at=recorded_at)
    inv = extraction.invoice
    if inv is None:
        return LedgerRecord(**base)
    billed = []
    if match is not None and match.purchase_doc_no is not None and inv.total is not None:
        billed = [LedgerBilling(doc_no=match.purchase_doc_no, amount=inv.total)]
    gross = retainage = None
    app = inv.pay_app
    if app is not None and app.total_this_period is not None \
            and app.total_retainage_this_period is not None:
        gross, retainage = app.total_this_period, -app.total_retainage_this_period
    return LedgerRecord(
        **base, vendor_id=match.vendor_id if match else None, vendor_name=inv.vendor.name,
        invoice_key=invoice_key(inv.invoice_no, rules.duplicates.invoice_number),
        invoice_no_raw=inv.invoice_no, invoice_date=inv.invoice_date, doc_type=inv.doc_type,
        amount=inv.total, gross_amount=gross, retainage=retainage, billed_against=billed,
    )
