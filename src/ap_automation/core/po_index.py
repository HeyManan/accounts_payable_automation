"""PO index: purchase orders, subcontracts and service agreements as PurchaseDoc records.

    result = sync_po_index(config, reference, logger)   # at the start of every run
    entry = get_purchase_doc(result.index, "SC2410315-06")   # None if never indexed
    if entry is not None and entry.active: doc = usable_purchase_doc(entry)
    # else: hold with entry.inactive_reason; never use an inactive entry's lines or amounts

The documents use Hillpointe's own fixed templates, so they are read with plain PDF text
extraction (pdfplumber), not the LLM. How each template is printed (title, field labels,
table headers, clause numbers, fonts) is in settings.yaml `inputs.contract_layout`.

Reading a document:
- Words keep their positions. Words whose tops are within `line_tolerance` form one line.
- A field is a line that starts with its label in the label font ("PO Number PO2410315-014").
  Value lines below it that start at the value's x position continue the value.
- A table's columns are found from the x position of each header. A word belongs to the
  column whose header starts at or left of the word's centre, so right-aligned amounts
  still land under their header.
- A table row starts with text in the first column (Ln / CO). A line with that column empty
  continues the row above: its text is appended to the same cells (wrapped description,
  pricing or status). A line printed entirely in the note font (italic) is the note of the
  row above ("Submitted 09/28/2026. Under review by PM. Not approved."). Continuation lines
  never create rows; text in a column that cannot wrap (amount, cost code) stops the parse.
- Money is Decimal, dates are date. Nothing is guessed: a required value that is missing or
  unreadable makes the document fail with a message naming it.

Validation against the reference data (validate_purchase_doc) decides whether a parsed
document is active. A document that fails is stored as an inactive entry with the failure
as its reason, so a hold can be explained; one whose number could not even be read gets no
entry. Either way there is a warning, and the other documents still index.

The index (settings: outputs.reference_dir / outputs.po_index_file) keeps one entry per
file. sync_po_index compares SHA-256 digests: new and changed files are parsed, unchanged
files reuse the saved entry (validated again against the current reference data, but not
parsed again), and entries whose file is gone or no longer valid are kept but marked
inactive with an `inactive_reason`, so earlier decisions stay explainable and matching can
hold an invoice with the real reason. The file is written atomically.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, get_args

import pdfplumber
from pydantic import ValidationError

from ap_automation.config import ChangeOrderLogLayout, Config, ContractLayout
from ap_automation.core import reference as refdata
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    ChangeOrder,
    DataModel,
    PurchaseDoc,
    PurchaseDocIndex,
    PurchaseDocIndexEntry,
    PurchaseDocLine,
    PurchaseDocType,
    ReferenceData,
)

LOG_STEP = "po_index_sync"

# Bump when the parsing code changes, so saved entries are parsed again on the next sync.
PARSER_VERSION = "1"


class POIndexError(Exception):
    """The saved PO index cannot be read. Delete the file to rebuild it from the folder."""


class PurchaseDocParseError(ValueError):
    """A purchase document could not be read into a PurchaseDoc.

    `doc_no` and `doc_type` are set when the template and the document number were read
    before the failure, so the index can still record the document as inactive.
    """

    def __init__(
        self, message: str, *, doc_no: str | None = None, doc_type: str | None = None
    ) -> None:
        super().__init__(message)
        self.doc_no = doc_no
        self.doc_type = doc_type


class InactivePurchaseDocError(LookupError):
    """An inactive index entry was asked for its document's lines or amounts."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def doc_no_key(doc_no: str) -> str:
    """Lookup key for a document number: case and surrounding spaces ignored."""
    return doc_no.strip().casefold()


def _norm(text: str) -> str:
    """Case-insensitive comparison key with single spaces."""
    return " ".join(text.split()).casefold()


# ---------------------------------------------------------------------------
# Text extraction with word positions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float
    font: str

    @property
    def center(self) -> float:
        return (self.x0 + self.x1) / 2

    def has_font(self, marker: str) -> bool:
        return marker.casefold() in self.font.casefold()


@dataclass(frozen=True)
class TextLine:
    page: int
    top: float
    words: tuple[Word, ...]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    def all_in_font(self, marker: str) -> bool:
        return all(w.has_font(marker) for w in self.words)


def group_lines(words: Iterable[Word], page: int, tolerance: float) -> list[TextLine]:
    """Group words into lines by their top position, left to right within a line."""
    lines: list[TextLine] = []
    current: list[Word] = []
    current_top = 0.0
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        if current and word.top - current_top > tolerance:
            lines.append(TextLine(page, current_top, tuple(sorted(current, key=lambda w: w.x0))))
            current = []
        if not current:
            current_top = word.top
        current.append(word)
    if current:
        lines.append(TextLine(page, current_top, tuple(sorted(current, key=lambda w: w.x0))))
    return lines


def extract_lines(path: Path, tolerance: float) -> list[TextLine]:
    """All text lines of a PDF, page by page, with word positions and font names."""
    try:
        with pdfplumber.open(path) as pdf:
            lines: list[TextLine] = []
            for page_no, page in enumerate(pdf.pages, start=1):
                words = [
                    Word(
                        text=str(w["text"]),
                        x0=float(w["x0"]),
                        x1=float(w["x1"]),
                        top=float(w["top"]),
                        font=str(w.get("fontname") or ""),
                    )
                    for w in page.extract_words(extra_attrs=["fontname"])
                ]
                lines.extend(group_lines(words, page_no, tolerance))
    except Exception as exc:  # pdfminer raises many types for a damaged or non-PDF file
        raise PurchaseDocParseError(f"cannot read the PDF: {exc}") from exc
    if not lines:
        raise PurchaseDocParseError("the PDF has no text (scanned image?)")
    return lines


