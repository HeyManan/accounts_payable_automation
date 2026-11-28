"""LLM extraction: one invoice PDF -> a validated ExtractedInvoice. The only module that calls the LLM.

    client = make_client(config)                       # needs the API key
    result = extract_invoice(pdf_path, config, client, logger=logger)
    result.invoice   # ExtractedInvoice, or None if no valid answer was obtained
    result.issues    # anything that means the pipeline must hold the document (OTHER)

What it does, in order:
0. Check the file: a file that is not named like a PDF (settings inputs.invoice_glob, case
   ignored), is empty, does not hold a PDF, is password-protected or damaged gets an
   `unreadable` issue naming the problem, and the model is not asked.
1. Read the PDF's text with pdfplumber, layout kept, every page (lien waiver pages too).
   Characters drawn at an angle (REPRINT / PAST DUE stamps) are taken out of the page body,
   where they would land inside other words, and listed after the page as rotated text.
   A PDF with no text layer (a scan) is sent as the PDF itself (input mode pdf) whatever
   llm.input_mode says, and gets a `scanned` issue: what the model read from the image
   cannot be checked against document text, so a person must compare it with the PDF.
2. Look in the cache (settings outputs.cache_dir), keyed by file SHA-256 + model + prompt
   hash + input mode + schema hash. A hit reuses the saved answer without calling the API.
3. Otherwise ask the model: the prompt file (settings llm.prompt_file) is the system
   prompt; the user turn is the text (llm.input_mode: text) or the PDF as a document block
   (pdf). The answer is constrained to ExtractedInvoice's JSON Schema (structured outputs)
   and validated here with pydantic; source_file and source_sha256 are added in code
   (ASSUMPTIONS #18). An invalid answer is retried llm.schema_retries times with the
   validation errors (llm.retry_prompt_file). API errors are retried by the SDK with
   exponential backoff (llm.api_max_retries).
4. Check the answer against itself and the PDF text: arithmetic, pay application lines,
   lien waiver amount, and grounding (invoice number, references and total must appear in
   the text). Checks produce issues, never decisions. Any issue means the later pipeline
   holds the document; extraction itself never drops one.
5. Write one execution-log event per document.

The model extracts what is printed and decides nothing: no matching, rules or coding.
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import anthropic
import pdfplumber
from pdfminer.pdfdocument import PDFEncryptionError
from pdfplumber.utils.exceptions import PdfminerException
from pydantic import NonNegativeInt, ValidationError

from ap_automation.config import Config, LLMSettings
from ap_automation.core.po_index import contract_files, file_sha256
from ap_automation.log import ExecutionLogger
from ap_automation.models import DataModel, ExtractedInvoice, Sha256

LOG_STEP = "extraction"

# How the text sent to the model marks pages and rotated text. The prompt describes these.
PAGE_HEADER = "=== Page {page} of {pages} ==="
ROTATED_HEADER = "--- Rotated text on page {page} (stamps, watermarks) ---"

# Placeholders in the retry prompt file.
RETRY_PREVIOUS = "{{previous_answer}}"
RETRY_ERRORS = "{{errors}}"

InputMode = Literal["text", "pdf"]

# What kind of problem an issue is. Internal labels, not exception codes: the pipeline maps
# any issue to the configured OTHER exception.
IssueKind = Literal[
    "unreadable",      # not a PDF, empty, password-protected or damaged: nothing could be read
    "scanned",         # no text layer: read from the image, so nothing could be grounded
    "llm_error",       # API error after retries, or the model declined
    "invalid_answer",  # no schema-valid answer after the allowed retries
    "missing",         # a value every bill needs was not found (invoice no, total, lines)
    "arithmetic",      # lines / subtotal / tax / total do not add up
    "pay_app",         # pay application lines do not add up
    "lien_waiver",     # attached waiver amount differs from the payment due
    "grounding",       # an extracted value does not appear in the PDF text
    "offline",         # offline run (Task 11) and no cached result: the model was not asked
    "no_api_key",      # no cached result and no API key (no client): the model was not asked
]

# The issue an offline run gives a document with no cached result (Task 11, ap-run --offline).
OFFLINE_MESSAGE = ("not extracted: offline run, and there is no cached extraction of this "
                   "file for the current model, prompt, input mode and schema")

# The input mode a PDF with no text layer is sent in, whatever llm.input_mode says.
SCANNED_MODE: InputMode = "pdf"
SCANNED_MESSAGE = (
    "scanned PDF with no text layer: the model read it from the page image (sent as a PDF), "
    "so the invoice number, references and total could not be checked against the document "
    "text; AP to compare the extracted values with the PDF before entering it")

PDF_SIGNATURE = b"%PDF-"   # a PDF file starts with this (within its first SIGNATURE_WINDOW bytes)
SIGNATURE_WINDOW = 1024


class ExtractionError(Exception):
    """Raised for a setup problem (prompt files) that stops extraction of every document."""


# ---------------------------------------------------------------------------
# Result models
# ---------------------------------------------------------------------------


class ExtractionIssue(DataModel):
    """One reason the document must be held. `message` is the reason shown to a reviewer."""

    kind: IssueKind
    message: str


class TokenUsage(DataModel):
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    cache_creation_input_tokens: NonNegativeInt = 0
    cache_read_input_tokens: NonNegativeInt = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(**{
            name: getattr(self, name) + getattr(other, name) for name in type(self).model_fields
        })


class ExtractionResult(DataModel):
    """Outcome of extracting one PDF.

    `attempts` and `usage` count the API requests made for this result (0 on a cache hit).
    `model` is the configured model; `served_model` is the one that answered (differs only
    if the refusal fallback ran). `input_mode` is the mode this document was sent in:
    `pdf` for a scan (`scanned`, no text layer) even when settings say text.
    """

    source_file: str
    source_sha256: Sha256
    invoice: ExtractedInvoice | None
    issues: list[ExtractionIssue] = []
    attempts: NonNegativeInt
    usage: TokenUsage = TokenUsage()
    model: str
    served_model: str | None = None
    prompt_hash: Sha256
    input_mode: InputMode
    scanned: bool = False
    cache_hit: bool
    duration_ms: NonNegativeInt

    @property
    def ok(self) -> bool:
        """True when there is an invoice and nothing to hold it for."""
        return self.invoice is not None and not self.issues


# ---------------------------------------------------------------------------
# PDF text
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PageText:
    body: str                   # layout text without rotated characters
    rotated: tuple[str, ...]    # rotated text runs in drawing order (stamps, watermarks)


def _is_rotated(obj: dict[str, Any]) -> bool:
    """A character drawn at an angle: its text matrix has a rotation or shear component."""
    if obj.get("object_type") != "char":
        return False
    matrix = obj.get("matrix")
    return matrix is not None and (matrix[1] != 0 or matrix[2] != 0)


def _clean_layout(text: str) -> str:
    """Strip trailing spaces and collapse blank-line runs; keep indentation and columns."""
    lines: list[str] = []
    for line in text.splitlines():
        line = line.rstrip()
        if line or (lines and lines[-1]):
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _rotated_runs(chars: Iterable[dict[str, Any]]) -> tuple[str, ...]:
    """Group consecutive rotated characters with the same orientation into text runs."""
    runs: list[str] = []
    current: list[str] = []
    orientation: tuple[float, ...] | None = None
    for ch in chars:
        key = tuple(round(v, 3) for v in ch["matrix"][:4])
        if orientation is not None and key != orientation and current:
            runs.append("".join(current))
            current = []
        orientation = key
        current.append(ch["text"])
    if current:
        runs.append("".join(current))
    return tuple(" ".join(run.split()) for run in runs if run.strip())


def read_pdf_text(path: Path) -> list[PageText]:
    """Every page's layout text, with rotated text separated out."""
    pages: list[PageText] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            body = page.filter(lambda obj: not _is_rotated(obj)).extract_text(layout=True) or ""
            rotated = _rotated_runs(ch for ch in page.chars if _is_rotated(ch))
            pages.append(PageText(body=_clean_layout(body), rotated=rotated))
    return pages


