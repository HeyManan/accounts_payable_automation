"""Reference data: load the master data and bill history workbooks into ReferenceData.

    load = load_reference(config, logger)
    ref = load.data                      # ReferenceData (Task 2 model)
    load.warnings                        # what the loader noticed but did not stop for

Loading rules:
- Workbook paths, sheet names and column headers come from settings.yaml. Columns are found
  by header text (case and spacing ignored), never by position. A missing sheet or column
  stops the load with a message naming the sheet, the header and the settings key.
- IDs stay text. A number that arrives where text is expected is written without ".0"; a
  zero-padded number format ("00000") restores the leading zeros. A history ID that came in
  as a number and no longer matches the master data stops the load (leading zeros lost).
- Money is converted from the cell value to Decimal and rounded with rules.yaml rounding.
  A float is never kept.
- The table ends at its first blank row or at its Total row. Rows below it must be notes (a
  single filled cell); they are skipped and reported. Anything else below the table stops the
  load rather than dropping data.

Validation that stops the load (ReferenceDataError) and warnings that do not are listed in
_validate_master and _check_history_ids. Warnings are returned with the data so later steps
(matching) can hold the documents they affect.

The lookup helpers at the end are pure functions over ReferenceData: no I/O.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from openpyxl import load_workbook
from openpyxl.workbook.workbook import Workbook
from pydantic import BaseModel, ValidationError

from ap_automation.config import (
    Categories,
    Config,
    HistoryWorkbook,
    MasterDataSheets,
    MasterDataWorkbook,
    Rules,
    SheetColumns,
    WorkbookFormat,
)
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    AllocationShare,
    CostCode,
    CostType,
    DataModel,
    Department,
    EntrataGLAccount,
    Entity,
    HistoryBill,
    IntacctGLAccount,
    Period,
    Project,
    ReferenceData,
    Vendor,
)

LOG_STEP = "reference_load"


class ReferenceDataError(Exception):
    """A reference workbook is missing, malformed, or disagrees with the configuration."""


# ---------------------------------------------------------------------------
# Load results
# ---------------------------------------------------------------------------

WarningKind = Literal[
    "inactive_vendor",  # vendor status is not the active status (kept, but not usable)
    "project_system_conflict",  # Projects AP System disagrees with the status's category
    "unknown_cost_type",  # a cost code allows a cost type that is not on Cost_Types
    "unknown_vendor_default",  # vendor default GL / owner dept not in the master data
    "open_periods",  # not exactly one open period
    "allocation_total",  # Allocation_Table Total row disagrees with the sum of the shares
    "amount_rounded",  # a money cell had fractions of a cent and was rounded
    "history_unmatched_id",  # a history ID (typed as text) is not in the master data
    "vendor_data_unreadable",  # an optional vendor cell could not be read; field left unknown
]

# What the vendor master says about a vendor's insurance certificate (see coi_status).
CoiStatus = Literal["date", "not_applicable", "unreadable", "missing"]


class LoadWarning(DataModel):
    """Something the loader noticed but did not stop for."""

    kind: WarningKind
    sheet: str
    key: str | None = None  # the record it concerns, e.g. a vendor or project ID
    field: str | None = None  # the model field it concerns, e.g. "coi_expiration"
    row: int | None = None
    message: str


class SkippedRow(DataModel):
    row: int
    reason: str
    text: str | None = None


class SheetReport(DataModel):
    sheet: str
    rows_loaded: int
    skipped: list[SkippedRow] = []


class WorkbookReport(DataModel):
    workbook: str
    sheets: list[SheetReport]
    warnings: list[LoadWarning] = []


class ReferenceLoad(DataModel):
    """ReferenceData plus what was reported while loading it."""

    data: ReferenceData
    reports: list[WorkbookReport]

    @property
    def warnings(self) -> list[LoadWarning]:
        return [w for report in self.reports for w in report.warnings]

    def warnings_for(self, kind: WarningKind, key: str | None = None) -> list[LoadWarning]:
        return [w for w in self.warnings if w.kind == kind and (key is None or w.key == key)]


# ---------------------------------------------------------------------------
# Reading a sheet as a table
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Cell:
    value: Any
    number_format: str | None


@dataclass(frozen=True)
class _Row:
    number: int  # 1-based Excel row
    cells: dict[str, _Cell]  # model field -> cell


@dataclass
class _Table:
    sheet: str
    headers: dict[str, str]  # model field -> header text (as configured)
    rows: list[_Row]
    totals: list[_Row]
    skipped: list[SkippedRow]

    def report(self) -> SheetReport:
        return SheetReport(sheet=self.sheet, rows_loaded=len(self.rows), skipped=self.skipped)


def _normalize_header(value: Any) -> str:
    return " ".join(str(value).split()).casefold() if value is not None else ""


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _read_table(
    wb: Workbook,
    workbook: str,
    sheet: str,
    columns: SheetColumns,
    columns_key: str,
    total_label: str | None = None,
) -> _Table:
    """Read one sheet: header row = first non-blank row; columns found by header text."""
    if sheet not in wb.sheetnames:
        raise ReferenceDataError(
            f"{workbook}: sheet '{sheet}' not found; sheets are {wb.sheetnames}"
        )
    wanted = columns.headers()
    id_field = next(iter(wanted))
    rows = enumerate(wb[sheet].iter_rows(min_row=1), start=1)

    header: tuple[Any, ...] | None = None
    for _, raw in rows:
        if any(not _is_blank(c.value) for c in raw):
            header = raw
            break
    if header is None:
        raise ReferenceDataError(f"{workbook}, sheet '{sheet}': sheet is empty")

    index: dict[str, int] = {}
    for pos, cell in enumerate(header):
        key = _normalize_header(cell.value)
        if not key:
            continue
        if key in index:
            raise ReferenceDataError(
                f"{workbook}, sheet '{sheet}': column '{cell.value}' appears more than once"
            )
        index[key] = pos
    missing = [(f, h) for f, h in wanted.items() if _normalize_header(h) not in index]
    if missing:
        names = "; ".join(f"'{h}' (settings.yaml {columns_key}.{f})" for f, h in missing)
        found = [c.value for c in header if not _is_blank(c.value)]
        raise ReferenceDataError(
            f"{workbook}, sheet '{sheet}': column not found: {names}. Headers found: {found}"
        )
    positions = {f: index[_normalize_header(h)] for f, h in wanted.items()}

    table = _Table(sheet=sheet, headers=wanted, rows=[], totals=[], skipped=[])
    ended_by: str | None = None
    for number, raw in rows:
        values = [c.value for c in raw]
        filled = [v for v in values if not _is_blank(v)]
        if not filled:
            if table.rows and ended_by is None:
                ended_by = f"blank row {number}"
            continue
        cells = {
            f: _Cell(raw[p].value, getattr(raw[p], "number_format", None))
            if p < len(raw)
            else _Cell(None, None)
            for f, p in positions.items()
        }
        first = cells[id_field].value
        if (
            total_label is not None
            and isinstance(first, str)
            and _normalize_header(first) == _normalize_header(total_label)
        ):
            table.totals.append(_Row(number, cells))
            table.skipped.append(SkippedRow(row=number, reason="total row", text=str(first)))
            ended_by = ended_by or f"total row {number}"
            continue
        if ended_by is not None:
            if len(filled) == 1:
                table.skipped.append(
                    SkippedRow(row=number, reason="note below the table", text=str(filled[0]))
                )
                continue
            raise ReferenceDataError(
                f"{workbook}, sheet '{sheet}': row {number} has data below the end of the "
                f"table ({ended_by}). Remove the gap or the stray values; rows below the "
                f"table must be single-cell notes."
            )
        table.rows.append(_Row(number, cells))
    return table


# ---------------------------------------------------------------------------
# Cell conversion
# ---------------------------------------------------------------------------


class _CellError(ValueError):
    pass


@dataclass(frozen=True)
class _NotApplicable:
    """A date cell holding a not-applicable marker such as "N/A"."""

    text: str


@dataclass(frozen=True)
class _Unreadable:
    """A cell in a lenient column that could not be converted."""

    text: str  # the cell as written
    reason: str


_ZERO_PAD = re.compile(r"0+")


@dataclass
class _Converter:
    """Turns workbook cells into model values, using the configured formats."""

    fmt: WorkbookFormat
    quantum: Decimal
    rounding_mode: str
    warnings: list[LoadWarning] = field(default_factory=list)

    def text(self, cell: _Cell) -> str | None:
        value = cell.value
        if _is_blank(value):
            return None
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, bool) or isinstance(value, (datetime, date)):
            raise _CellError(f"expected text, got {value!r}")
        if isinstance(value, float):
            if not value.is_integer():
                raise _CellError(f"expected text or a whole number, got {value!r}")
            value = int(value)
        if isinstance(value, int):
            text = str(value)
            fmt = cell.number_format or ""
            if _ZERO_PAD.fullmatch(fmt) and len(fmt) > len(text) and value >= 0:
                text = text.zfill(len(fmt))  # "00000" format shows 1540 as 01540
            return text
        raise _CellError(f"expected text, got {type(value).__name__}")

    @staticmethod
    def decimal(value: Any) -> Decimal | None:
        if _is_blank(value):
            return None
        if isinstance(value, bool):
            raise _CellError(f"expected a number, got {value!r}")
        if isinstance(value, Decimal):
            result = value
        elif isinstance(value, int):
            result = Decimal(value)
        elif isinstance(value, float):
            result = Decimal(repr(value))  # shortest round-trip text: 9697.59 -> "9697.59"
        elif isinstance(value, str):
            try:
                result = Decimal(value.strip())
            except InvalidOperation:
                raise _CellError(f"expected a number, got {value!r}") from None
        else:
            raise _CellError(f"expected a number, got {type(value).__name__}")
        if not result.is_finite():
            raise _CellError(f"expected a finite number, got {value!r}")
        return result

    def money(self, cell: _Cell, sheet: str, row: int, header: str) -> Decimal | None:
        amount = self.decimal(cell.value)
        if amount is None:
            return None
        rounded = amount.quantize(self.quantum, rounding=self.rounding_mode)
        if rounded != amount:
            self.warnings.append(
                LoadWarning(
                    kind="amount_rounded",
                    sheet=sheet,
                    row=row,
                    message=f"column '{header}': {amount} rounded to {rounded}",
                )
            )
        return rounded

    def fraction(self, cell: _Cell) -> Decimal | None:
        value = cell.value
        if isinstance(value, str) and value.strip().endswith("%"):
            pct = self.decimal(value.strip()[:-1])
            return None if pct is None else pct / 100
        return self.decimal(value)

    def is_not_applicable(self, value: Any) -> bool:
        return isinstance(value, str) and value.strip().casefold() in {
            v.casefold() for v in self.fmt.not_applicable_values
        }

    def date(self, cell: _Cell) -> date | _NotApplicable | None:
        value = cell.value
        if _is_blank(value):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            if self.is_not_applicable(value):
                return _NotApplicable(value.strip())
            for pattern in self.fmt.date_formats:
                try:
                    return datetime.strptime(value.strip(), pattern).date()
                except ValueError:
                    continue
            raise _CellError(
                f"'{value}' is not a date in any of the formats {self.fmt.date_formats}"
            )
        raise _CellError(f"expected a date, got {value!r}")

    def flag(self, cell: _Cell) -> bool | None:
        value = cell.value
        if _is_blank(value):
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            key = value.strip().casefold()
            if key in {v.casefold() for v in self.fmt.true_values}:
                return True
            if key in {v.casefold() for v in self.fmt.false_values}:
                return False
        raise _CellError(
            f"expected one of {self.fmt.true_values + self.fmt.false_values}, got {value!r}"
        )

    def text_list(self, cell: _Cell) -> list[str]:
        text = self.text(cell)
        if text is None:
            return []
        return [part.strip() for part in text.split(self.fmt.list_separator) if part.strip()]


Kind = Literal["text", "money", "fraction", "date", "flag", "list", "raw"]


def _convert_row(
    conv: _Converter,
    table: _Table,
    row: _Row,
    kinds: Mapping[str, Kind],
    workbook: str,
    lenient: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Convert one row. A bad cell stops the load, unless its field is lenient: then the
    value is an _Unreadable for the sheet's own code to handle."""
    values: dict[str, Any] = {}
    for name, header in table.headers.items():
        cell = row.cells[name]
        kind = kinds[name]
        try:
            if kind == "text":
                values[name] = conv.text(cell)
            elif kind == "money":
                values[name] = conv.money(cell, table.sheet, row.number, header)
            elif kind == "fraction":
                values[name] = conv.fraction(cell)
            elif kind == "date":
                values[name] = conv.date(cell)
            elif kind == "flag":
                values[name] = conv.flag(cell)
            elif kind == "list":
                values[name] = conv.text_list(cell)
            else:  # raw: converted by the sheet's own code
                values[name] = cell.value
        except _CellError as exc:
            if name in lenient:
                values[name] = _Unreadable(str(cell.value).strip(), str(exc))
                continue
            raise ReferenceDataError(
                f"{workbook}, sheet '{table.sheet}', row {row.number}, column '{header}': {exc}"
            ) from None
    return values