# ---------------------------------------------------------------------------
# Value parsing
# ---------------------------------------------------------------------------

_AMOUNT = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_MONEY_RE = re.compile(rf"^(?P<neg>-)?\s*\$?\s*(?P<num>{_AMOUNT})$")
_VENDOR_RE = re.compile(r"^(?P<name>.*?)\s*\((?P<id>[^()]+)\)$")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_COMPONENT_RE = re.compile(rf"\(\s*(\$\s*(?:{_AMOUNT}))\s*\)")
_CLAUSE_NO_RE = re.compile(r"^\d+(?:\.\d+)+$")
_PUNCTUATION = ",;:"
_THOUSANDS = re.compile(r"(?<=\d)[,](?=\d{3})")


def _digits(text: str) -> str:
    """'1,240.00' -> '1240.00' (thousands separators removed)."""
    return _THOUSANDS.sub("", text)


def parse_money(text: str) -> Decimal:
    """'$1,240.00' -> 1240.00. '(...)' or a leading '-' is negative."""
    value = text.strip()
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1].strip()
    match = _MONEY_RE.match(value)
    if match is None:
        raise PurchaseDocParseError(f"not an amount: {text!r}")
    amount = Decimal(_digits(match["num"]))
    return -amount if negative or match["neg"] else amount


def parse_date(text: str, formats: Sequence[str]) -> date:
    for fmt in formats:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise PurchaseDocParseError(f"not a date in a known format: {text!r}")


def parse_unit_rate(
    pricing: str | None, separators: Sequence[str]
) -> tuple[Decimal | None, str | None]:
    """'$38.40 per ton plus tax' -> (38.40, 'ton'). (None, None) without exactly one rate."""
    if not pricing:
        return None, None
    seps = "|".join(
        rf"\s+{re.escape(s)}\s+" if s[:1].isalnum() else rf"\s*{re.escape(s)}\s*"
        for s in separators
    )
    pattern = re.compile(rf"\$\s*(?P<rate>{_AMOUNT})(?:{seps})(?P<unit>[A-Za-z]+)", re.IGNORECASE)
    found = list(pattern.finditer(pricing))
    if len(found) != 1:
        return None, None
    try:
        rate = Decimal(_digits(found[0]["rate"]))
    except InvalidOperation:
        return None, None
    return rate, found[0]["unit"]


def split_vendor(text: str) -> tuple[str, str | None]:
    """'Pinecrest Building Supply Co (V1004)' -> ('Pinecrest Building Supply Co', 'V1004')."""
    match = _VENDOR_RE.match(text.strip())
    if match is None:
        return text.strip(), None
    return match["name"].strip(), match["id"].strip()


def split_project(text: str) -> tuple[str, str | None]:
    """'2410315 Pointe Grand Columbia' -> ('2410315', 'Pointe Grand Columbia')."""
    first, _, rest = text.strip().partition(" ")
    return first, (rest.strip() or None)


def _strip_joiners(text: str, joiners: Sequence[str]) -> str:
    """Remove punctuation and joining words ('and') from both ends of a fee component."""
    words = [_norm(j) for j in joiners]
    tokens = text.split()
    changed = True
    while changed and tokens:
        changed = False
        for end in (0, -1):
            core = tokens[end].strip(_PUNCTUATION)
            if not core or core.casefold() in words:
                tokens.pop(end)
                changed = True
                break
            if core != tokens[end]:
                tokens[end] = core
    return " ".join(tokens)


def parse_fee_components(scope: str | None, joiners: Sequence[str]) -> list[tuple[str, Decimal]]:
    """'Grounds maintenance ($3,150) and monthly pest service ($700)'
    -> [('Grounds maintenance', 3150), ('monthly pest service', 700)]. [] if none listed."""
    if not scope:
        return []
    components: list[tuple[str, Decimal]] = []
    start = 0
    for match in _COMPONENT_RE.finditer(scope):
        description = _strip_joiners(scope[start : match.start()], joiners)
        if not description:
            raise PurchaseDocParseError(
                f"fee component {match[1]!r} in the scope has no description"
            )
        components.append((description, parse_money(match[1])))
        start = match.end()
    return components


def classify_executed(status: str, log: ChangeOrderLogLayout) -> bool | None:
    """True when the status is an executed status, False when it says not executed
    (pending, proposed, ...), None when it is neither (a rule must then hold)."""
    text = _norm(status)
    if any(_norm(m) in text for m in log.not_executed_markers):
        return False
    if any(text == _norm(s) for s in log.executed_statuses):
        return True
    return None


def normalize_name(text: str, equivalents: Mapping[str, str]) -> str:
    """Comparison key for names: case, punctuation and spacing ignored, equivalents applied
    ('Sterling Grounds & Pest, LLC' == 'sterling grounds and pest llc')."""
    value = text.casefold()
    for original, replacement in equivalents.items():
        pattern = re.escape(original.casefold())
        if original[:1].isalnum():
            pattern = rf"\b{pattern}\b"
        value = re.sub(pattern, f" {replacement.casefold()} ", value)
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(value.split())


# ---------------------------------------------------------------------------
# Fields, clauses and tables
# ---------------------------------------------------------------------------


def _starts_with(line: TextLine, words: Sequence[str], font: str | None = None) -> bool:
    if len(line.words) < len(words):
        return False
    return all(
        _norm(w.text) == expected and (font is None or w.has_font(font))
        for w, expected in zip(line.words, words)
    )