def file_problem(path: Path, invoice_glob: str) -> str | None:
    """Why a file cannot be read as a PDF before opening it, or None. Case is ignored in the
    name, so `INVOICE.PDF` is a PDF; the content must start like a PDF."""
    if not fnmatch.fnmatch(path.name.casefold(), invoice_glob.casefold()):
        kind = f"a {path.suffix} file" if path.suffix else "a file with no extension"
        return (f"not a PDF: {path.name!r} is {kind}, and only PDF invoices are read "
                f"(inputs.invoice_glob {invoice_glob!r}); AP to get the document as a PDF")
    with path.open("rb") as fh:
        head = fh.read(SIGNATURE_WINDOW)
    if not head:
        return "empty file (0 bytes): there is nothing to read; AP to ask the sender to resend it"
    if PDF_SIGNATURE not in head:
        return (f"not a PDF: {path.name!r} is named like a PDF but its content is not one "
                f"(damaged, or another kind of file renamed); AP to ask the sender to resend it")
    return None


def unreadable_reason(exc: Exception) -> str:
    """A reviewer's reason for a PDF that pdfplumber could not open or read."""
    inner = exc.args[0] if isinstance(exc, PdfminerException) and exc.args else exc
    if isinstance(inner, PDFEncryptionError):  # includes a wrong or missing password
        return ("the PDF is password-protected (or encrypted in a way that cannot be opened); "
                "AP to ask the vendor for an unprotected copy")
    detail = f"{type(inner).__name__}: {inner}" if str(inner) else type(inner).__name__
    return f"the PDF is damaged and cannot be read ({detail}); AP to ask the sender to resend it"


