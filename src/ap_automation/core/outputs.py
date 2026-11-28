"""Output writers (Task 10): the run's Decisions -> the deliverable files in the run folder.

    paths = write_outputs(decisions, run_dir, config, reference, logger)

No business logic: every value was decided by Tasks 6-9 and the pipeline. This module only
orders rows, formats values, checks the import file the way Sage Intacct would, and writes.

| File (settings.yaml outputs.files) | Rows | Columns |
|---|---|---|
| intacct_import   | one per BillLine of every entered bill, by SUPDOC_ID, LINE_NO 1, 2, 3 | the template's Import_Template header row |
| entrata_handoff  | one per EntrataRow (split rows stay separate) | the template's Entrata_Handoff header row |
| exception_log    | one per held document (HOLD), one per entered document with notes (INFO) | settings.yaml reports.exception_log_columns |
| approvals        | one per entered document | settings.yaml reports.approvals_columns |
| filled_template  | a copy of the template workbook, both tabs filled (reports.write_filled_template) | as the template |

Formats: dates with coding.date_format (MM/DD/YYYY); amounts as plain numbers with 2
decimals, no thousands separator, "-" for negatives; blank for a value not used; text in
reports.csv_encoding (UTF-8). Every file is written even when it has no rows (header only).

Before anything is written the whole import file is validated, because Intacct rejects the
full file if any row fails: required fields (Field_Guide "Required"), each bill's lines sum
to its amount owed, no forbidden GL, TASK_ID always with COST_TYPE_ID, text length. Any
failure raises OutputValidationError naming the bill and the field, and no file is written.
Files are written into a temporary folder inside the run folder and then moved into place.
"""

from __future__ import annotations

import csv
import os
import shutil
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel

from ap_automation.config import Config, Settings
from ap_automation.core import reference as refdata
from ap_automation.core.coding import format_date
from ap_automation.core.rules import summarize, usd
from ap_automation.log import ExecutionLogger
from ap_automation.models import BillLine, Decision, EntrataRow, ReferenceData
from ap_automation.models.types import CENT

LOG_STEP = "outputs"

# Internal enum values (models/types.py DecisionStatus and Severity).
ENTERED = "ENTERED"
HELD = "HELD"
HOLD = "HOLD"
INFO = "INFO"

_FIRST_DATA_ROW = 2  # the template tabs have one header row

# BillLine fields a line with a TASK_ID (cost code) must also have (Field_Guide: required
# for HPC job cost lines, retainage lines included).
TASK_COMPANIONS = ("project_id", "cost_type_id", "reference_no")


class OutputError(ValueError):
    """The outputs cannot be written (template unreadable, inconsistent decisions)."""


class OutputValidationError(OutputError):
    """The import file would be rejected; nothing was written. `errors` lists every failure."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__("outputs not written, the import file would be rejected:\n  - "
                         + "\n  - ".join(self.errors))


# ---------------------------------------------------------------------------
# Tables and formatting
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Table:
    """One output file's content: headers and rows of cell values (not yet text)."""

    file_name: str
    headers: list[str]
    rows: list[list[Any]]


def field_name(header: str) -> str:
    """Template header -> model field name ("BILL_NO" -> bill_no, "Post Month" -> post_month)."""
    return "_".join(header.strip().lower().split())


def money_text(value: Decimal) -> str:
    """1271.29, -14850.00: two decimals, no thousands separator, never scientific."""
    cents = value.quantize(CENT)
    return format(cents if cents else abs(cents), "f")  # no "-0.00"


def cell_text(value: Any, settings: Settings) -> str:
    """How every file writes a value: blank for None, dates and amounts formatted."""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return money_text(value)
    if isinstance(value, date):
        return format_date(value, settings)
    return str(value)


def joined(values: Iterable[str], settings: Settings) -> str:
    return settings.reports.list_separator.join(values)