def read_field(lines: Sequence[TextLine], label: str, layout: ContractLayout) -> str | None:
    """Value printed after a field label, including value lines wrapped below it."""
    label_words = _norm(label).split()
    hits = [i for i, ln in enumerate(lines) if _starts_with(ln, label_words, layout.label_font_marker)]
    if not hits:
        return None
    if len(hits) > 1:
        raise PurchaseDocParseError(f"field label {label!r} is printed {len(hits)} times")
    line = lines[hits[0]]
    value_words = line.words[len(label_words) :]
    if not value_words:
        return None
    parts = [" ".join(w.text for w in value_words)]
    value_x = value_words[0].x0
    for nxt in lines[hits[0] + 1 :]:
        if (
            nxt.page != line.page
            or nxt.words[0].has_font(layout.label_font_marker)
            or nxt.x0 < value_x - layout.line_tolerance
        ):
            break
        parts.append(nxt.text)
    return " ".join(parts)


def _required(value: str | None, label: str) -> str:
    if value is None:
        raise PurchaseDocParseError(f"field {label!r} is missing")
    return value


def read_clause(lines: Sequence[TextLine], number: str, tolerance: float) -> str | None:
    """Text of a numbered clause ('5.3 Each application must ...'), with its indented
    continuation lines, without the number. None if the clause is not printed."""
    hits = [i for i, ln in enumerate(lines) if ln.words[0].text == number]
    if not hits:
        return None
    if len(hits) > 1:
        raise PurchaseDocParseError(f"clause {number} is printed {len(hits)} times")
    line = lines[hits[0]]
    parts = [" ".join(w.text for w in line.words[1:])]
    for nxt in lines[hits[0] + 1 :]:
        if (
            nxt.page != line.page
            or nxt.x0 <= line.x0 + tolerance
            or _CLAUSE_NO_RE.match(nxt.words[0].text)
        ):
            break
        parts.append(nxt.text)
    return " ".join(p for p in parts if p) or None


@dataclass(frozen=True)
class Column:
    field: str  # model field the column fills
    x0: float  # where its header starts


def _find_sequence(texts: Sequence[str], words: Sequence[str]) -> int | None:
    for i in range(len(texts) - len(words) + 1):
        if list(texts[i : i + len(words)]) == list(words):
            return i
    return None


def match_header(line: TextLine, headers: Mapping[str, str]) -> list[Column] | None:
    """Columns (sorted by x) if the line is exactly the given header row, else None."""
    texts = [_norm(w.text) for w in line.words]
    header_words = {f: _norm(h).split() for f, h in headers.items()}
    if len(texts) != sum(len(w) for w in header_words.values()):
        return None
    columns = []
    for field_name, words in header_words.items():
        pos = _find_sequence(texts, words)
        if pos is None:
            return None
        columns.append(Column(field_name, line.words[pos].x0))
    columns.sort(key=lambda c: c.x0)
    if len({c.x0 for c in columns}) != len(columns):
        return None
    return columns


def find_header(
    lines: Sequence[TextLine], headers: Mapping[str, str], start: int = 0
) -> tuple[int, list[Column]]:
    for i in range(start, len(lines)):
        columns = match_header(lines[i], headers)
        if columns is not None:
            return i, columns
    raise PurchaseDocParseError(f"table header not found: {' | '.join(headers.values())}")


def assign_columns(line: TextLine, columns: Sequence[Column], tolerance: float) -> dict[str, str]:
    """Cell text per column field for one line (fields with no text are left out)."""
    cells: dict[str, list[str]] = {}
    for word in line.words:
        chosen = columns[0]
        for col in columns:
            if col.x0 - tolerance <= word.center:
                chosen = col
        cells.setdefault(chosen.field, []).append(word.text)
    return {f: " ".join(parts) for f, parts in cells.items()}


@dataclass
class TableRow:
    cells: dict[str, list[str]]
    notes: list[str] = field(default_factory=list)

    def get(self, field_name: str) -> str | None:
        parts = self.cells.get(field_name)
        return " ".join(parts) if parts else None


def _label_value(line: TextLine, label: str) -> str | None:
    words = line.words[len(_norm(label).split()) :]
    return " ".join(w.text for w in words) or None


def read_table(
    lines: Sequence[TextLine],
    start: int,
    columns: Sequence[Column],
    end_label: str,
    wrap_fields: set[str],
    layout: ContractLayout,
) -> tuple[list[TableRow], TextLine]:
    """Rows from lines[start] up to the line starting with end_label (returned too)."""
    key_field = columns[0].field
    end_words = _norm(end_label).split()
    headers = {c.field for c in columns}
    rows: list[TableRow] = []
    for line in lines[start:]:
        if _starts_with(line, end_words):
            return rows, line
        if line.all_in_font(layout.note_font_marker):
            if not rows:
                raise PurchaseDocParseError(f"note {line.text!r} comes before the first row")
            rows[-1].notes.append(line.text)
            continue
        cells = assign_columns(line, columns, layout.line_tolerance)
        if key_field in cells:
            rows.append(TableRow({f: [cells[f]] for f in headers if f in cells}))
            continue
        if not rows:
            raise PurchaseDocParseError(f"line {line.text!r} comes before the first row")
        unexpected = sorted(set(cells) - wrap_fields)
        if unexpected:
            raise PurchaseDocParseError(
                f"line {line.text!r} has no {key_field} but has text in {', '.join(unexpected)}"
            )
        for f, text in cells.items():
            rows[-1].cells.setdefault(f, []).append(text)
    raise PurchaseDocParseError(f"end of table {end_label!r} not found")


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


def _template_title(layout: ContractLayout, doc_type: str) -> str:
    return getattr(layout, doc_type).title


def detect_template(lines: Sequence[TextLine], layout: ContractLayout) -> PurchaseDocType:
    texts = {_norm(ln.text) for ln in lines}
    found = [t for t in get_args(PurchaseDocType) if _norm(_template_title(layout, t)) in texts]
    if len(found) != 1:
        titles = [_template_title(layout, t) for t in get_args(PurchaseDocType)]
        raise PurchaseDocParseError(
            f"expected exactly one template title of {titles}, found {len(found)}"
        )
    return found[0]