def has_text_layer(pages: Sequence[PageText]) -> bool:
    """False for a scan: no page has any text in its body."""
    return any(page.body.strip() for page in pages)


def render_text(pages: Sequence[PageText]) -> str:
    """The text the model sees in text mode, and the text grounding checks search."""
    parts: list[str] = []
    for number, page in enumerate(pages, start=1):
        parts.append(PAGE_HEADER.format(page=number, pages=len(pages)))
        parts.append(page.body)
        if page.rotated:
            parts.append(ROTATED_HEADER.format(page=number))
            parts.extend(page.rotated)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Prompt and schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Prompt:
    system: str
    retry_template: str
    sha256: str   # identifies both prompt files; logged and part of the cache key


def load_prompt(llm: LLMSettings) -> Prompt:
    """Read the prompt files named in settings. The hash covers both files."""
    try:
        system = llm.prompt_file.read_text(encoding="utf-8")
        retry = llm.retry_prompt_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ExtractionError(f"cannot read the extraction prompt: {exc}") from exc
    if not system.strip():
        raise ExtractionError(f"extraction prompt is empty: {llm.prompt_file}")
    missing = [p for p in (RETRY_PREVIOUS, RETRY_ERRORS) if p not in retry]
    if missing:
        raise ExtractionError(
            f"retry prompt {llm.retry_prompt_file} lacks placeholder(s) {', '.join(missing)}"
        )
    digest = hashlib.sha256()
    for text in (system, retry):
        digest.update(hashlib.sha256(text.encode("utf-8")).digest())
    return Prompt(system=system, retry_template=retry, sha256=digest.hexdigest())


EMPTY_MEANS_NOT_SHOWN = 'Use "" (empty string) when the document does not show it.'
DATE_NOTE = "Write the date as YYYY-MM-DD."
TRUE_FALSE = ["true", "false", ""]  # a nullable boolean on the wire; "" = not shown


def _is_null(schema: dict[str, Any]) -> bool:
    return schema.get("type") == "null"


def _wire_property(prop: dict[str, Any]) -> dict[str, Any]:
    """Nullable string / date / boolean -> required string where "" means not shown.

    Nullable objects ($ref) keep their null. Everything else is unchanged.
    """
    options = prop.get("anyOf")
    if not options or len(options) != 2 or not any(_is_null(o) for o in options):
        return prop
    value = next(o for o in options if not _is_null(o))
    kind, fmt = value.get("type"), value.get("format")
    if not (kind == "boolean" or (kind == "string" and fmt in (None, "date")
                                  and "enum" not in value)):
        return prop  # objects and anything unexpected keep null
    own = prop.get("description")
    own = own.replace("null", '""') if own else None  # null on the model is "" on the wire
    notes = [own, value.get("description"), DATE_NOTE if fmt == "date" else None,
             EMPTY_MEANS_NOT_SHOWN]
    wire: dict[str, Any] = {"type": "string"}
    if kind == "boolean":
        wire["enum"] = TRUE_FALSE
    wire["description"] = " ".join(n for n in notes if n)
    return wire


def _wire_object(schema: dict[str, Any]) -> dict[str, Any]:
    out = dict(schema)
    if "properties" in schema:
        out["properties"] = {k: _wire_property(v) for k, v in schema["properties"].items()}
    return out