def by_document(decisions: Iterable[Decision]) -> list[Decision]:
    """Document order: by SUPDOC_ID (stable for equal IDs)."""
    return sorted(decisions, key=lambda d: d.supdoc_id)


# ---------------------------------------------------------------------------
# The template
# ---------------------------------------------------------------------------


def _sheet(wb: openpyxl.Workbook, name: str, config: Config) -> Worksheet:
    if name not in wb.sheetnames:
        raise OutputError(f"{config.settings.inputs.import_template.path.name}: sheet "
                          f"{name!r} not found")
    return wb[name]


def _header_row(ws: Worksheet) -> list[str]:
    headers = [str(c.value).strip() for c in ws[1] if c.value is not None]
    if not headers:
        raise OutputError(f"sheet {ws.title!r} has no header row")
    return headers


@dataclass(frozen=True)
class TemplateInfo:
    intacct_headers: list[str]
    entrata_headers: list[str]
    required: frozenset[str]  # Intacct headers the Field_Guide marks required


def read_template(config: Config) -> TemplateInfo:
    """Header rows of both import tabs and the required fields from the Field_Guide."""
    tpl = config.settings.inputs.import_template
    wb = openpyxl.load_workbook(tpl.path, read_only=True, data_only=True)
    try:
        intacct = _header_row(_sheet(wb, tpl.sheets.intacct_import, config))
        entrata = _header_row(_sheet(wb, tpl.sheets.entrata_handoff, config))
        required = _required_fields(_sheet(wb, tpl.sheets.field_guide, config), config)
    finally:
        wb.close()
    _check_columns(intacct, BillLine, tpl.sheets.intacct_import)
    _check_columns(entrata, EntrataRow, tpl.sheets.entrata_handoff)
    unknown = sorted(required - set(intacct))
    if unknown:
        raise OutputError(f"{tpl.sheets.field_guide}: required fields {unknown} are not "
                          f"columns of {tpl.sheets.intacct_import}")
    return TemplateInfo(intacct, entrata, required)


def _required_fields(ws: Worksheet, config: Config) -> frozenset[str]:
    guide = config.settings.inputs.import_template.field_guide
    wanted = {guide.field.casefold(), guide.required.casefold()}
    marks = {v.strip().casefold() for v in guide.required_values}
    rows = ws.iter_rows(values_only=True)
    for row in rows:  # the header row is the first one naming both columns
        cells = [str(v).strip().casefold() if v is not None else "" for v in row]
        if wanted <= set(cells):
            f_col, r_col = cells.index(guide.field.casefold()), cells.index(guide.required.casefold())
            break
    else:
        raise OutputError(f"{ws.title}: no header row with {guide.field!r} and "
                          f"{guide.required!r}")
    required = set()
    for row in rows:
        if len(row) <= max(f_col, r_col) or row[f_col] is None:
            continue
        if str(row[r_col] or "").strip().casefold() in marks:
            required.add(str(row[f_col]).strip())
    return frozenset(required)


def _check_columns(headers: Sequence[str], model: type[BaseModel], sheet: str) -> None:
    fields = [field_name(h) for h in headers]
    missing = [f for f in model.model_fields if f not in fields]
    unknown = [h for h, f in zip(headers, fields) if f not in model.model_fields]
    if missing or unknown or len(set(fields)) != len(fields):
        raise OutputError(f"template tab {sheet} does not match {model.__name__}: columns "
                          f"without a field {unknown}, fields without a column {missing}")


# ---------------------------------------------------------------------------
# Validation (before anything is written)
# ---------------------------------------------------------------------------


def _bill_name(d: Decision) -> str:
    bill = d.bill_lines[0].bill_no if d.bill_lines else d.invoice_no
    return f"{d.supdoc_id} (bill {bill})"