def _issuer(lines: Sequence[TextLine], title: str) -> str | None:
    """First line of the page that is not the template title (the issuing entity)."""
    for line in lines:
        if _norm(line.text) != _norm(title):
            return line.text
    return None


def _date_or_none(text: str | None, layout: ContractLayout) -> date | None:
    return None if text is None else parse_date(text, layout.date_formats)


def _header_parts(
    lines: Sequence[TextLine], layout: ContractLayout, labels: Any
) -> dict[str, Any]:
    """Fields every template has: number, vendor, project, description."""
    vendor_text = _required(read_field(lines, labels.vendor, layout), labels.vendor)
    vendor_name, vendor_id = split_vendor(vendor_text)
    project_text = _required(read_field(lines, labels.project, layout), labels.project)
    project_id, project_name = split_project(project_text)
    return {
        "doc_no": _required(read_field(lines, labels.doc_no, layout), labels.doc_no),
        "vendor_name": vendor_name,
        "vendor_id": vendor_id,
        "project_id": project_id,
        "project_name": project_name,
        "description": read_field(lines, labels.description, layout),
    }


def _parse_purchase_order(lines: Sequence[TextLine], layout: ContractLayout) -> dict[str, Any]:
    po = layout.purchase_order
    labels = po.fields
    values = _header_parts(lines, layout, labels)
    values["doc_date"] = parse_date(
        _required(read_field(lines, labels.doc_date, layout), labels.doc_date), layout.date_formats
    )
    values["status"] = read_field(lines, labels.status, layout)

    start, columns = find_header(lines, po.lines.columns.model_dump())
    rows, end = read_table(
        lines, start + 1, columns, po.lines.total_label, {"description", "pricing"}, layout
    )
    if not rows:
        raise PurchaseDocParseError("the PO has no lines")
    doc_lines = []
    for row in rows:
        line_no = row.get("line_no") or ""
        if not line_no.isdigit():
            raise PurchaseDocParseError(f"line number {line_no!r} is not a number")
        amount = row.get("amount")
        if amount is None:
            raise PurchaseDocParseError(f"PO line {line_no} has no amount")
        if row.notes:
            raise PurchaseDocParseError(f"PO line {line_no} has an unexpected note: {row.notes}")
        pricing = row.get("pricing")
        rate, unit = parse_unit_rate(pricing, layout.unit_rate_separators)
        doc_lines.append(
            PurchaseDocLine(
                line_no=int(line_no),
                description=row.get("description"),
                cost_code=row.get("cost_code"),
                cost_type=row.get("cost_type"),
                pricing=pricing,
                unit_rate=rate,
                unit=unit,
                amount=parse_money(amount),
            )
        )
    total = _label_value(end, po.lines.total_label)
    values["total"] = parse_money(_required(total, po.lines.total_label))
    values["lines"] = doc_lines
    return values


def _parse_change_orders(
    lines: Sequence[TextLine], layout: ContractLayout
) -> tuple[list[ChangeOrder], TextLine]:
    log = layout.subcontract.change_orders
    start, columns = find_header(lines, log.columns.model_dump())
    first = start + 1
    if first < len(lines) and _norm(lines[first].text) == _norm(log.empty_text):
        rows, end = read_table(lines, first + 1, columns, log.revised_label, set(), layout)
        if rows:
            raise PurchaseDocParseError(
                f"change order rows follow {log.empty_text!r}: {[r.get('co_id') for r in rows]}"
            )
        return [], end
    rows, end = read_table(
        lines, first, columns, log.revised_label, {"description", "status"}, layout
    )
    if not rows:
        raise PurchaseDocParseError(
            f"change order log is empty but does not say {log.empty_text!r}"
        )
    orders = []
    for row in rows:
        co_id = row.get("co_id")
        status = row.get("status")
        amount = row.get("amount")
        if status is None:
            raise PurchaseDocParseError(f"change order {co_id} has no status")
        if amount is None:
            raise PurchaseDocParseError(f"change order {co_id} has no amount")
        orders.append(
            ChangeOrder(
                co_id=co_id,
                description=row.get("description"),
                status=status,
                executed=classify_executed(status, log),
                co_date=_date_or_none(row.get("co_date"), layout),
                amount=parse_money(amount),
                note=" ".join(row.notes) or None,
            )
        )
    return orders, end


def _retainage_pct(lines: Sequence[TextLine], layout: ContractLayout) -> Decimal | None:
    sc = layout.subcontract
    clause = read_clause(lines, sc.retainage_clause, layout.line_tolerance)
    if clause is None or _norm(sc.retainage_keyword) not in _norm(clause):
        return None
    found = {Decimal(p) for p in _PERCENT_RE.findall(clause)}
    return found.pop() if len(found) == 1 else None


def _parse_subcontract(lines: Sequence[TextLine], layout: ContractLayout) -> dict[str, Any]:
    sc = layout.subcontract
    labels = sc.fields
    values = _header_parts(lines, layout, labels)
    values["doc_date"] = parse_date(
        _required(read_field(lines, labels.doc_date, layout), labels.doc_date), layout.date_formats
    )
    code_type = _required(read_field(lines, labels.cost_code_type, layout), labels.cost_code_type)
    parts = [p.strip() for p in code_type.split(sc.cost_code_type_separator)]
    if len(parts) != 2 or not all(parts):
        raise PurchaseDocParseError(f"{labels.cost_code_type!r} is not 'code / type': {code_type!r}")
    original = _required(read_field(lines, labels.original_contract, layout), labels.original_contract)
    values["original_contract"] = parse_money(original)

    orders, end = _parse_change_orders(lines, layout)
    revised = _required(_label_value(end, sc.change_orders.revised_label), sc.change_orders.revised_label)
    values["revised_contract"] = parse_money(revised)
    values["change_orders"] = orders
    # The subcontract is coded to one cost code / type: one line for the whole contract.
    values["lines"] = [
        PurchaseDocLine(
            line_no=1,
            description=values["description"],
            cost_code=parts[0],
            cost_type=parts[1],
            amount=values["revised_contract"],
        )
    ]
    values["retainage_pct"] = _retainage_pct(lines, layout)
    waiver = read_clause(lines, sc.lien_waiver_clause, layout.line_tolerance)
    if waiver is not None and _norm(sc.lien_waiver_keyword) in _norm(waiver):
        values["lien_waiver_required"] = True
        values["lien_waiver_clause"] = waiver
    return values