def _build(
    model: type[BaseModel],
    values: dict[str, Any],
    table: _Table,
    row: _Row,
    workbook: str,
) -> Any:
    try:
        return model(**values)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            name = str(err["loc"][0]) if err["loc"] else ""
            label = table.headers.get(name, name) or "<row>"
            problems.append(f"column '{label}': {err['msg']}")
        raise ReferenceDataError(
            f"{workbook}, sheet '{table.sheet}', row {row.number}: " + "; ".join(problems)
        ) from None


def _no_not_applicable(
    values: dict[str, Any], table: _Table, row: _Row, workbook: str
) -> dict[str, Any]:
    """Outside the vendor COI column, a not-applicable marker in a date column is an error."""
    for name, value in values.items():
        if isinstance(value, _NotApplicable):
            raise ReferenceDataError(
                f"{workbook}, sheet '{table.sheet}', row {row.number}, "
                f"column '{table.headers[name]}': '{value.text}' is not allowed here"
            )
    return values


def _keyed(records: Iterable[Any], id_attr: str, table: _Table, workbook: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for record, row in zip(records, table.rows, strict=True):
        key = getattr(record, id_attr)
        if key in out:
            raise ReferenceDataError(
                f"{workbook}, sheet '{table.sheet}', row {row.number}: "
                f"duplicate {table.headers[id_attr]} '{key}'"
            )
        out[key] = record
    return out


# ---------------------------------------------------------------------------
# Master data workbook
# ---------------------------------------------------------------------------

# Field kinds per sheet. Fields not listed here are text.
_KINDS: dict[str, dict[str, Kind]] = {
    "cost_codes": {"allowed_cost_types": "list"},
    "vendors": {
        "is_1099": "flag",
        "w9_on_file": "flag",
        "lien_waiver_required": "flag",
        "coi_expiration": "date",
    },
    "allocation": {"fraction": "fraction"},
    "periods": {"label": "raw"},  # text "October 2026" or a date Excel made of it
    "bill_history": {
        "bill_date": "date",
        "entered_on": "date",
        "gross_amount": "money",
        "retainage": "money",
        "bill_total": "money",
    },
}


def _kinds(sheet_key: str, table: _Table) -> dict[str, Kind]:
    special = _KINDS.get(sheet_key, {})
    return {name: special.get(name, "text") for name in table.headers}


def _open_workbook(path: Path) -> Workbook:
    if not path.is_file():
        raise ReferenceDataError(f"workbook not found: {path}")
    try:
        return load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several types for unreadable files
        raise ReferenceDataError(f"{path.name}: cannot open workbook: {exc}") from exc


@dataclass
class _MasterTables:
    data: ReferenceData
    reports: list[SheetReport]
    allocation_total: Decimal | None


def _load_master_tables(
    wb: Workbook, workbook: str, layout: MasterDataWorkbook, conv: _Converter, columns_key: str
) -> _MasterTables:
    sheets = layout.sheets
    cols = layout.columns
    reports: list[SheetReport] = []

    def read(
        sheet_key: str, total_label: str | None = None
    ) -> tuple[_Table, list[dict[str, Any]]]:
        table = _read_table(
            wb,
            workbook,
            getattr(sheets, sheet_key),
            getattr(cols, sheet_key),
            f"{columns_key}.{sheet_key}",
            total_label,
        )
        rows = [_convert_row(conv, table, r, _kinds(sheet_key, table), workbook) for r in table.rows]
        reports.append(table.report())
        return table, rows

    def simple(sheet_key: str, model: type[BaseModel], id_attr: str) -> dict[str, Any]:
        table, rows = read(sheet_key)
        records = [
            _build(model, _no_not_applicable(v, table, r, workbook), table, r, workbook)
            for v, r in zip(rows, table.rows, strict=True)
        ]
        return _keyed(records, id_attr, table, workbook)

    entities = simple("entities", Entity, "entity_id")
    projects = simple("projects", Project, "project_id")
    departments = simple("departments", Department, "department_id")
    gl_intacct = simple("gl_intacct", IntacctGLAccount, "acct_no")
    gl_entrata = simple("gl_entrata", EntrataGLAccount, "gl_account")
    cost_codes = simple("cost_codes", CostCode, "cost_code")
    cost_types = simple("cost_types", CostType, "cost_type_id")

    vendors = _load_vendors(wb, workbook, layout, conv, columns_key, reports)

    # Allocation: the Total row is not a share.
    table, rows = read("allocation", total_label=conv.fmt.allocation_total_label)
    allocation = [
        _build(AllocationShare, v, table, r, workbook) for v, r in zip(rows, table.rows, strict=True)
    ]
    _keyed(allocation, "entity_id", table, workbook)  # duplicate check
    allocation_total = None
    if table.totals:
        total_row = table.totals[0]
        try:
            allocation_total = conv.fraction(total_row.cells["fraction"])
        except _CellError as exc:
            conv.warnings.append(
                LoadWarning(
                    kind="allocation_total",
                    sheet=table.sheet,
                    row=total_row.number,
                    message=f"Total row value cannot be read: {exc}",
                )
            )

    # Periods: "October 2026" -> start and end dates.
    table, rows = read("periods")
    periods = []
    for values, row in zip(rows, table.rows, strict=True):
        start = _period_start(row.cells["label"], conv.fmt, workbook, table, row)
        raw_label = row.cells["label"].value
        label = (
            start.strftime(conv.fmt.period_label_format)
            if isinstance(raw_label, (datetime, date))
            else str(raw_label).strip()
        )
        end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        values = {**values, "label": label, "start_date": start, "end_date": end}
        periods.append(_build(Period, values, table, row, workbook))
    _check_periods_distinct(periods, workbook, table.sheet)

    data = ReferenceData(
        entities=entities,
        projects=projects,
        departments=departments,
        gl_intacct=gl_intacct,
        gl_entrata=gl_entrata,
        cost_codes=cost_codes,
        cost_types=cost_types,
        vendors=vendors,
        allocation=allocation,
        periods=sorted(periods, key=lambda p: p.start_date),
        history=[],
    )
    return _MasterTables(data=data, reports=reports, allocation_total=allocation_total)


def _vendor_problem(
    conv: _Converter, table: _Table, row: _Row, vendor_id: Any, name: str, reason: str
) -> None:
    conv.warnings.append(
        LoadWarning(
            kind="vendor_data_unreadable",
            sheet=table.sheet,
            key=str(vendor_id) if vendor_id else None,
            field=name,
            row=row.number,
            message=f"vendor {vendor_id}, column '{table.headers[name]}': {reason}; "
            f"left unknown",
        )
    )


def _load_vendors(
    wb: Workbook,
    workbook: str,
    layout: MasterDataWorkbook,
    conv: _Converter,
    columns_key: str,
    reports: list[SheetReport],
) -> dict[str, Vendor]:
    """Vendors tab. A problem in one vendor's optional cell does not stop the load.

    The field is left unknown (None) and a vendor_data_unreadable warning names the vendor,
    so later rules hold only that vendor's documents. An unreadable COI keeps its text in
    coi_note, so coi_status() says "unreadable" (not "not applicable", not "missing").
    A not-applicable COI ("N/A") is kept as coi_note too. Required fields (ID, name,
    status) and duplicate IDs still stop the load.
    """
    table = _read_table(
        wb,
        workbook,
        layout.sheets.vendors,
        layout.columns.vendors,
        f"{columns_key}.vendors",
    )
    lenient = frozenset(
        n for n, f in Vendor.model_fields.items() if not f.is_required() and n in table.headers
    )
    records = []
    for row in table.rows:
        values = _convert_row(conv, table, row, _kinds("vendors", table), workbook, lenient)
        vendor_id = values.get("vendor_id")
        coi = values.get("coi_expiration")
        if isinstance(coi, _NotApplicable):
            values["coi_expiration"], values["coi_note"] = None, coi.text
        elif isinstance(coi, _Unreadable):
            values["coi_expiration"], values["coi_note"] = None, coi.text
            _vendor_problem(conv, table, row, vendor_id, "coi_expiration", coi.reason)
        for name, value in list(values.items()):
            if isinstance(value, (_Unreadable, _NotApplicable)):
                reason = value.reason if isinstance(value, _Unreadable) else "not a value here"
                values[name] = None
                _vendor_problem(conv, table, row, vendor_id, name, f"{value.text!r}: {reason}")
        try:
            record = Vendor(**values)
        except ValidationError as exc:
            # Model checks (e.g. bank last 4 must be 4 digits) on optional fields: same rule.
            bad = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
            if not bad or not bad <= lenient:
                record = _build(Vendor, values, table, row, workbook)  # raises with details
            else:
                for e in exc.errors():
                    name = str(e["loc"][0])
                    _vendor_problem(
                        conv, table, row, vendor_id, name, f"{values[name]!r}: {e['msg']}"
                    )
                    values[name] = None
                record = _build(Vendor, values, table, row, workbook)
        records.append(record)
    reports.append(table.report())
    return _keyed(records, "vendor_id", table, workbook)


def _period_start(cell: _Cell, fmt: WorkbookFormat, workbook: str, table: _Table, row: _Row) -> date:
    value = cell.value
    if isinstance(value, (datetime, date)):  # Excel may turn "October 2026" into a date
        d = value.date() if isinstance(value, datetime) else value
        return d.replace(day=1)
    if isinstance(value, str):
        try:
            return datetime.strptime(value.strip(), fmt.period_label_format).date()
        except ValueError:
            pass
    raise ReferenceDataError(
        f"{workbook}, sheet '{table.sheet}', row {row.number}, column '{table.headers['label']}': "
        f"{value!r} is not a period in the format '{fmt.period_label_format}'"
    )


def _check_periods_distinct(periods: list[Period], workbook: str, sheet: str) -> None:
    seen: dict[date, str] = {}
    for p in periods:
        if p.start_date in seen:
            raise ReferenceDataError(
                f"{workbook}, sheet '{sheet}': '{p.label}' and '{seen[p.start_date]}' are the "
                f"same period"
            )
        seen[p.start_date] = p.label


# ---------------------------------------------------------------------------
# Master data validation
# ---------------------------------------------------------------------------


def _validate_master(
    ref: ReferenceData,
    rules: Rules,
    layout: MasterDataWorkbook,
    workbook: str,
    allocation_total: Decimal | None,
) -> list[LoadWarning]:
    """Cross-check the master data and rules.yaml. Raise on conflicts; return warnings.

    Stops the load: GL_Intacct account that is neither a number nor a range; forbidden GLs in
    rules.yaml that differ from the accounts the usage notes mark (ASSUMPTIONS #4); a project
    entity not on Entities; a cost type COGS account not on GL_Intacct; allocation shares not
    summing to 1, or naming an unknown entity, or no share for the rounding entity; a
    rules.yaml entity, department or GL that is not in the master data.

    Warns: Projects AP System disagrees with the status category (ASSUMPTIONS #5); inactive
    vendor; unknown cost type on a cost code; unknown vendor default GL / owner dept;
    Allocation Total row disagrees with the shares; not exactly one open period.
    """
    sheets: MasterDataSheets = layout.sheets
    project_cols = layout.columns.projects
    errors: list[str] = []
    warnings: list[LoadWarning] = []

    # GL_Intacct: every account is a number or a range; forbidden accounts agree with notes.
    for acct in ref.gl_intacct:
        if gl_bounds(acct) is None:
            errors.append(f"sheet '{sheets.gl_intacct}': account '{acct}' is not a number or a range")
    marked = {
        gl_bounds(a.acct_no): a.acct_no
        for a in ref.gl_intacct.values()
        if rules.gl.forbidden_note_marker.casefold() in (a.usage_notes or "").casefold()
    }
    configured = {
        (int(r.from_), int(r.to)): f"{r.from_}-{r.to}" if r.from_ != r.to else r.from_
        for r in rules.gl.forbidden_accounts
    }
    if set(marked) != set(configured):
        errors.append(
            f"rules.yaml gl.forbidden_accounts {sorted(configured.values())} do not agree with "
            f"the sheet '{sheets.gl_intacct}' accounts whose usage notes say "
            f"'{rules.gl.forbidden_note_marker}' {sorted(marked.values())}"
        )

    # Projects: entities exist; AP System agrees with the category of the status.
    for p in ref.projects.values():
        for label, entity_id in (
            (project_cols.owner_entity, p.owner_entity),
            (project_cols.ap_posting_entity, p.ap_posting_entity),
        ):
            if entity_id not in ref.entities:
                errors.append(
                    f"sheet '{sheets.projects}': project {p.project_id} {label} "
                    f"'{entity_id}' is not on sheet '{sheets.entities}'"
                )
        conflict = project_system_conflict(ref, rules.categories, p.project_id)
        if conflict:
            warnings.append(
                LoadWarning(
                    kind="project_system_conflict",
                    sheet=sheets.projects,
                    key=p.project_id,
                    message=conflict,
                )
            )

    # Cost types post to a GL that exists; cost codes allow only known cost types.
    for ct in ref.cost_types.values():
        if gl_account(ref, ct.cogs_account) is None:
            errors.append(
                f"sheet '{sheets.cost_types}': cost type {ct.cost_type_id} COGS account "
                f"'{ct.cogs_account}' is not on sheet '{sheets.gl_intacct}'"
            )
    for cc in ref.cost_codes.values():
        unknown = [t for t in cc.allowed_cost_types if t not in ref.cost_types]
        if unknown:
            warnings.append(
                LoadWarning(
                    kind="unknown_cost_type",
                    sheet=sheets.cost_codes,
                    key=cc.cost_code,
                    message=f"cost code {cc.cost_code} allows {unknown}, not on sheet "
                    f"'{sheets.cost_types}'",
                )
            )

    # Vendors: inactive ones stay loaded but are flagged; defaults must exist.
    for v in ref.vendors.values():
        if not is_active_vendor(v, rules):
            warnings.append(
                LoadWarning(
                    kind="inactive_vendor",
                    sheet=sheets.vendors,
                    key=v.vendor_id,
                    message=f"vendor {v.vendor_id} {v.name} has status '{v.status}'; "
                    f"loaded but must not be used",
                )
            )
        if v.default_gl is not None and gl_account(ref, v.default_gl) is None:
            warnings.append(
                LoadWarning(
                    kind="unknown_vendor_default",
                    sheet=sheets.vendors,
                    key=v.vendor_id,
                    message=f"vendor {v.vendor_id} default GL '{v.default_gl}' is not on "
                    f"sheet '{sheets.gl_intacct}'",
                )
            )
        if v.owner_dept is not None and v.owner_dept not in ref.departments:
            warnings.append(
                LoadWarning(
                    kind="unknown_vendor_default",
                    sheet=sheets.vendors,
                    key=v.vendor_id,
                    message=f"vendor {v.vendor_id} owner dept '{v.owner_dept}' is not on "
                    f"sheet '{sheets.departments}'",
                )
            )

    # Allocation: shares sum to 1, entities exist, the rounding entity has a share.
    total = sum((s.fraction for s in ref.allocation), Decimal(0))
    if ref.allocation and total != 1:
        errors.append(
            f"sheet '{sheets.allocation}': shares sum to {total}, not 1 (Total row excluded)"
        )
    if allocation_total is not None and allocation_total != total:
        warnings.append(
            LoadWarning(
                kind="allocation_total",
                sheet=sheets.allocation,
                message=f"Total row says {allocation_total}, shares sum to {total}",
            )
        )
    for share in ref.allocation:
        if share.entity_id not in ref.entities:
            errors.append(
                f"sheet '{sheets.allocation}': entity '{share.entity_id}' is not on sheet "
                f"'{sheets.entities}'"
            )
    rounding_entity = rules.rounding.allocation_difference_to_entity
    if ref.allocation and rounding_entity not in {s.entity_id for s in ref.allocation}:
        errors.append(
            f"rules.yaml rounding.allocation_difference_to_entity '{rounding_entity}' has no "
            f"share on sheet '{sheets.allocation}'"
        )

    # rules.yaml values that name master data must exist in it.
    for key, rule in (
        ("categories.construction", rules.categories.construction),
        ("categories.stabilized", rules.categories.stabilized),
        ("categories.corporate", rules.categories.corporate),
    ):
        if rule.entity is not None and rule.entity not in ref.entities:
            errors.append(f"rules.yaml {key}.entity '{rule.entity}' is not on sheet '{sheets.entities}'")
        if rule.department is not None and rule.department not in ref.departments:
            errors.append(
                f"rules.yaml {key}.department '{rule.department}' is not on sheet "
                f"'{sheets.departments}'"
            )
    if rules.gl.one_time_services_entity not in ref.entities:
        errors.append(
            f"rules.yaml gl.one_time_services_entity '{rules.gl.one_time_services_entity}' "
            f"is not on sheet '{sheets.entities}'"
        )
    for key, acct in (
        ("gl.retainage_account", rules.gl.retainage_account),
        ("gl.one_time_services_account", rules.gl.one_time_services_account),
    ):
        if gl_account(ref, acct) is None:
            errors.append(f"rules.yaml {key} '{acct}' is not on sheet '{sheets.gl_intacct}'")

    # Periods: the policy expects one current open period.
    opens = [p.label for p in ref.periods if is_open_period(p, rules)]
    if len(opens) != 1:
        warnings.append(
            LoadWarning(
                kind="open_periods",
                sheet=sheets.periods,
                message=f"expected exactly one '{rules.periods.open_status}' period, found {opens}",
            )
        )

    if errors:
        raise ReferenceDataError(f"{workbook}: " + "\n  - ".join(["master data check failed:", *errors]))
    return warnings


# ---------------------------------------------------------------------------
# History workbook
# ---------------------------------------------------------------------------

# History ID columns that must match the master data, and where to look them up.
_HISTORY_IDS: dict[str, Callable[[ReferenceData], Mapping[str, Any]]] = {
    "vendor_id": lambda ref: ref.vendors,
    "project_id": lambda ref: ref.projects,
    "task_id": lambda ref: ref.cost_codes,
    "cost_type_id": lambda ref: ref.cost_types,
}


def _load_history(
    wb: Workbook,
    workbook: str,
    layout: HistoryWorkbook,
    conv: _Converter,
    master: ReferenceData,
    columns_key: str,
) -> tuple[list[HistoryBill], SheetReport, list[LoadWarning]]:
    table = _read_table(
        wb,
        workbook,
        layout.sheets.bill_history,
        layout.columns.bill_history,
        f"{columns_key}.bill_history",
    )
    kinds = _kinds("bill_history", table)
    bills: list[HistoryBill] = []
    for row in table.rows:
        values = _no_not_applicable(_convert_row(conv, table, row, kinds, workbook), table, row, workbook)
        bills.append(_build(HistoryBill, values, table, row, workbook))
    _keyed(bills, "record_id", table, workbook)  # duplicate check
    warnings = _check_history_ids(bills, table, master, workbook)
    return bills, table.report(), warnings


def _check_history_ids(
    bills: list[HistoryBill], table: _Table, master: ReferenceData, workbook: str
) -> list[LoadWarning]:
    """IDs must match the master data. A numeric cell that does not match has probably lost
    its leading zeros: stop. A text ID that does not match is reported, not changed."""
    warnings: list[LoadWarning] = []
    for bill, row in zip(bills, table.rows, strict=True):
        for name, lookup in _HISTORY_IDS.items():
            value = getattr(bill, name)
            if value is None or value in lookup(master):
                continue
            raw = row.cells[name].value
            where = f"{workbook}, sheet '{table.sheet}', row {row.number}, column '{table.headers[name]}'"
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                raise ReferenceDataError(
                    f"{where}: the number {raw!r} was read as '{value}', which is not in the "
                    f"master data; leading zeros were probably lost. Store the cell as text."
                )
            warnings.append(
                LoadWarning(
                    kind="history_unmatched_id",
                    sheet=table.sheet,
                    key=bill.record_id,
                    row=row.number,
                    message=f"{where}: '{value}' is not in the master data",
                )
            )
    return warnings


# ---------------------------------------------------------------------------
# Public loading API
# ---------------------------------------------------------------------------


def _converter(config: Config) -> _Converter:
    return _Converter(
        fmt=config.settings.inputs.workbook_format,
        quantum=config.rules.rounding.quantum,
        rounding_mode=config.rules.rounding.mode,
    )


def _log(
    logger: ExecutionLogger | None,
    result: str,
    workbook: Path,
    report: WorkbookReport | None = None,
    error: str | None = None,
) -> None:
    if logger is None:
        return
    details: dict[str, Any] = {"workbook": workbook.name, "path": str(workbook)}
    if report is not None:
        details["sheets"] = {
            s.sheet: {
                "rows_loaded": s.rows_loaded,
                "rows_skipped": len(s.skipped),
                "skipped": [k.model_dump(mode="json") for k in s.skipped],
            }
            for s in report.sheets
        }
        details["warnings"] = [w.model_dump(mode="json") for w in report.warnings]
    if error is not None:
        details["error"] = error
    logger.log_event(None, LOG_STEP, result, details)


def _result(report: WorkbookReport) -> str:
    return "WARN" if report.warnings else "OK"


def load_master_data(
    config: Config, path: Path | None = None
) -> tuple[ReferenceData, WorkbookReport]:
    """Load and validate the master data workbook (history left empty)."""
    layout = config.settings.inputs.master_data
    path = path or layout.path
    conv = _converter(config)
    wb = _open_workbook(path)
    try:
        tables = _load_master_tables(wb, path.name, layout, conv, "inputs.master_data.columns")
    finally:
        wb.close()
    warnings = _validate_master(
        tables.data, config.rules, layout, path.name, tables.allocation_total
    )
    report = WorkbookReport(
        workbook=path.name, sheets=tables.reports, warnings=[*conv.warnings, *warnings]
    )
    return tables.data, report


def load_history(
    config: Config, master: ReferenceData, path: Path | None = None
) -> tuple[list[HistoryBill], WorkbookReport]:
    """Load the bill history workbook, checking its IDs against the master data."""
    layout = config.settings.inputs.history
    path = path or layout.path
    conv = _converter(config)
    wb = _open_workbook(path)
    try:
        bills, sheet_report, warnings = _load_history(
            wb, path.name, layout, conv, master, "inputs.history.columns"
        )
    finally:
        wb.close()
    report = WorkbookReport(
        workbook=path.name, sheets=[sheet_report], warnings=[*conv.warnings, *warnings]
    )
    return bills, report


def load_reference(
    config: Config,
    logger: ExecutionLogger | None = None,
    master_path: Path | None = None,
    history_path: Path | None = None,
) -> ReferenceLoad:
    """Load both workbooks into ReferenceData. One log event per workbook.

    Paths default to settings.yaml; the overrides exist for tests and one-off runs.
    Raises ReferenceDataError (after logging it) when a workbook cannot be used.
    """
    master_path = master_path or config.settings.inputs.master_data.path
    history_path = history_path or config.settings.inputs.history.path

    try:
        master, master_report = load_master_data(config, master_path)
    except ReferenceDataError as exc:
        _log(logger, "ERROR", master_path, error=str(exc))
        raise
    _log(logger, _result(master_report), master_path, master_report)

    try:
        bills, history_report = load_history(config, master, history_path)
    except ReferenceDataError as exc:
        _log(logger, "ERROR", history_path, error=str(exc))
        raise
    _log(logger, _result(history_report), history_path, history_report)

    data = ReferenceData(**{**dict(master), "history": bills})
    return ReferenceLoad(data=data, reports=[master_report, history_report])


# ---------------------------------------------------------------------------
# Lookup helpers (pure functions over ReferenceData)
# ---------------------------------------------------------------------------


def _same(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and a.strip().casefold() == b.strip().casefold()


# Vendors -------------------------------------------------------------------


def vendor(ref: ReferenceData, vendor_id: str) -> Vendor | None:
    """Any vendor record, active or not (use is_active_vendor before coding to it)."""
    return ref.vendors.get(vendor_id)


def is_active_vendor(v: Vendor, rules: Rules) -> bool:
    return _same(v.status, rules.vendors.active_status)


def active_vendors(ref: ReferenceData, rules: Rules) -> dict[str, Vendor]:
    """Vendors that may be used (Policy §8)."""
    return {k: v for k, v in ref.vendors.items() if is_active_vendor(v, rules)}


def all_vendors(ref: ReferenceData) -> dict[str, Vendor]:
    """Every vendor record including inactive ones, e.g. to explain a merged vendor."""
    return dict(ref.vendors)


def coi_status(v: Vendor, fmt: WorkbookFormat) -> CoiStatus:
    """What the vendor master says about the COI.

    date            coi_expiration is set (compare it with the bill date)
    not_applicable  the cell held a not-applicable marker such as "N/A" (software vendors)
    unreadable      the cell held text that is not a date (e.g. "pending"); hold COI
    missing         the cell was blank
    """
    if v.coi_expiration is not None:
        return "date"
    if v.coi_note is None:
        return "missing"
    markers = {m.casefold() for m in fmt.not_applicable_values}
    return "not_applicable" if v.coi_note.strip().casefold() in markers else "unreadable"


def coi_not_applicable(v: Vendor, fmt: WorkbookFormat) -> bool:
    """True when the COI cell said not applicable (e.g. "N/A"), not blank or unreadable."""
    return coi_status(v, fmt) == "not_applicable"


# Projects, entities, departments ---------------------------------------------


def project(ref: ReferenceData, project_id: str) -> Project | None:
    return ref.projects.get(project_id)


def entity(ref: ReferenceData, entity_id: str) -> Entity | None:
    return ref.entities.get(entity_id)


def department(ref: ReferenceData, department_id: str) -> Department | None:
    return ref.departments.get(department_id)


def category_for_status(categories: Categories, status: str) -> str | None:
    """rules.yaml category key (e.g. "construction") whose project_status is this status."""
    for name in type(categories).model_fields:
        if _same(getattr(categories, name).project_status, status):
            return name
    return None


def project_system_conflict(
    ref: ReferenceData, categories: Categories, project_id: str
) -> str | None:
    """Why the project's AP System column cannot be trusted, or None if it agrees.

    The category (and so the system) comes from the project status (ASSUMPTIONS #5). If the
    Projects tab AP System says something else, or the status maps to no category, matching
    must hold the document rather than pick one.
    """
    p = ref.projects.get(project_id)
    if p is None:
        return None
    name = category_for_status(categories, p.status)
    if name is None:
        return (
            f"project {p.project_id} status '{p.status}' is not a project_status in "
            f"rules.yaml categories"
        )
    expected = getattr(categories, name).system
    if not _same(p.ap_system, expected):
        return (
            f"project {p.project_id} AP System is '{p.ap_system}', but status '{p.status}' "
            f"maps to {name} ({expected})"
        )
    return None


# Cost codes, cost types --------------------------------------------------------


def allowed_cost_types(ref: ReferenceData, cost_code: str) -> list[str] | None:
    """Cost types allowed with a cost code, or None if the cost code is unknown."""
    cc = ref.cost_codes.get(cost_code)
    return None if cc is None else list(cc.allowed_cost_types)


def is_cost_type_allowed(ref: ReferenceData, cost_code: str, cost_type_id: str) -> bool:
    return cost_type_id in (allowed_cost_types(ref, cost_code) or [])


def cogs_account(ref: ReferenceData, cost_type_id: str) -> str | None:
    """COGS GL a cost type posts to (Policy §3), or None if the cost type is unknown."""
    ct = ref.cost_types.get(cost_type_id)
    return None if ct is None else ct.cogs_account


# GL accounts ---------------------------------------------------------------------

_GL_RANGE = re.compile(r"(\d+)\s*[^\d\s]+\s*(\d+)")


def gl_bounds(acct_no: str) -> tuple[int, int] | None:
    """(low, high) for "13005" or a range such as "25000-25120"; None if neither."""
    text = acct_no.strip()
    if text.isdigit():
        return int(text), int(text)
    match = _GL_RANGE.fullmatch(text)
    if match is None or len(match[1]) != len(match[2]):
        return None
    low, high = int(match[1]), int(match[2])
    return (low, high) if low <= high else None


def _in_range(account: str, low_text: str, high_text: str) -> bool:
    return (
        account.isdigit()
        and len(account) == len(low_text)
        and int(low_text) <= int(account) <= int(high_text)
    )


def gl_account(ref: ReferenceData, account: str) -> IntacctGLAccount | None:
    """The GL_Intacct record for an account, including one inside a listed range."""
    account = account.strip()
    if account in ref.gl_intacct:
        return ref.gl_intacct[account]
    for record in ref.gl_intacct.values():
        match = _GL_RANGE.fullmatch(record.acct_no.strip())
        if match and _in_range(account, match[1], match[2]):
            return record
    return None


def is_gl_known(ref: ReferenceData, account: str) -> bool:
    return gl_account(ref, account) is not None


def is_gl_forbidden(rules: Rules, account: str) -> bool:
    """True for accounts a bill line must never use (rules.yaml gl.forbidden_accounts)."""
    account = account.strip()
    return any(_in_range(account, r.from_, r.to) for r in rules.gl.forbidden_accounts)


def is_gl_valid(ref: ReferenceData, rules: Rules, account: str) -> bool:
    """A bill line may use this Intacct account: it is listed and not forbidden."""
    return is_gl_known(ref, account) and not is_gl_forbidden(rules, account)


def is_entrata_gl_valid(ref: ReferenceData, gl: str) -> bool:
    return gl.strip() in ref.gl_entrata


# Periods ---------------------------------------------------------------------------


def period_for(ref: ReferenceData, day: date) -> Period | None:
    for p in ref.periods:
        if p.start_date <= day <= p.end_date:
            return p
    return None


def period_status(ref: ReferenceData, day: date) -> str | None:
    """Status of the period a date falls in, or None if no period covers it."""
    p = period_for(ref, day)
    return None if p is None else p.status


def is_open_period(p: Period, rules: Rules) -> bool:
    return _same(p.status, rules.periods.open_status)


def current_open_period(ref: ReferenceData, rules: Rules) -> Period:
    """The one open period. Raises if there is none or more than one (never guess)."""
    opens = [p for p in ref.periods if is_open_period(p, rules)]
    if len(opens) != 1:
        raise ReferenceDataError(
            f"expected exactly one '{rules.periods.open_status}' period, "
            f"found {[p.label for p in opens]}"
        )
    return opens[0]


def first_day_of_open_period(ref: ReferenceData, rules: Rules) -> date:
    return current_open_period(ref, rules).start_date


# History -----------------------------------------------------------------------------


def history_for_vendor(ref: ReferenceData, vendor_id: str) -> list[HistoryBill]:
    return [b for b in ref.history if b.vendor_id == vendor_id]


def history_for_reference(ref: ReferenceData, reference: str) -> list[HistoryBill]:
    """History bills against a PO / subcontract / agreement number (case and spaces ignored)."""
    return [b for b in ref.history if _same(b.reference, reference)]