def llm_schema() -> dict[str, Any]:
    """The output schema sent to the API, derived from ExtractedInvoice's JSON Schema.

    Strict structured outputs compile the schema into a grammar, and every nullable
    (union-typed) field multiplies its size: the API rejects ExtractedInvoice's schema,
    where every field is nullable. So nullable text, amount, number and date fields are
    sent as strings where "" means "not shown", and nullable booleans as "true" / "false" /
    "". The models turn blank strings into None (ASSUMPTIONS #19) and parse the rest, so
    the validated ExtractedInvoice is the same. Only the pay application object stays
    nullable. source_file / source_sha256 are not in the schema (ASSUMPTIONS #18).
    """
    schema = _wire_object(ExtractedInvoice.model_json_schema())
    if "$defs" in schema:
        schema["$defs"] = {k: _wire_object(v) for k, v in schema["$defs"].items()}
    return schema


def count_union_params(schema: dict[str, Any]) -> int:
    """Properties typed with anyOf or a type list, across the schema and its $defs."""
    objects = [schema, *schema.get("$defs", {}).values()]
    return sum(
        1 for obj in objects for prop in obj.get("properties", {}).values()
        if "anyOf" in prop or isinstance(prop.get("type"), list)
    )


def schema_hash(schema: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(schema, sort_keys=True).encode("utf-8")).hexdigest()


def render_retry(prompt: Prompt, previous_answer: str, errors: Sequence[str]) -> str:
    return prompt.retry_template.replace(RETRY_PREVIOUS, previous_answer).replace(
        RETRY_ERRORS, "\n".join(f"- {e}" for e in errors)
    )


# ---------------------------------------------------------------------------
# API request and answer
# ---------------------------------------------------------------------------


def document_content(mode: InputMode, text: str, pdf_bytes: bytes) -> list[dict[str, Any]]:
    """The user-turn content that carries the document."""
    if mode == "pdf":
        data = base64.standard_b64encode(pdf_bytes).decode("ascii")
        return [{
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": data},
        }]
    return [{"type": "text", "text": text}]


def build_request(
    llm: LLMSettings,
    prompt: Prompt,
    schema: dict[str, Any],
    content: Sequence[dict[str, Any]],
    retry_note: str | None = None,
) -> dict[str, Any]:
    """Keyword arguments for client.beta.messages.create."""
    user_content = list(content)
    if retry_note is not None:
        user_content.append({"type": "text", "text": retry_note})
    output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
    if llm.effort is not None:
        output_config["effort"] = llm.effort
    request: dict[str, Any] = {
        "model": llm.model,
        "max_tokens": llm.max_tokens,
        "system": prompt.system,
        "messages": [{"role": "user", "content": user_content}],
        "output_config": output_config,
    }
    if llm.temperature is not None:
        request["temperature"] = llm.temperature
    if llm.fallbacks is not None:
        request["betas"] = [llm.fallback_beta]
        request["fallbacks"] = llm.fallbacks
    return request


def make_client(config: Config) -> anthropic.Anthropic:
    """Anthropic client with the timeout and retry limits from settings. Needs the API key."""
    llm = config.settings.llm
    return anthropic.Anthropic(
        api_key=config.require_api_key(),
        timeout=float(llm.timeout_seconds),
        max_retries=llm.api_max_retries,
    )


def _usage_of(response: Any) -> TokenUsage:
    usage = getattr(response, "usage", None)
    if usage is None:
        return TokenUsage()
    return TokenUsage(**{
        name: getattr(usage, name, None) or 0 for name in TokenUsage.model_fields
    })


def answer_text(response: Any) -> tuple[str | None, str | None]:
    """(answer text, problem). A problem means the answer cannot be used as it is."""
    texts = [b.text for b in response.content if getattr(b, "type", None) == "text"]
    text = "".join(texts).strip() or None
    if response.stop_reason == "max_tokens":
        return text, "the answer was cut off at max_tokens"
    if text is None:
        return None, f"the answer has no text (stop reason {response.stop_reason})"
    return text, None


def _format_validation_error(exc: ValidationError) -> list[str]:
    errors = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"]) or "<root>"
        value = repr(err.get("input"))
        if len(value) > 80:
            value = value[:77] + "..."
        errors.append(f"{loc}: {err['msg']} (got {value})")
    return errors