def _parse_service_agreement(lines: Sequence[TextLine], layout: ContractLayout) -> dict[str, Any]:
    sa = layout.service_agreement
    labels = sa.fields
    values = _header_parts(lines, layout, labels)
    values["owner_name"] = read_field(lines, labels.owner, layout)
    term = _required(read_field(lines, labels.term, layout), labels.term)
    ends = re.split(rf"\s+{re.escape(sa.term_separator)}\s+", term, flags=re.IGNORECASE)
    if len(ends) != 2:
        raise PurchaseDocParseError(f"{labels.term!r} is not 'start {sa.term_separator} end': {term!r}")
    values["term_start"] = parse_date(ends[0], layout.date_formats)
    values["term_end"] = parse_date(ends[1], layout.date_formats)
    fee = _required(read_field(lines, labels.monthly_fee, layout), labels.monthly_fee)
    values["monthly_fee"] = parse_money(fee)
    values["lines"] = [
        PurchaseDocLine(line_no=i, description=text, amount=amount)
        for i, (text, amount) in enumerate(
            parse_fee_components(values["description"], sa.component_joiners), start=1
        )
    ]
    return values


_PARSERS: dict[str, Callable[[Sequence[TextLine], ContractLayout], dict[str, Any]]] = {
    "purchase_order": _parse_purchase_order,
    "subcontract": _parse_subcontract,
    "service_agreement": _parse_service_agreement,
}


def parse_lines(
    lines: Sequence[TextLine], layout: ContractLayout, source_file: str, sha256: str
) -> PurchaseDoc:
    """Parse extracted text lines of one document into a PurchaseDoc.

    A failure after the template and document number were read carries both on the error.
    """
    doc_type = detect_template(lines, layout)
    try:
        doc_no = read_field(lines, getattr(layout, doc_type).fields.doc_no, layout)
    except PurchaseDocParseError:
        doc_no = None  # e.g. the label printed twice: the number is not known
    try:
        values = _PARSERS[doc_type](lines, layout)
        return PurchaseDoc(
            doc_type=doc_type,
            issuer_name=_issuer(lines, _template_title(layout, doc_type)),
            source_file=source_file,
            source_sha256=sha256,
            **values,
        )
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise PurchaseDocParseError(problems, doc_no=doc_no, doc_type=doc_type) from exc
    except PurchaseDocParseError as exc:
        raise PurchaseDocParseError(str(exc), doc_no=doc_no, doc_type=doc_type) from exc


def parse_purchase_doc(path: Path, sha256: str, layout: ContractLayout) -> PurchaseDoc:
    """Read one purchase document PDF. Raises PurchaseDocParseError naming the problem."""
    return parse_lines(extract_lines(path, layout.line_tolerance), layout, path.name, sha256)


# ---------------------------------------------------------------------------
# Validation against the reference data
# ---------------------------------------------------------------------------

POIndexWarningKind = Literal[
    "unreadable",  # the file could not be parsed into a PurchaseDoc (not indexed)
    "invalid",  # the document failed validation (not indexed)
    "duplicate_doc_no",  # another file has the same document number (neither indexed)
    "project_in_doc_no",  # project inside the document number disagrees (still indexed)
    "project_name",  # project name differs from the master data (still indexed)
    "retainage_unknown",  # subcontract retainage % not found (still indexed)
    "lien_waiver_unknown",  # subcontract lien waiver clause not found (still indexed)
]


class POIndexWarning(DataModel):
    kind: POIndexWarningKind
    source_file: str  # the first of `files`
    files: list[str]  # every file the warning concerns (two or more for duplicates)
    doc_no: str | None = None
    message: str  # starts with the file names


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)  # any error: the document is not indexed
    warnings: list[tuple[POIndexWarningKind, str]] = field(default_factory=list)


def _money_text(value: Decimal) -> str:
    return f"${value:,.2f}"


def _check_amounts(doc: PurchaseDoc, out: Validation) -> None:
    if doc.doc_type == "purchase_order":
        if doc.total is None:
            out.errors.append("no PO total")
            return
        lines_sum = sum((ln.amount or Decimal(0) for ln in doc.lines), Decimal(0))
        if any(ln.amount is None for ln in doc.lines) or lines_sum != doc.total:
            out.errors.append(
                f"PO lines sum to {_money_text(lines_sum)} but the PO total is "
                f"{_money_text(doc.total)}"
            )
    elif doc.doc_type == "subcontract":
        if doc.original_contract is None or doc.revised_contract is None:
            out.errors.append("original or revised contract amount missing")
            return
        unclear = [co.co_id for co in doc.change_orders if co.executed is None]
        if unclear:
            out.errors.append(
                f"change order status not recognised as executed or not: {', '.join(unclear)}"
            )
            return
        executed = sum(
            (co.amount or Decimal(0) for co in doc.change_orders if co.executed), Decimal(0)
        )
        expected = doc.original_contract + executed
        if expected != doc.revised_contract:
            out.errors.append(
                f"original contract {_money_text(doc.original_contract)} + executed change "
                f"orders {_money_text(executed)} = {_money_text(expected)}, but the revised "
                f"contract is {_money_text(doc.revised_contract)}"
            )
    elif doc.doc_type == "service_agreement":
        if doc.monthly_fee is None:
            out.errors.append("no monthly fee")
            return
        if doc.lines:
            parts = sum((ln.amount or Decimal(0) for ln in doc.lines), Decimal(0))
            if parts != doc.monthly_fee:
                out.errors.append(
                    f"fee components sum to {_money_text(parts)} but the monthly fee is "
                    f"{_money_text(doc.monthly_fee)}"
                )