def validate_bill_lines(decisions: Sequence[Decision], template: TemplateInfo,
                        config: Config) -> list[str]:
    """Every failure Intacct would reject the file for, naming the bill and the field."""
    settings, rules = config.settings, config.rules
    limit = settings.coding.max_text_length
    header_of = {field_name(h): h for h in template.intacct_headers}
    errors: list[str] = []
    for d in decisions:
        if not d.bill_lines:
            continue
        bill = _bill_name(d)
        if d.status != ENTERED:
            errors.append(f"{bill}: bill lines on a document that is {d.status}")
        if [ln.line_no for ln in d.bill_lines] != list(range(1, len(d.bill_lines) + 1)):
            errors.append(f"{bill}: {header_of['line_no']} must be 1, 2, 3 ... in order")
        total = sum((ln.amount for ln in d.bill_lines), Decimal(0))
        if d.amount is None:
            errors.append(f"{bill}: the amount owed is not known")
        elif total != d.amount:
            errors.append(f"{bill}: {header_of['amount']} lines add up to {usd(total)}, not "
                          f"the amount owed {usd(d.amount)}")
        for ln in d.bill_lines:
            where = f"{bill} line {ln.line_no}"
            for header in template.intacct_headers:
                if header in template.required and cell_text(
                        getattr(ln, field_name(header)), settings) == "":
                    errors.append(f"{where}: {header} is required")
            if refdata.is_gl_forbidden(rules, ln.acct_no):
                errors.append(f"{where}: {header_of['acct_no']} {ln.acct_no} is a forbidden "
                              f"account")
            # Row-level consistency only (Field_Guide "Conditional"): a cost code needs its
            # project, cost type and reference; a project needs a cost code. Which lines
            # are job cost is not decided here.
            if ln.task_id is not None:
                for name in TASK_COMPANIONS:
                    if getattr(ln, name) is None:
                        errors.append(f"{where}: {header_of['task_id']} {ln.task_id} needs a "
                                      f"{header_of[name]}")
            elif ln.project_id is not None:
                errors.append(f"{where}: {header_of['project_id']} {ln.project_id} needs a "
                              f"{header_of['task_id']}")
            for name in ("description", "line_memo"):
                text = getattr(ln, name)
                if len(text) > limit:
                    errors.append(f"{where}: {header_of[name]} is {len(text)} characters "
                                  f"(max {limit})")
    return errors


def validate_entrata_rows(decisions: Sequence[Decision], template: TemplateInfo,
                          config: Config) -> list[str]:
    limit = config.settings.coding.max_text_length
    header_of = {field_name(h): h for h in template.entrata_headers}
    errors: list[str] = []
    for d in decisions:
        if not d.entrata_rows:
            continue
        where = f"{d.supdoc_id} (invoice {d.entrata_rows[0].invoice_no})"
        if d.status != ENTERED:
            errors.append(f"{where}: Entrata rows on a document that is {d.status}")
        total = sum((r.amount for r in d.entrata_rows), Decimal(0))
        if d.amount is None:
            errors.append(f"{where}: the amount owed is not known")
        elif total != d.amount:
            errors.append(f"{where}: {header_of['amount']} rows add up to {usd(total)}, not "
                          f"the amount owed {usd(d.amount)}")
        for i, row in enumerate(d.entrata_rows, start=1):
            if len(row.description) > limit:
                errors.append(f"{where} row {i}: {header_of['description']} is "
                              f"{len(row.description)} characters (max {limit})")
    return errors


# ---------------------------------------------------------------------------
# The four tables
# ---------------------------------------------------------------------------


def _model_rows(models: Iterable[BaseModel], headers: Sequence[str]) -> list[list[Any]]:
    return [[getattr(m, field_name(h)) for h in headers] for m in models]


def intacct_table(decisions: Sequence[Decision], template: TemplateInfo,
                  config: Config) -> Table:
    lines = [ln for d in by_document(decisions) for ln in d.bill_lines]
    return Table(config.settings.outputs.files.intacct_import, template.intacct_headers,
                 _model_rows(lines, template.intacct_headers))