def validate_answer(
    text: str, source_file: str, source_sha256: str
) -> tuple[ExtractedInvoice | None, list[str]]:
    """Parse and validate the model's JSON. Adds source_file and source_sha256 in code."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, [f"the answer is not valid JSON: {exc}"]
    if not isinstance(data, dict):
        return None, ["the answer must be a JSON object"]
    data = {**data, "source_file": source_file, "source_sha256": source_sha256}
    try:
        return ExtractedInvoice.model_validate(data), []
    except ValidationError as exc:
        return None, _format_validation_error(exc)


# ---------------------------------------------------------------------------
# Checks after extraction (issues, not decisions)
# ---------------------------------------------------------------------------


def _issue(kind: IssueKind, message: str) -> ExtractionIssue:
    return ExtractionIssue(kind=kind, message=message)


def check_required(inv: ExtractedInvoice) -> list[ExtractionIssue]:
    """Values every bill needs. A document without them cannot be entered."""
    issues = []
    if inv.invoice_no is None:
        issues.append(_issue("missing", "no invoice number was read from the document"))
    if inv.total is None:
        issues.append(_issue("missing", "no total was read from the document"))
    if inv.doc_type in ("invoice", "credit_memo"):
        if not inv.lines:
            issues.append(_issue("missing", "no line items were read from the document"))
        for n, line in enumerate(inv.lines, start=1):
            if line.amount is None:
                issues.append(_issue("missing", f"line {n} has no amount"))
    return issues


def check_arithmetic(inv: ExtractedInvoice) -> list[ExtractionIssue]:
    """Line amounts sum to the subtotal; subtotal (or line sum) + tax = total."""
    if inv.doc_type == "pay_application":
        return []  # pay applications have their own form (check_pay_app)
    issues = []
    amounts = [line.amount for line in inv.lines]
    line_sum = sum(amounts, Decimal(0)) if amounts and None not in amounts else None
    if line_sum is not None and inv.subtotal is not None and line_sum != inv.subtotal:
        issues.append(_issue(
            "arithmetic", f"line amounts sum to {line_sum} but the subtotal is {inv.subtotal}"
        ))
    base = inv.subtotal if inv.subtotal is not None else line_sum
    if base is not None and inv.total is not None:
        tax = inv.tax_amount or Decimal(0)
        if base + tax != inv.total:
            label = "subtotal" if inv.subtotal is not None else "line total"
            issues.append(_issue(
                "arithmetic",
                f"{label} {base} + tax {tax} = {base + tax}, but the total is {inv.total}",
            ))
    return issues


def _formula(
    name: str,
    expected: Decimal | None,
    actual: Decimal | None,
    operands: dict[str, Decimal | None],
    expression: str,
) -> ExtractionIssue | None:
    missing = [k for k, v in operands.items() if v is None]
    if actual is None:
        missing.append(name)
    if missing:
        return _issue("pay_app", f"cannot check {name}: {', '.join(missing)} not read")
    if expected != actual:
        return _issue("pay_app", f"{expression} = {expected}, but {name} is {actual}")
    return None


def check_pay_app(inv: ExtractedInvoice) -> list[ExtractionIssue]:
    """The application-for-payment form adds up, and the bill total is the payment due."""
    if inv.doc_type != "pay_application":
        return []
    pa = inv.pay_app
    if pa is None:
        return [_issue("pay_app", "pay application details were not read")]

    def sub(a: Decimal | None, b: Decimal | None) -> Decimal | None:
        return None if a is None or b is None else a - b

    def add(a: Decimal | None, b: Decimal | None) -> Decimal | None:
        return None if a is None or b is None else a + b

    results = [
        _formula(
            "contract sum to date",
            add(pa.original_contract_sum, pa.net_change_orders), pa.contract_sum_to_date,
            {"original contract sum": pa.original_contract_sum,
             "net change by change orders": pa.net_change_orders},
            f"original contract sum {pa.original_contract_sum} + net change orders "
            f"{pa.net_change_orders}",
        ),
        _formula(
            "total earned less retainage",
            sub(pa.total_completed_to_date, pa.retainage_to_date),
            pa.total_earned_less_retainage,
            {"total completed to date": pa.total_completed_to_date,
             "retainage to date": pa.retainage_to_date},
            f"completed to date {pa.total_completed_to_date} - retainage {pa.retainage_to_date}",
        ),
        _formula(
            "current payment due",
            sub(pa.total_earned_less_retainage, pa.previous_certificates),
            pa.current_payment_due,
            {"total earned less retainage": pa.total_earned_less_retainage,
             "previous certificates": pa.previous_certificates},
            f"earned less retainage {pa.total_earned_less_retainage} - previous certificates "
            f"{pa.previous_certificates}",
        ),
    ]
    if not pa.lines:
        results.append(_issue("pay_app", "no continuation sheet lines were read"))
    else:
        for field, total, label in (
            ("this_period", pa.total_this_period, "total this period"),
            ("retainage", pa.total_retainage_this_period, "total retainage this period"),
        ):
            values = [getattr(line, field) for line in pa.lines]
            line_sum = None if None in values else sum(values, Decimal(0))
            results.append(_formula(
                label, line_sum, total,
                {f"line {field.replace('_', ' ')}": line_sum},
                f"continuation lines sum to {line_sum}",
            ))
    if inv.total is not None and pa.current_payment_due is not None:
        if inv.total != pa.current_payment_due:
            results.append(_issue(
                "pay_app",
                f"the bill total {inv.total} differs from the current payment due "
                f"{pa.current_payment_due}",
            ))
    return [r for r in results if r is not None]


def check_lien_waiver(inv: ExtractedInvoice) -> list[ExtractionIssue]:
    """An attached waiver's amount equals the current payment due (or the bill total)."""
    if inv.lien_waiver_attached is not True:
        return []
    due = inv.pay_app.current_payment_due if inv.pay_app is not None else inv.total
    if inv.lien_waiver_amount is None:
        return [_issue("lien_waiver", "a lien waiver is attached but its amount was not read")]
    if due is None:
        return [_issue("lien_waiver", "a lien waiver is attached but the payment due was not read")]
    if inv.lien_waiver_amount != due:
        return [_issue(
            "lien_waiver",
            f"the lien waiver amount {inv.lien_waiver_amount} differs from the payment due {due}",
        )]
    return []