def _check_vendor(doc: PurchaseDoc, ref: ReferenceData, config: Config, out: Validation) -> None:
    if doc.vendor_id is None:
        out.errors.append(f"no vendor ID printed after the vendor name {doc.vendor_name!r}")
        return
    master = refdata.vendor(ref, doc.vendor_id)
    if master is None:
        out.errors.append(f"vendor {doc.vendor_id} is not in the vendor master")
        return
    if not refdata.is_active_vendor(master, config.rules):
        out.errors.append(f"vendor {doc.vendor_id} is {master.status} in the vendor master")
    equivalents = config.settings.inputs.name_equivalents
    if doc.vendor_name is None or normalize_name(doc.vendor_name, equivalents) != normalize_name(
        master.name, equivalents
    ):
        out.errors.append(
            f"vendor name {doc.vendor_name!r} does not match {master.name!r} ({doc.vendor_id})"
        )


def _check_project(doc: PurchaseDoc, ref: ReferenceData, config: Config, out: Validation) -> None:
    if doc.project_id is None:
        out.errors.append("no project ID")
        return
    project = refdata.project(ref, doc.project_id)
    if project is None:
        sheet = config.settings.inputs.master_data.sheets.projects
        out.errors.append(f"project {doc.project_id} is not on the {sheet} tab")
        return
    if doc.project_name is not None and _norm(doc.project_name) != _norm(project.name):
        out.warnings.append(
            ("project_name",
             f"project name {doc.project_name!r} differs from {project.name!r} ({project.project_id})")
        )
    pattern = getattr(config.settings.inputs.contract_layout, doc.doc_type).project_in_doc_no
    if pattern is not None:
        match = re.search(pattern, doc.doc_no)
        if match is not None and match["project"] != doc.project_id:
            out.warnings.append(
                ("project_in_doc_no",
                 f"document number {doc.doc_no} names project {match['project']} but the "
                 f"project field is {doc.project_id}")
            )


def _check_cost_codes(
    doc: PurchaseDoc, ref: ReferenceData, config: Config, out: Validation
) -> None:
    sheet = config.settings.inputs.master_data.sheets.cost_codes
    if doc.doc_type == "service_agreement":
        return  # fee components carry no cost codes
    for ln in doc.lines:
        if ln.cost_code is None or ln.cost_type is None:
            out.errors.append(f"line {ln.line_no} has no cost code or cost type")
            continue
        allowed = refdata.allowed_cost_types(ref, ln.cost_code)
        if allowed is None:
            out.errors.append(f"line {ln.line_no}: cost code {ln.cost_code} is not on {sheet}")
        elif ln.cost_type not in allowed:
            out.errors.append(
                f"line {ln.line_no}: cost type {ln.cost_type} is not allowed for cost code "
                f"{ln.cost_code} (allowed: {', '.join(allowed)})"
            )


def validate_purchase_doc(doc: PurchaseDoc, ref: ReferenceData, config: Config) -> Validation:
    """Check one parsed document. Errors keep it out of the index; warnings do not."""
    out = Validation()
    _check_amounts(doc, out)
    _check_vendor(doc, ref, config, out)
    _check_project(doc, ref, config, out)
    _check_cost_codes(doc, ref, config, out)
    if doc.doc_type == "subcontract":
        sc = config.settings.inputs.contract_layout.subcontract
        if doc.retainage_pct is None:
            out.warnings.append(
                ("retainage_unknown",
                 f"no retainage % found in clause {sc.retainage_clause}")
            )
        if doc.lien_waiver_required is None:
            out.warnings.append(
                ("lien_waiver_unknown",
                 f"lien waiver clause {sc.lien_waiver_clause} not found")
            )
    return out


# ---------------------------------------------------------------------------
# Index file
# ---------------------------------------------------------------------------