def entrata_table(decisions: Sequence[Decision], template: TemplateInfo,
                  config: Config) -> Table:
    rows = [r for d in by_document(decisions) for r in d.entrata_rows]
    return Table(config.settings.outputs.files.entrata_handoff, template.entrata_headers,
                 _model_rows(rows, template.entrata_headers))


def vendor_name(d: Decision, ref: ReferenceData) -> str | None:
    """The vendor master name; the name as printed when the vendor is not identified."""
    vendor = refdata.vendor(ref, d.vendor_id) if d.vendor_id else None
    return vendor.name if vendor is not None else d.vendor_name


def _info_notes(d: Decision) -> list[str]:
    notes = [c.reason for c in d.checks if not c.passed and c.severity == INFO]
    return list(dict.fromkeys([*notes, *d.info_notes]))


def exception_log_rows(d: Decision, ref: ReferenceData, config: Config) -> list[dict[str, Any]]:
    """One row for a held document (every code and reason), one for an entered document
    with notes (INFO, no code), none otherwise."""
    settings, rules = config.settings, config.rules
    notes = _info_notes(d)
    base = dict(source_file=d.source_file, vendor_id=d.vendor_id,
                vendor_name=vendor_name(d, ref), invoice_no=d.invoice_no, amount=d.amount,
                confidence=d.confidence, confidence_reason=d.confidence_reason)
    if d.status == HELD:
        summary = summarize(d.checks, rules)
        order = {k: i for i, k in enumerate(summary.exception_keys)}
        holds = sorted((c for c in d.checks if not c.passed and c.severity == HOLD),
                       key=lambda c: order[c.exception_key])  # type: ignore[index]
        fmt = settings.reports.hold_reason_format
        reasons = [fmt.format(code=getattr(rules.exception_codes, c.exception_key).code,  # type: ignore[arg-type]
                              reason=c.reason) for c in holds]
        return [dict(base, status=HOLD, exception_codes=joined(summary.codes, settings),
                     reasons=joined([*reasons, *notes], settings), primary_route=d.routes[0],
                     routes=joined(d.routes, settings))]
    if notes:
        return [dict(base, status=INFO, exception_codes=None, reasons=joined(notes, settings),
                     primary_route=None, routes=None)]
    return []


def exception_log_table(decisions: Sequence[Decision], ref: ReferenceData,
                        config: Config) -> Table:
    columns = config.settings.reports.exception_log_columns
    rows = [r for d in by_document(decisions) for r in exception_log_rows(d, ref, config)]
    return Table(config.settings.outputs.files.exception_log, list(columns.values()),
                 [[r[f] for f in columns] for r in rows])


def approvals_row(d: Decision, ref: ReferenceData, config: Config) -> dict[str, Any]:
    settings = config.settings
    labels = settings.reports
    return dict(
        source_file=d.source_file, vendor_id=d.vendor_id, vendor_name=vendor_name(d, ref),
        invoice_no=d.invoice_no,
        doc_type=labels.doc_type_labels[d.doc_type] if d.doc_type else None,
        system=d.system,
        category=labels.category_labels[d.category] if d.category else None,
        amount=d.amount, approvers=joined(d.approvers, settings),
        approval_basis=joined(d.approval_basis, settings),
    )