# A printed amount: optional "(" or "-", optional "$", digits with optional thousands
# separators and decimals, optional ")". Only tokens with decimals or a "$" count as money,
# so document numbers and dates are not mistaken for amounts.
_AMOUNT_RE = re.compile(
    r"(?P<open>\()?[ \t]*(?P<minus>-)?[ \t]*(?P<dollar>\$)?[ \t]*"
    r"(?P<int>\d{1,3}(?:[,]\d{3})+|\d+)(?P<frac>\.\d+)?(?:[ \t]*(?P<close>\)))?"
)


def printed_amounts(text: str) -> set[Decimal]:
    """Every money amount printed in the text, signed (parentheses or minus = negative)."""
    amounts = set()
    for m in _AMOUNT_RE.finditer(text):
        if m.group("frac") is None and m.group("dollar") is None:
            continue
        value = Decimal(re.sub(r"\D", "", m.group("int")) + (m.group("frac") or ""))
        if m.group("minus") or (m.group("open") and m.group("close")):
            value = -value
        amounts.add(value)
    return amounts


def _squash(text: str) -> str:
    return "".join(text.split())


def check_grounding(inv: ExtractedInvoice, text: str) -> list[ExtractionIssue]:
    """Identifiers and the total must appear in the PDF text, or they were not read from it.

    Identifiers are compared ignoring whitespace (layout extraction adds and drops spaces)
    but not case. The total must equal, sign included, an amount printed in the text.
    """
    issues = []
    haystack = _squash(text)
    for label, value in (
        ("invoice number", inv.invoice_no),
        ("customer reference", inv.reference_raw),
        ("replaced invoice number", inv.replaces_invoice_no),
        ("original invoice reference", inv.original_invoice_ref),
    ):
        if value is not None and _squash(value) not in haystack:
            issues.append(_issue(
                "grounding", f"the {label} {value!r} does not appear in the document text"
            ))
    if inv.total is not None and inv.total not in printed_amounts(text):
        issues.append(_issue(
            "grounding", f"the total {inv.total} does not appear in the document text"
        ))
    return issues


def check_invoice(inv: ExtractedInvoice, text: str, scanned: bool = False) -> list[ExtractionIssue]:
    """All post-extraction checks. An empty list means nothing to hold the document for.

    A scan has no text to ground against: grounding is replaced by one `scanned` issue,
    and the arithmetic checks still run."""
    grounding = [_issue("scanned", SCANNED_MESSAGE)] if scanned else check_grounding(inv, text)
    return [
        *check_required(inv),
        *check_arithmetic(inv),
        *check_pay_app(inv),
        *check_lien_waiver(inv),
        *grounding,
    ]


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