def parser_fingerprint(layout: ContractLayout) -> str:
    """Identifies the parser version and template layout that produced saved entries."""
    payload = json.dumps(
        {"parser_version": PARSER_VERSION, "layout": layout.model_dump(mode="json")},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_po_index(path: Path) -> PurchaseDocIndex | None:
    """The saved index, or None if there is none yet. Raises POIndexError if unreadable."""
    if not path.exists():
        return None
    try:
        return PurchaseDocIndex.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValidationError is a ValueError
        raise POIndexError(
            f"cannot read the PO index {path}: {exc}. Delete it to rebuild it from the folder."
        ) from exc


def _file_mode() -> int:
    """Permissions a newly created file would get under the current umask."""
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


def save_po_index(index: PurchaseDocIndex, path: Path) -> None:
    """Write the index atomically: a temp file in the same folder, then rename over."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(index.model_dump_json(indent=2))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, _file_mode())  # mkstemp creates 0600; use the usual mode
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def contract_files(
    folder: Path, glob: str, ignore_prefixes: Sequence[str]
) -> tuple[list[Path], list[str]]:
    """(documents to index, names of other files in the folder that were skipped)."""
    matched = {p for p in folder.glob(glob) if p.is_file()}
    docs = sorted(p for p in matched if not p.name.startswith(tuple(ignore_prefixes)))
    skipped = sorted(p.name for p in folder.iterdir() if p.is_file() and p not in docs)
    return docs, skipped


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


class POIndexSync(DataModel):
    """Result of one sync: the index as saved, which files went where, and warnings."""

    index: PurchaseDocIndex
    index_path: Path
    added: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    deactivated: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []  # files in the folder that are not documents (lock files, non-PDFs)
    warnings: list[POIndexWarning] = []

    @property
    def counts(self) -> dict[str, int]:
        return {
            "added": len(self.added),
            "updated": len(self.updated),
            "unchanged": len(self.unchanged),
            "deactivated": len(self.deactivated),
            "failed": len(self.failed),
        }


_REMOVED = "file removed from the contracts folder"


@dataclass
class _Outcome:
    """What this sync found for one file in the folder."""

    doc: PurchaseDoc | None  # None: nothing to store (number unknown, or duplicate number)
    active: bool
    reason: str | None = None  # why it is not active
    parse_error: str | None = None


def _warning(
    kind: POIndexWarningKind, names: Sequence[str], doc_no: str | None, text: str
) -> POIndexWarning:
    return POIndexWarning(
        kind=kind, source_file=names[0], files=list(names), doc_no=doc_no,
        message=f"{', '.join(names)}: {text}",
    )


def _action(prev: PurchaseDocIndexEntry | None, stored: bool) -> str:
    """How a failure lands in the index, for the warning text."""
    if prev is not None and prev.active:
        return "made inactive"
    return "indexed as inactive" if stored else "not indexed"


def _read_or_reuse(
    path: Path,
    sha: str,
    prev: PurchaseDocIndexEntry | None,
    reuse: bool,
    layout: ContractLayout,
) -> PurchaseDoc:
    """The saved document when the file is unchanged and was fully parsed, else a new parse."""
    if reuse and prev is not None and prev.source_sha256 == sha and prev.parse_error is None:
        return prev.doc
    return parse_purchase_doc(path, sha, layout)


def _deactivate(prev: PurchaseDocIndexEntry, reason: str, now: datetime) -> PurchaseDocIndexEntry:
    """prev made (or kept) inactive with this reason; an earlier deactivated_at is kept."""
    if prev.active:
        return prev.model_copy(
            update={"active": False, "deactivated_at": now, "inactive_reason": reason}
        )
    if prev.inactive_reason != reason:
        return prev.model_copy(update={"inactive_reason": reason})
    return prev


def _inactive_entry(
    prev: PurchaseDocIndexEntry | None,
    doc: PurchaseDoc,
    reason: str,
    parse_error: str | None,
    now: datetime,
) -> PurchaseDocIndexEntry:
    """Inactive entry for a document read in this sync that may not be used."""
    if prev is not None and prev.doc == doc and prev.parse_error == parse_error:
        return _deactivate(prev, reason, now)  # same document as saved
    return PurchaseDocIndexEntry(
        source_file=doc.source_file,
        source_sha256=doc.source_sha256,
        indexed_at=now,
        active=False,
        deactivated_at=now,
        inactive_reason=reason,
        parse_error=parse_error,
        doc=doc,
    )


def _read_file(
    file: Path,
    prev: PurchaseDocIndexEntry | None,
    reuse: bool,
    config: Config,
    reference: ReferenceData,
    warnings: list[POIndexWarning],
) -> _Outcome:
    """Parse (or reuse) and validate one file, appending its warnings."""
    name = file.name
    try:
        sha = file_sha256(file)
        doc = _read_or_reuse(file, sha, prev, reuse, config.settings.inputs.contract_layout)
    except OSError as exc:
        reason = f"cannot be read: {exc}"
        warnings.append(_warning("unreadable", [name], None, f"{_action(prev, False)}: {reason}"))
        return _Outcome(None, False, reason)
    except PurchaseDocParseError as exc:
        reason = f"cannot be parsed: {exc}"
        skeleton = None
        if exc.doc_no is not None and exc.doc_type in get_args(PurchaseDocType):
            skeleton = PurchaseDoc(
                doc_no=exc.doc_no, doc_type=exc.doc_type, source_file=name, source_sha256=sha
            )
        text = f"{_action(prev, skeleton is not None)}: {reason}"
        warnings.append(_warning("unreadable", [name], exc.doc_no, text))
        return _Outcome(skeleton, False, reason, parse_error=str(exc))

    check = validate_purchase_doc(doc, reference, config)
    for kind, text in check.warnings:
        warnings.append(_warning(kind, [name], doc.doc_no, text))
    if check.errors:
        reason = "; ".join(check.errors)
        warnings.append(_warning("invalid", [name], doc.doc_no, f"{_action(prev, True)}: {reason}"))
        return _Outcome(doc, False, reason)
    return _Outcome(doc, True)


def _reject_duplicates(
    outcomes: dict[str, _Outcome], warnings: list[POIndexWarning]
) -> None:
    """Documents that would be active under the same number: neither is indexed."""
    groups: dict[str, list[str]] = {}
    for name, out in outcomes.items():
        if out.active and out.doc is not None:
            groups.setdefault(doc_no_key(out.doc.doc_no), []).append(name)
    for names in groups.values():
        if len(names) < 2:
            continue
        doc_no = outcomes[names[0]].doc.doc_no  # type: ignore[union-attr]
        for name in names:
            others = ", ".join(n for n in names if n != name)
            outcomes[name] = _Outcome(None, False, f"document number {doc_no} is also in {others}")
        warnings.append(
            _warning(
                "duplicate_doc_no", names, doc_no,
                f"document number {doc_no} is printed in {len(names)} files; neither is indexed",
            )
        )


def _log_sync(logger: ExecutionLogger | None, result: POIndexSync) -> None:
    if logger is None:
        return
    details = {
        "index_file": str(result.index_path),
        "counts": result.counts,
        "active_documents": sum(1 for e in result.index.entries.values() if e.active),
        "inactive_documents": sum(1 for e in result.index.entries.values() if not e.active),
        "added": result.added,
        "updated": result.updated,
        "deactivated": result.deactivated,
        "failed": result.failed,
        "skipped": result.skipped,
        "warnings": [w.model_dump(mode="json") for w in result.warnings],
    }
    logger.log_event(None, LOG_STEP, "WARN" if result.warnings else "OK", details)


def sync_po_index(
    config: Config,
    reference: ReferenceData,
    logger: ExecutionLogger | None = None,
    *,
    contracts_dir: Path | None = None,
    index_path: Path | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> POIndexSync:
    """Bring the saved PO index in line with the contracts folder. One log event.

    new file -> parse, validate, add; changed file (SHA-256 differs) -> parse, validate,
    replace; unchanged -> reuse the saved entry (validated again, not parsed again);
    file removed -> entry kept, marked inactive.
    Validation failure (new, changed, unchanged or rebuilt) -> the document is stored as an
    inactive entry with the failure as inactive_reason. Parse failure after the document
    number was read -> inactive entry holding only number and type, with parse_error. Parse
    failure before that, or a duplicate number -> no new entry (an earlier entry for that
    file is kept, inactive). Every failure gives a warning. An inactive entry that validates
    again becomes active again. Paths default to settings.yaml; the overrides are for tests.
    """
    inputs = config.settings.inputs
    layout = inputs.contract_layout
    folder = contracts_dir or inputs.contracts_dir
    path = index_path or config.settings.po_index_path
    now = clock()

    try:
        saved = load_po_index(path)
    except POIndexError as exc:
        if logger is not None:
            logger.log_event(None, LOG_STEP, "ERROR", {"index_file": str(path), "error": str(exc)})
        raise
    fingerprint = parser_fingerprint(layout)
    old = saved.entries if saved is not None else {}
    reuse = saved is not None and saved.parser_fingerprint == fingerprint

    files, skipped = contract_files(folder, inputs.contract_glob, inputs.ignore_file_prefixes)
    warnings: list[POIndexWarning] = []
    outcomes = {
        f.name: _read_file(f, old.get(f.name), reuse, config, reference, warnings) for f in files
    }
    _reject_duplicates(outcomes, warnings)

    entries: dict[str, PurchaseDocIndexEntry] = {}
    status: dict[str, list[str]] = {"added": [], "updated": [], "unchanged": []}
    for name, out in outcomes.items():
        prev = old.get(name)
        if out.active and out.doc is not None:
            if prev is None or not prev.active:
                state = "added"
            else:
                state = "unchanged" if prev.doc == out.doc else "updated"
            entries[name] = PurchaseDocIndexEntry(
                source_file=name,
                source_sha256=out.doc.source_sha256,
                indexed_at=prev.indexed_at if state == "unchanged" and prev else now,
                active=True,
                doc=out.doc,
            )
            status[state].append(name)
        elif out.doc is not None:
            assert out.reason is not None
            entries[name] = _inactive_entry(prev, out.doc, out.reason, out.parse_error, now)
        elif prev is not None:
            assert out.reason is not None
            entries[name] = _deactivate(prev, out.reason, now)

    deactivated = []
    for name, prev in old.items():
        if name not in outcomes:  # the file is no longer in the folder
            if prev.active:
                deactivated.append(name)
            entries[name] = _deactivate(prev, _REMOVED, now)

    entries = dict(sorted(entries.items()))
    if saved is not None and saved.entries == entries and saved.parser_fingerprint == fingerprint:
        index = saved
    else:
        index = PurchaseDocIndex(parser_fingerprint=fingerprint, updated_at=now, entries=entries)
        save_po_index(index, path)

    result = POIndexSync(
        index=index,
        index_path=path,
        added=status["added"],
        updated=status["updated"],
        unchanged=status["unchanged"],
        deactivated=sorted(deactivated),
        failed=sorted(n for n, out in outcomes.items() if not out.active),
        skipped=skipped,
        warnings=warnings,
    )
    _log_sync(logger, result)
    return result


# ---------------------------------------------------------------------------
# Lookups (pure functions over the index)
# ---------------------------------------------------------------------------


def get_purchase_doc(index: PurchaseDocIndex, doc_no: str) -> PurchaseDocIndexEntry | None:
    """The index entry with this exact number (case and surrounding spaces ignored).

    Returns the entry, not just the document, so the caller sees whether it may be used:
    - `entry.active` True: the document may be matched (`usable_purchase_doc(entry)`).
    - `entry.active` False: the document is known but must not be billed against;
      `entry.inactive_reason` says why (e.g. "vendor V1002 is Inactive in the vendor
      master", "file removed from the contracts folder"). Matching holds the invoice with
      that reason rather than "PO not found".
    An active entry wins over inactive ones; among inactive entries the most recently
    deactivated is returned. None means the number is not in the index at all.
    """
    key = doc_no_key(doc_no)
    matches = [e for e in index.entries.values() if doc_no_key(e.doc.doc_no) == key]
    for entry in matches:
        if entry.active:
            return entry
    if not matches:
        return None
    return max(matches, key=lambda e: (e.deactivated_at or e.indexed_at, e.indexed_at))


def usable_purchase_doc(entry: PurchaseDocIndexEntry) -> PurchaseDoc:
    """The document of an active entry: the only way to its lines and amounts.

    Inactive entries explain holds only. Their lines and amounts must never feed coding,
    PO balance or over-PO checks, so asking for them raises InactivePurchaseDocError with
    the reason (which the caller can use as the hold reason).
    """
    if not entry.active:
        raise InactivePurchaseDocError(
            f"{entry.doc.doc_no} ({entry.source_file}) is inactive and may not be used for "
            f"coding or PO balance checks: {entry.inactive_reason}"
        )
    return entry.doc


def active_purchase_docs(index: PurchaseDocIndex) -> list[PurchaseDoc]:
    """Every document that may be matched, in file-name order (inactive entries excluded)."""
    return [e.doc for e in index.entries.values() if e.active]