def approvals_table(decisions: Sequence[Decision], ref: ReferenceData, config: Config) -> Table:
    columns = config.settings.reports.approvals_columns
    rows = [approvals_row(d, ref, config) for d in by_document(decisions)
            if d.status == ENTERED]
    return Table(config.settings.outputs.files.approvals, list(columns.values()),
                 [[r[f] for f in columns] for r in rows])


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def write_csv(table: Table, folder: Path, settings: Settings) -> Path:
    path = folder / table.file_name
    with path.open("w", encoding=settings.reports.csv_encoding, newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(table.headers)
        writer.writerows([cell_text(v, settings) for v in row] for row in table.rows)
    return path


def _xlsx_value(value: Any, settings: Settings) -> Any:
    """Amounts and line numbers stay numbers (as in Example_Completed); the rest is the CSV
    text, so dates read MM/DD/YYYY and IDs keep their leading zeros."""
    if isinstance(value, Decimal):
        return value.quantize(CENT)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = cell_text(value, settings)
    return text if text != "" else None


def _fill(ws: Worksheet, table: Table, settings: Settings) -> None:
    if _header_row(ws) != table.headers:
        raise OutputError(f"template tab {ws.title} header row changed while writing")
    if table.rows:  # keep any notes below the header under the data
        ws.insert_rows(_FIRST_DATA_ROW, amount=len(table.rows))
    for r, row in enumerate(table.rows, start=_FIRST_DATA_ROW):
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c, value=_xlsx_value(value, settings))
            if isinstance(value, Decimal):
                cell.number_format = settings.reports.xlsx_amount_format
    if ws.auto_filter.ref:
        last = get_column_letter(len(table.headers))
        ws.auto_filter.ref = f"A1:{last}{max(_FIRST_DATA_ROW, len(table.rows) + 1)}"


def write_filled_template(intacct: Table, entrata: Table, folder: Path, config: Config) -> Path:
    tpl = config.settings.inputs.import_template
    path = folder / config.settings.outputs.files.filled_template
    wb = openpyxl.load_workbook(tpl.path)
    try:
        _fill(_sheet(wb, tpl.sheets.intacct_import, config), intacct, config.settings)
        _fill(_sheet(wb, tpl.sheets.entrata_handoff, config), entrata, config.settings)
        wb.save(path)
    finally:
        wb.close()
    return path


def _move_into_place(staged: Sequence[Path], run_dir: Path) -> list[Path]:
    """Rename every staged file into the run folder; undo the moves if one fails."""
    moved: list[Path] = []
    try:
        for src in staged:
            dst = run_dir / src.name
            os.replace(src, dst)
            moved.append(dst)
    except OSError:
        for dst in moved:
            dst.unlink(missing_ok=True)
        raise
    return moved


def write_outputs(
    decisions: Sequence[Decision],
    run_dir: str | Path,
    config: Config,
    reference: ReferenceData,
    logger: ExecutionLogger | None = None,
) -> list[Path]:
    """Validate, then write every deliverable file into `run_dir`. Returns the paths written,
    in the order of the table in the module docstring. Raises OutputValidationError (and
    writes nothing) when the import file would be rejected. With a logger, writes one
    execution-log event: the files and their row counts, or the validation errors."""
    run_dir = Path(run_dir)
    settings = config.settings
    decisions = by_document(decisions)  # errors and rows in document order
    template = read_template(config)
    errors = (validate_bill_lines(decisions, template, config)
              + validate_entrata_rows(decisions, template, config))
    if errors:
        if logger is not None:
            logger.log_event(None, LOG_STEP, "ERROR", {"run_dir": run_dir, "errors": errors})
        raise OutputValidationError(errors)

    intacct = intacct_table(decisions, template, config)
    entrata = entrata_table(decisions, template, config)
    tables = [intacct, entrata, exception_log_table(decisions, reference, config),
              approvals_table(decisions, reference, config)]
    counts = {t.file_name: len(t.rows) for t in tables}

    run_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=settings.outputs.staging_prefix, dir=run_dir))
    try:
        staged = [write_csv(t, staging, settings) for t in tables]
        if settings.reports.write_filled_template:
            staged.append(write_filled_template(intacct, entrata, staging, config))
            counts[settings.outputs.files.filled_template] = len(intacct.rows) + len(entrata.rows)
        written = _move_into_place(staged, run_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    if logger is not None:
        logger.log_event(None, LOG_STEP, "OK", {
            "run_dir": run_dir,
            "files": [{"file": p.name, "rows": counts[p.name]} for p in written],
        })
    return written