def cache_path(
    cache_dir: Path, file_sha: str, model: str, prompt_hash: str, mode: InputMode, schema_sha: str
) -> Path:
    key = hashlib.sha256(json.dumps(
        {"file": file_sha, "model": model, "prompt": prompt_hash, "input_mode": mode,
         "schema": schema_sha},
        sort_keys=True,
    ).encode("utf-8")).hexdigest()
    return cache_dir / f"{file_sha}.{key[:16]}.json"


def load_cached(path: Path) -> ExtractionResult | None:
    """A saved result, or None if there is none or it no longer validates."""
    try:
        result = ExtractionResult.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return result if result.invoice is not None else None


def write_json_atomic(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


@dataclass
class _Attempts:
    count: int = 0
    usage: TokenUsage = TokenUsage()
    served_model: str | None = None


def _ask_model(
    client: Any,
    llm: LLMSettings,
    prompt: Prompt,
    schema: dict[str, Any],
    content: list[dict[str, Any]],
    source_file: str,
    source_sha256: str,
    log: _Attempts,
) -> tuple[ExtractedInvoice | None, list[ExtractionIssue]]:
    """Request, validate, retry with the errors. Returns (invoice, issues if none)."""
    previous: str | None = None
    errors: list[str] = []
    for attempt in range(1 + llm.schema_retries):
        retry_note = None if attempt == 0 else render_retry(prompt, previous or "(none)", errors)
        request = build_request(llm, prompt, schema, content, retry_note)
        log.count += 1
        try:
            response = client.beta.messages.create(**request)
        except anthropic.APIError as exc:
            return None, [_issue("llm_error", f"API error: {type(exc).__name__}: {exc}")]
        log.usage = log.usage + _usage_of(response)
        log.served_model = getattr(response, "model", None) or log.served_model
        if response.stop_reason == "refusal":
            return None, [_issue("llm_error", "the model declined to read the document")]
        text, problem = answer_text(response)
        if problem is None and text is not None:
            invoice, errors = validate_answer(text, source_file, source_sha256)
            if invoice is not None:
                return invoice, []
        else:
            errors = [problem or "no answer"]
        previous = text
    return None, [_issue(
        "invalid_answer",
        f"no valid answer after {log.count} attempt(s): " + "; ".join(errors),
    )]


def extract_invoice(
    path: Path,
    config: Config,
    client: Any,
    *,
    logger: ExecutionLogger | None = None,
    prompt: Prompt | None = None,
    cache_dir: Path | None = None,
    timer: Callable[[], float] = time.monotonic,
    offline: bool = False,
) -> ExtractionResult:
    """Extract one PDF. Never raises for a bad document: problems become issues.

    `client` is anything with `beta.messages.create(**request)` returning an Anthropic
    Message (tests pass a fake). `prompt` and `cache_dir` default to settings. With
    `offline`, only the cache is used: a document with no cached result gets an `offline`
    issue (no invoice) and the client is never called, so it may be None. Without
    `offline`, a None client means the API key is not set: the cache is still used, and a
    miss gets a `no_api_key` issue (no invoice).
    """
    start = timer()
    llm = config.settings.llm
    prompt = prompt or load_prompt(llm)
    folder = cache_dir or config.settings.outputs.cache_dir
    schema = llm_schema()
    sha = file_sha256(path)
    base = {
        "source_file": path.name, "source_sha256": sha, "model": llm.model,
        "prompt_hash": prompt.sha256, "input_mode": llm.input_mode,
    }

    def finish(**fields: Any) -> ExtractionResult:
        elapsed = int(round((timer() - start) * 1000))
        result = ExtractionResult(**base, **fields, duration_ms=max(elapsed, 0))
        if logger is not None:
            log_result(logger, result)
        return result

    def unreadable(reason: str) -> ExtractionResult:
        return finish(invoice=None, attempts=0, cache_hit=False,
                      issues=[_issue("unreadable", reason)])

    try:
        problem = file_problem(path, config.settings.inputs.invoice_glob)
    except OSError as exc:
        return unreadable(f"cannot read the file: {type(exc).__name__}: {exc}")
    if problem is not None:
        return unreadable(problem)
    try:
        pages = read_pdf_text(path)
        text = render_text(pages)
        pdf_bytes = path.read_bytes()
    except Exception as exc:  # pdfplumber raises several types for a bad file
        return unreadable(unreadable_reason(exc))
    if not pages:
        return unreadable("the PDF has no pages; AP to ask the sender to resend it")

    # A scan (no text layer) is sent as the PDF itself, so the model reads the page image.
    scanned = not has_text_layer(pages)
    mode: InputMode = SCANNED_MODE if scanned else llm.input_mode
    base.update(input_mode=mode, scanned=scanned)

    cached_at = cache_path(folder, sha, llm.model, prompt.sha256, mode, schema_hash(schema))
    cached = load_cached(cached_at)
    if cached is not None and cached.invoice is not None:
        # The entry may come from another file with the same bytes (a resent duplicate):
        # the invoice must name this file.
        invoice = cached.invoice.model_copy(update={"source_file": path.name})
        return finish(invoice=invoice, attempts=0, cache_hit=True,
                      served_model=cached.served_model,
                      issues=check_invoice(invoice, text, scanned))

    if offline:
        return finish(invoice=None, attempts=0, cache_hit=False,
                      issues=[_issue("offline", OFFLINE_MESSAGE)])
    if client is None:
        return finish(invoice=None, attempts=0, cache_hit=False, issues=[_issue(
            "no_api_key", f"not extracted: {llm.api_key_env} not set, and there is no cached "
                          f"extraction of this file for the current model, prompt, input "
                          f"mode and schema")])

    attempts = _Attempts()
    invoice, issues = _ask_model(
        client, llm, prompt, schema, document_content(mode, text, pdf_bytes),
        path.name, sha, attempts,
    )
    if invoice is not None:
        issues = check_invoice(invoice, text, scanned)
    result = finish(invoice=invoice, attempts=attempts.count, usage=attempts.usage,
                    served_model=attempts.served_model, cache_hit=False, issues=issues)
    if invoice is not None:
        write_json_atomic(cached_at, result.model_dump_json(indent=2))
    return result


def log_result(logger: ExecutionLogger, result: ExtractionResult) -> None:
    """One execution-log event per document."""
    if result.invoice is None:
        status = "ERROR"
    else:
        status = "WARN" if result.issues else "OK"
    logger.log_event(result.source_file, LOG_STEP, status, {
        "file": result.source_file,
        "source_sha256": result.source_sha256,
        "model": result.model,
        "served_model": result.served_model,
        "prompt_hash": result.prompt_hash,
        "input_mode": result.input_mode,
        "scanned": result.scanned,
        "cache_hit": result.cache_hit,
        "attempts": result.attempts,
        "input_tokens": result.usage.input_tokens,
        "output_tokens": result.usage.output_tokens,
        "cache_read_input_tokens": result.usage.cache_read_input_tokens,
        "cache_creation_input_tokens": result.usage.cache_creation_input_tokens,
        "duration_ms": result.duration_ms,
        "issues": [issue.model_dump() for issue in result.issues],
    })


@dataclass(frozen=True)
class FolderExtraction:
    results: list[ExtractionResult]
    skipped: list[str]   # files in the folder that are not invoices (lock files, non-PDFs)


def extract_folder(
    folder: Path,
    config: Config,
    client: Any,
    *,
    logger: ExecutionLogger | None = None,
    on_result: Callable[[ExtractionResult], None] | None = None,
    cache_dir: Path | None = None,
) -> FolderExtraction:
    """Extract every invoice PDF in a folder (settings invoice_glob, ignore prefixes)."""
    inputs = config.settings.inputs
    files, skipped = contract_files(folder, inputs.invoice_glob, inputs.ignore_file_prefixes)
    prompt = load_prompt(config.settings.llm)
    results = []
    for path in files:
        result = extract_invoice(path, config, client, logger=logger, prompt=prompt,
                                 cache_dir=cache_dir)
        results.append(result)
        if on_result is not None:
            on_result(result)
    return FolderExtraction(results=results, skipped=skipped)


def write_results(results: Iterable[ExtractionResult], out_dir: Path) -> list[Path]:
    """One `<pdf stem>.json` per result in out_dir."""
    written = []
    for result in results:
        target = out_dir / f"{Path(result.source_file).stem}.json"
        write_json_atomic(target, result.model_dump_json(indent=2))
        written.append(target)
    return written
