"""Load and validate all configuration in one place.

settings.yaml -> Settings (locations, environment, LLM, logging)
rules.yaml    -> Rules    (AP policy values)
.env          -> secrets  (API key)

Every key is required. A missing, unknown or invalid key raises ConfigError naming the key.
There are no silent defaults.
"""

from __future__ import annotations

import codecs
import os
import re
import string
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

import yaml
from dotenv import load_dotenv
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    SecretStr,
    ValidationError,
    ValidationInfo,
    model_validator,
)

from ap_automation.models.reference import Vendor  # models never import config
from ap_automation.models.types import Category, DocType, MatchIssueKind

_ROOT_CONTEXT_KEY = "project_root"

# What an additional approver's threshold is compared with (rules.yaml approvals).
ApprovalBasisKind = Literal["gross_work", "bill_total"]


class ConfigError(Exception):
    """Raised when configuration is missing, unreadable or invalid."""


# ---------------------------------------------------------------------------
# Shared field types
# ---------------------------------------------------------------------------


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        str_min_length=1,
        populate_by_name=True,
    )


def _reject_float(value: Any) -> Any:
    if isinstance(value, float):
        raise ValueError(f"money must be a quoted string such as '{value:.2f}', not a float")
    return value


def _non_negative(value: Decimal) -> Decimal:
    if not value.is_finite() or value < 0:
        raise ValueError("must be a non-negative amount")
    return value


Money = Annotated[Decimal, BeforeValidator(_reject_float), AfterValidator(_non_negative)]


def _resolve_against_root(value: Path, info: ValidationInfo) -> Path:
    root = (info.context or {}).get(_ROOT_CONTEXT_KEY)
    if root is None:
        raise ValueError("project root is not known; load settings through load_config()")
    return value if value.is_absolute() else (root / value).resolve()


ProjectPath = Annotated[Path, AfterValidator(_resolve_against_root)]


def _digits(value: str) -> str:
    if not value.isdigit():
        raise ValueError("GL account must contain digits only")
    return value


GLAccount = Annotated[str, AfterValidator(_digits)]


# ---------------------------------------------------------------------------
# settings.yaml
# ---------------------------------------------------------------------------


class MasterDataSheets(_StrictModel):
    readme: str
    entities: str
    projects: str
    departments: str
    gl_intacct: str
    gl_entrata: str
    cost_codes: str
    cost_types: str
    vendors: str
    allocation: str
    periods: str


class SheetColumns(_StrictModel):
    """Model field -> column header for one sheet. None = the workbook has no such column."""

    def headers(self) -> dict[str, str]:
        """Field -> header for the columns the workbook has (None entries left out)."""
        return {k: v for k, v in self.model_dump().items() if v is not None}

    @model_validator(mode="after")
    def _unique_headers(self) -> SheetColumns:
        seen: dict[str, str] = {}
        for field, header in self.headers().items():
            key = " ".join(header.split()).casefold()
            if key in seen:
                raise ValueError(f"header '{header}' is mapped to both {seen[key]} and {field}")
            seen[key] = field
        return self


class EntityColumns(SheetColumns):
    entity_id: str
    legal_name: str
    role: str
    entity_type: str
    ap_system: str


class ProjectColumns(SheetColumns):
    project_id: str
    name: str
    state: str
    owner_entity: str
    ap_posting_entity: str
    status: str
    ap_system: str
    approver: str


class DepartmentColumns(SheetColumns):
    department_id: str
    name: str
    primary_entity: str


class IntacctGLColumns(SheetColumns):
    acct_no: str
    name: str
    account_type: str
    system: str
    usage_notes: str


class EntrataGLColumns(SheetColumns):
    gl_account: str
    name: str


class CostCodeColumns(SheetColumns):
    cost_code: str
    description: str
    allowed_cost_types: str


class CostTypeColumns(SheetColumns):
    cost_type_id: str
    description: str
    cogs_account: str


class VendorColumns(SheetColumns):
    vendor_id: str
    name: str
    status: str
    vendor_type: str
    is_1099: str
    terms: str
    remit_address: str
    phone: str
    email: str | None  # the vendor master has no email column today
    bank_last4: str
    coi_expiration: str
    w9_on_file: str
    lien_waiver_required: str
    default_gl: str
    owner_dept: str
    notes: str


class AllocationColumns(SheetColumns):
    entity_id: str
    fraction: str


class PeriodColumns(SheetColumns):
    label: str
    status: str


class MasterDataColumns(_StrictModel):
    entities: EntityColumns
    projects: ProjectColumns
    departments: DepartmentColumns
    gl_intacct: IntacctGLColumns
    gl_entrata: EntrataGLColumns
    cost_codes: CostCodeColumns
    cost_types: CostTypeColumns
    vendors: VendorColumns
    allocation: AllocationColumns
    periods: PeriodColumns


class MasterDataWorkbook(_StrictModel):
    path: ProjectPath
    sheets: MasterDataSheets
    columns: MasterDataColumns


class HistorySheets(_StrictModel):
    bill_history: str


class BillHistoryColumns(SheetColumns):
    record_id: str
    system: str
    vendor_id: str
    vendor_name: str
    bill_no: str
    doc_type: str
    bill_date: str
    entity: str
    project_id: str
    task_id: str
    cost_type_id: str
    primary_gl: str
    reference: str
    gross_amount: str
    retainage: str
    bill_total: str
    status: str
    entered_on: str


class HistoryColumns(_StrictModel):
    bill_history: BillHistoryColumns


class HistoryWorkbook(_StrictModel):
    path: ProjectPath
    sheets: HistorySheets
    columns: HistoryColumns


class WorkbookFormat(_StrictModel):
    """How values are written in the reference workbooks."""

    date_formats: list[str] = Field(min_length=1)
    period_label_format: str
    true_values: list[str] = Field(min_length=1)
    false_values: list[str] = Field(min_length=1)
    not_applicable_values: list[str]
    list_separator: str = Field(min_length=1)
    allocation_total_label: str

    @model_validator(mode="after")
    def _disjoint_flags(self) -> WorkbookFormat:
        both = {v.casefold() for v in self.true_values} & {v.casefold() for v in self.false_values}
        if both:
            raise ValueError(f"values listed as both true and false: {sorted(both)}")
        return self


class ImportTemplateSheets(_StrictModel):
    field_guide: str
    intacct_import: str
    example_completed: str
    entrata_handoff: str


class FieldGuideColumns(_StrictModel):
    """How the Field_Guide tab marks a required import column (Task 10 validation)."""

    field: str                      # header of the column naming the import field
    required: str                   # header of the "Required" column
    required_values: list[str] = Field(min_length=1)   # values meaning required (case ignored)


class ImportTemplateWorkbook(_StrictModel):
    path: ProjectPath
    sheets: ImportTemplateSheets
    field_guide: FieldGuideColumns


def _project_pattern(value: str | None) -> str | None:
    """A regex with a named group `project` (the project number inside a document number)."""
    if value is None:
        return None
    try:
        pattern = re.compile(value)
    except re.error as exc:
        raise ValueError(f"invalid regular expression: {exc}") from exc
    if "project" not in pattern.groupindex:
        raise ValueError("pattern must have a named group (?P<project>...)")
    return value


ProjectPattern = Annotated[str | None, AfterValidator(_project_pattern)]


def _group_pattern(group: str) -> Callable[[str], str]:
    """Validator: a regular expression (case ignored) with the named group `group`."""

    def check(value: str) -> str:
        try:
            pattern = re.compile(value, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        if group not in pattern.groupindex:
            raise ValueError(f"pattern must have a named group (?P<{group}>...)")
        return value

    return check


DocNoPattern = Annotated[str, AfterValidator(_group_pattern("doc_no"))]
NumberPattern = Annotated[str, AfterValidator(_group_pattern("number"))]
Score = Annotated[int, Field(ge=0, le=100)]


class POFields(_StrictModel):
    doc_no: str
    doc_date: str
    vendor: str
    project: str
    description: str
    status: str


class POLineColumns(_StrictModel):
    """PurchaseDocLine field -> column header text in the PO line table."""

    line_no: str
    description: str
    cost_code: str
    cost_type: str
    pricing: str
    amount: str


class POLinesLayout(_StrictModel):
    columns: POLineColumns
    total_label: str


class PurchaseOrderLayout(_StrictModel):
    title: str
    fields: POFields
    lines: POLinesLayout
    project_in_doc_no: ProjectPattern


class SubcontractFields(_StrictModel):
    doc_no: str
    doc_date: str
    vendor: str
    project: str
    description: str
    cost_code_type: str
    original_contract: str


class ChangeOrderColumns(_StrictModel):
    """ChangeOrder field -> column header text in the change order log."""

    co_id: str
    description: str
    status: str
    co_date: str
    amount: str


class ChangeOrderLogLayout(_StrictModel):
    columns: ChangeOrderColumns
    empty_text: str
    revised_label: str
    executed_statuses: list[str] = Field(min_length=1)
    not_executed_markers: list[str] = Field(min_length=1)


class SubcontractLayout(_StrictModel):
    title: str
    fields: SubcontractFields
    cost_code_type_separator: str
    retainage_clause: str
    retainage_keyword: str
    lien_waiver_clause: str
    lien_waiver_keyword: str
    change_orders: ChangeOrderLogLayout
    project_in_doc_no: ProjectPattern


class ServiceAgreementFields(_StrictModel):
    doc_no: str
    owner: str
    project: str
    vendor: str
    term: str
    description: str
    monthly_fee: str


class ServiceAgreementLayout(_StrictModel):
    title: str
    fields: ServiceAgreementFields
    term_separator: str
    component_joiners: list[str]
    project_in_doc_no: ProjectPattern


class ContractLayout(_StrictModel):
    """How the purchase order, subcontract and service agreement templates are printed.

    The three template keys are the PurchaseDocType values.
    """

    date_formats: list[str] = Field(min_length=1)
    line_tolerance: float = Field(gt=0)
    label_font_marker: str
    note_font_marker: str
    unit_rate_separators: list[str] = Field(min_length=1)
    purchase_order: PurchaseOrderLayout
    subcontract: SubcontractLayout
    service_agreement: ServiceAgreementLayout

    @model_validator(mode="after")
    def _distinct_titles(self) -> ContractLayout:
        titles = [
            " ".join(t.split()).casefold()
            for t in (self.purchase_order.title, self.subcontract.title,
                      self.service_agreement.title)
        ]
        if len(set(titles)) != len(titles):
            raise ValueError("the three template titles must differ")
        return self


class Inputs(_StrictModel):
    brief: ProjectPath
    policy: ProjectPath
    master_data: MasterDataWorkbook
    history: HistoryWorkbook
    import_template: ImportTemplateWorkbook
    workbook_format: WorkbookFormat
    contracts_dir: ProjectPath
    contract_glob: str
    ignore_file_prefixes: list[str]
    name_equivalents: dict[str, str]
    contract_layout: ContractLayout
    invoice_batches: dict[str, ProjectPath] = Field(min_length=1)
    invoice_glob: str


class ReferenceMatching(_StrictModel):
    purchase_doc_patterns: list[DocNoPattern] = Field(min_length=1)
    number_pattern: DocNoPattern


class FuzzyChoice(_StrictModel):
    """Pick the best candidate when it scores at least `threshold` and `margin` more than
    the next one (scores 0-100)."""

    threshold: Score
    margin: Score


class InvoiceLineMatching(FuzzyChoice):
    word_similarity: Score
    min_word_length: PositiveInt
    stopwords: list[str]


class LikelyDocWeights(_StrictModel):
    unit_rate: NonNegativeInt
    project_text: NonNegativeInt
    cost_code_fit: NonNegativeInt


class LikelyPurchaseDoc(_StrictModel):
    weights: LikelyDocWeights
    description_threshold: Score
    min_score: PositiveInt
    margin: NonNegativeInt


class MatchingSettings(_StrictModel):
    """Task 6 matching tolerances and patterns (reading documents, not AP policy)."""

    reference: ReferenceMatching
    legal_suffixes: list[str]
    care_of_markers: list[str] = Field(min_length=1)
    vendor_name: FuzzyChoice
    invoice_lines: InvoiceLineMatching
    change_order_pattern: NumberPattern
    likely_purchase_doc: LikelyPurchaseDoc


class PaymentDetailSettings(_StrictModel):
    """Task 7 BANKCHG: how printed addresses and phones are compared with the vendor master."""

    address_abbreviations: dict[str, str]
    remit_on_file_phrases: list[str]
    phone_country_code: str | None

    @model_validator(mode="after")
    def _digits_code(self) -> PaymentDetailSettings:
        if self.phone_country_code is not None and not self.phone_country_code.isdigit():
            raise ValueError("phone_country_code must contain digits only")
        return self


def _backup_name(value: str) -> str:
    """A file name format with {stem}, {suffix} and {timestamp} (the ledger backup)."""
    try:
        sample = value.format(stem="s", suffix="x", timestamp="t")
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError(f"use only {{stem}}, {{suffix}} and {{timestamp}}: {exc}") from exc
    if "{timestamp}" not in value:
        raise ValueError("must contain {timestamp}, so each backup gets its own name")
    if any(sep in sample for sep in ("/", "\\")):
        raise ValueError("must be a file name, not a path")
    return value


def _timestamp_format(value: str) -> str:
    if "%" not in value:
        raise ValueError("must be a strftime format such as %Y%m%dT%H%M%S%fZ")
    return value


def _run_id_format(value: str) -> str:
    """The run folder name format, with {timestamp} and {label} (Task 11)."""
    try:
        sample = value.format(timestamp="t", label="l")
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError(f"use only {{timestamp}} and {{label}}: {exc}") from exc
    if "{timestamp}" not in value or "{label}" not in value:
        raise ValueError("must contain {timestamp} and {label}")
    if any(sep in sample for sep in ("/", "\\")) or sample in (".", ".."):
        raise ValueError("must be a folder name, not a path")
    return value


def _regex(value: str) -> str:
    try:
        re.compile(value)
    except re.error as exc:
        raise ValueError(f"invalid regular expression: {exc}") from exc
    return value


def _file_name(value: str) -> str:
    if Path(value).name != value or value in (".", ".."):
        raise ValueError("must be a plain file name, without folders")
    return value


FileName = Annotated[str, AfterValidator(_file_name)]


class OutputFiles(_StrictModel):
    """Task 10: the deliverable files written into each run folder."""

    intacct_import: FileName
    entrata_handoff: FileName
    exception_log: FileName
    approvals: FileName
    filled_template: FileName

    @model_validator(mode="after")
    def _unique(self) -> OutputFiles:
        names = list(self.model_dump().values())
        if len(set(names)) != len(names):
            raise ValueError("output file names must be different")
        return self


class Outputs(_StrictModel):
    runs_dir: ProjectPath
    state_dir: ProjectPath
    ledger_file: str
    ledger_backup_name: Annotated[str, AfterValidator(_backup_name)]
    ledger_backup_timestamp: Annotated[str, AfterValidator(_timestamp_format)]
    reference_dir: ProjectPath
    po_index_file: str
    cache_dir: ProjectPath
    extract_dir: ProjectPath
    files: OutputFiles
    staging_prefix: FileName   # temporary folder inside the run folder (Task 10)
    # Task 11: run folders and their manifest.
    run_id_format: Annotated[str, AfterValidator(_run_id_format)]
    run_timestamp_format: Annotated[str, AfterValidator(_timestamp_format)]
    run_label_pattern: Annotated[str, AfterValidator(_regex)]
    manifest_file: FileName

    @model_validator(mode="after")
    def _manifest_not_an_output(self) -> Outputs:
        if self.manifest_file in self.files.model_dump().values():
            raise ValueError("manifest_file must differ from the outputs.files names")
        return self


class LLMSettings(_StrictModel):
    provider: str
    model: str
    max_tokens: PositiveInt
    temperature: float | None = Field(ge=0, le=1)
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None
    api_key_env: str
    input_mode: Literal["text", "pdf"]
    timeout_seconds: PositiveInt
    api_max_retries: NonNegativeInt
    schema_retries: NonNegativeInt
    fallbacks: Literal["default"] | None
    fallback_beta: str | None
    prompt_file: ProjectPath
    retry_prompt_file: ProjectPath

    @model_validator(mode="after")
    def _fallback_beta_when_needed(self) -> LLMSettings:
        if self.fallbacks is not None and self.fallback_beta is None:
            raise ValueError("fallback_beta is required when fallbacks is set")
        return self


class LoggingSettings(_StrictModel):
    execution_log_file: str
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


# Placeholders the coding templates may use (Task 9). Names, not values: coding fills them.
TEMPLATE_FIELDS: frozenset[str] = frozenset({
    "vendor_name", "vendor_short", "invoice_no", "application_no", "project_id",
    "project_name", "reference_no", "original_invoice", "item", "tax", "entity",
    "share_pct", "retainage_pct", "cost_code", "po_line_no",
})
APPROVER_FIELDS: frozenset[str] = frozenset({"title", "department"})
# Placeholders of the approval basis text (Task 10 approvals.csv), e.g. "VP Construction:
# gross work $148,500.00 exceeds $100,000.00".
APPROVAL_BASIS_FIELDS: frozenset[str] = frozenset({"title", "basis", "amount", "threshold"})


def template_fields(template: str) -> list[str]:
    """The placeholder names in a str.format template ("{item} x" -> ["item"])."""
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ValueError(f"invalid template {template!r}: {exc}") from exc
    names = []
    for _, name, spec, conversion in parsed:
        if name is None:
            continue
        if not name.isidentifier() or spec or conversion:
            raise ValueError(f"template {template!r}: use plain {{name}} placeholders only")
        names.append(name)
    return names


def _template(allowed: frozenset[str]) -> Callable[[str], str]:
    def check(value: str) -> str:
        unknown = sorted(set(template_fields(value)) - allowed)
        if unknown:
            raise ValueError(f"unknown placeholders {unknown} (use {sorted(allowed)})")
        return value

    return check


Template = Annotated[str, AfterValidator(_template(TEMPLATE_FIELDS))]
ApproverTemplate = Annotated[str, AfterValidator(_template(APPROVER_FIELDS))]
ApprovalBasisTemplate = Annotated[str, AfterValidator(_template(APPROVAL_BASIS_FIELDS))]
_DOC_KINDS = ("invoice", "pay_application", "credit_memo")  # DocType values that are coded


def _description_map(value: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Category -> document kind -> template; names must be categories and coded kinds."""
    for category, kinds in value.items():
        if category not in _CATEGORY_KEYS:
            raise ValueError(f"{category!r} is not a category (use {sorted(_CATEGORY_KEYS)})")
        bad = sorted(set(kinds) - set(_DOC_KINDS))
        if bad:
            raise ValueError(f"{category}: not document kinds: {bad} (use {list(_DOC_KINDS)})")
    return value


def _basis_labels(value: dict[str, str]) -> dict[str, str]:
    """One label per approval basis (rules.yaml approvals additional[].basis values)."""
    allowed = set(get_args(ApprovalBasisKind))
    if set(value) != allowed:
        raise ValueError(f"needs exactly the keys {sorted(allowed)}, got {sorted(value)}")
    return value


class CodingDocTypes(_StrictModel):
    bill: str
    adjustment: str


class LineMemos(_StrictModel):
    job_cost: Template
    job_cost_taxed: Template
    pay_app_work: Template
    pay_app_retainage: Template
    allocated: Template
    one_time: Template
    corporate: Template


class CodingSettings(_StrictModel):
    """Task 9: text and formats of the import file and the Entrata handoff."""

    # " " separators must not be stripped.
    model_config = ConfigDict(**{**_StrictModel.model_config, "str_strip_whitespace": False})

    doc_types: CodingDocTypes
    date_format: Annotated[str, AfterValidator(_timestamp_format)]
    max_text_length: PositiveInt
    vendor_short_words: PositiveInt
    descriptions: Annotated[dict[str, dict[str, Template]], AfterValidator(_description_map)]
    line_memos: LineMemos
    item_separator: str
    department_head_format: ApproverTemplate
    approver_separator: str
    approval_basis_format: ApprovalBasisTemplate
    approval_basis_labels: Annotated[dict[str, str], AfterValidator(_basis_labels)]

    def description_template(self, category: str, doc_type: str) -> str | None:
        return self.descriptions.get(category, {}).get(doc_type)


# Columns of the report files (Task 10). Names, not headers: settings.yaml `reports` maps
# each name to its header, in column order.
EXCEPTION_LOG_FIELDS: tuple[str, ...] = (
    "status", "source_file", "vendor_id", "vendor_name", "invoice_no", "amount",
    "exception_codes", "reasons", "primary_route", "routes", "confidence", "confidence_reason",
)
APPROVALS_FIELDS: tuple[str, ...] = (
    "source_file", "vendor_id", "vendor_name", "invoice_no", "doc_type", "system", "category",
    "amount", "approvers", "approval_basis",
)
REASON_FIELDS: frozenset[str] = frozenset({"code", "reason"})


def _columns(fields: Sequence[str]) -> Callable[[dict[str, str]], dict[str, str]]:
    def check(value: dict[str, str]) -> dict[str, str]:
        missing = [f for f in fields if f not in value]
        unknown = [f for f in value if f not in fields]
        if missing or unknown:
            raise ValueError(f"columns must be exactly {list(fields)} (in any order); "
                             f"missing {missing}, unknown {unknown}")
        headers = [h.strip() for h in value.values()]
        if any(not h for h in headers) or len(set(headers)) != len(headers):
            raise ValueError("column headers must be filled and different")
        return value

    return check


def _labels(keys: Sequence[str]) -> Callable[[dict[str, str]], dict[str, str]]:
    def check(value: dict[str, str]) -> dict[str, str]:
        if set(value) != set(keys):
            raise ValueError(f"needs exactly the keys {sorted(keys)}, got {sorted(value)}")
        return value

    return check


def _encoding(value: str) -> str:
    try:
        codecs.lookup(value)
    except LookupError as exc:
        raise ValueError(f"unknown text encoding {value!r}") from exc
    return value


class ReportSettings(_StrictModel):
    """Task 10: how the deliverable files are written. File names are `outputs.files`."""

    # "; " separators must not be stripped.
    model_config = ConfigDict(**{**_StrictModel.model_config, "str_strip_whitespace": False})

    csv_encoding: Annotated[str, AfterValidator(_encoding)]
    write_filled_template: bool
    xlsx_amount_format: str
    list_separator: str
    hold_reason_format: Annotated[str, AfterValidator(_template(REASON_FIELDS))]
    doc_type_labels: Annotated[dict[str, str], AfterValidator(_labels(get_args(DocType)))]
    category_labels: Annotated[dict[str, str], AfterValidator(_labels(get_args(Category)))]
    exception_log_columns: Annotated[dict[str, str],
                                     AfterValidator(_columns(EXCEPTION_LOG_FIELDS))]
    approvals_columns: Annotated[dict[str, str], AfterValidator(_columns(APPROVALS_FIELDS))]


class Settings(_StrictModel):
    project_root: Path
    env_file: ProjectPath
    inputs: Inputs
    matching: MatchingSettings
    payment_details: PaymentDetailSettings
    outputs: Outputs
    llm: LLMSettings
    logging: LoggingSettings
    coding: CodingSettings
    reports: ReportSettings

    @property
    def ledger_path(self) -> Path:
        return self.outputs.state_dir / self.outputs.ledger_file

    @property
    def po_index_path(self) -> Path:
        return self.outputs.reference_dir / self.outputs.po_index_file


# ---------------------------------------------------------------------------
# rules.yaml
# ---------------------------------------------------------------------------


def _vendor_field_names(value: list[str] | None) -> list[str] | None:
    """Vendor model field names (the vendor fields that mark a corporate vendor)."""
    if value is None:
        return None
    unknown = [name for name in value if name not in Vendor.model_fields]
    if unknown:
        raise ValueError(
            f"not vendor fields: {unknown} (use names from {sorted(Vendor.model_fields)})"
        )
    return value


class CategoryRule(_StrictModel):
    project_status: str | None
    system: str
    entity: str | None
    department: str | None
    # Policy §6: an invoice in this category must bill against an indexed purchase document.
    requires_purchase_doc: bool
    # Vendors tab fields that, all filled, mark a vendor of this category (corporate only).
    vendor_fields: Annotated[
        Annotated[list[str], Field(min_length=1)] | None, AfterValidator(_vendor_field_names)
    ]


class Categories(_StrictModel):
    construction: CategoryRule
    stabilized: CategoryRule
    corporate: CategoryRule

    @model_validator(mode="after")
    def _check(self) -> Categories:
        for name in ("construction", "stabilized"):
            if getattr(self, name).project_status is None:
                raise ValueError(f"{name}.project_status is required")
        for name in ("construction", "corporate"):
            if getattr(self, name).entity is None:
                raise ValueError(f"{name}.entity is required")
        if self.construction.department is None:
            raise ValueError("construction.department is required")
        if self.construction.project_status == self.stabilized.project_status:
            raise ValueError("construction and stabilized must use different project_status values")
        if self.corporate.vendor_fields is None:
            raise ValueError("corporate.vendor_fields is required (how a corporate vendor is known)")
        for name in ("construction", "stabilized"):
            if getattr(self, name).vendor_fields is not None:
                raise ValueError(f"{name}.vendor_fields must be null (identified by project status)")
        return self


class GLRange(_StrictModel):
    from_: GLAccount = Field(alias="from")
    to: GLAccount
    reason: str

    @model_validator(mode="after")
    def _ordered(self) -> GLRange:
        if int(self.from_) > int(self.to):
            raise ValueError("'from' must not be greater than 'to'")
        return self


class GLRules(_StrictModel):
    retainage_account: GLAccount
    one_time_services_account: GLAccount
    one_time_services_entity: str
    forbidden_note_marker: str  # GL_Intacct usage-note text that marks a forbidden account
    forbidden_accounts: list[GLRange]


class POMatching(_StrictModel):
    over_po_tolerance: Money
    service_agreement_fee_tolerance: Money


class PrimaryApprover(_StrictModel):
    source: Literal["projects_tab", "department_head", "fixed"]
    title: str | None

    @model_validator(mode="after")
    def _title_when_needed(self) -> PrimaryApprover:
        if self.source != "projects_tab" and self.title is None:
            raise ValueError(f"title is required when source is '{self.source}'")
        return self


class AdditionalApprover(_StrictModel):
    title: str
    threshold: Money
    basis: ApprovalBasisKind


class ApprovalRule(_StrictModel):
    primary: PrimaryApprover
    additional: list[AdditionalApprover]


class Approvals(_StrictModel):
    construction: ApprovalRule
    stabilized: ApprovalRule
    corporate: ApprovalRule
    vendor_credit: ApprovalRule


class ExceptionCode(_StrictModel):
    code: str
    meaning: str
    route: str


class ExceptionCodes(_StrictModel):
    """Exception codes keyed by purpose, so code never names a code literal (Policy §12)."""

    duplicate: ExceptionCode
    no_po: ExceptionCode
    over_po: ExceptionCode
    unapproved_change_order: ExceptionCode
    lien_waiver_missing: ExceptionCode
    coi_expired: ExceptionCode
    new_vendor: ExceptionCode
    bank_change: ExceptionCode
    other: ExceptionCode

    @model_validator(mode="after")
    def _unique_codes(self) -> ExceptionCodes:
        seen: dict[str, str] = {}
        for purpose in type(self).model_fields:
            code = getattr(self, purpose).code
            if code in seen:
                raise ValueError(f"code '{code}' is used by both {seen[code]} and {purpose}")
            seen[code] = purpose
        return self


def _merge_map(value: dict[str, str]) -> dict[str, str]:
    """Retired vendor ID -> surviving vendor ID: no self-merge, no cycles."""
    for retired in value:
        seen = [retired]
        current = retired
        while current in value:
            current = value[current]
            if current in seen:
                raise ValueError(f"merge cycle: {' -> '.join([*seen, current])}")
            seen.append(current)
    return value


class VendorRules(_StrictModel):
    active_status: str  # Vendors tab Status of a usable vendor (Policy §8)
    # Vendor fields coding needs on every bill (e.g. terms); blank -> hold (Task 7).
    coding_fields: Annotated[list[str], AfterValidator(_vendor_field_names)]
    # Retired vendor ID -> the vendor it was merged into (Task 8 duplicates, prior billings).
    # Checked against the vendor master when the duplicate sources are built.
    merged_into: Annotated[dict[str, str], AfterValidator(_merge_map)]


class PeriodRules(_StrictModel):
    open_status: str  # Periods tab Status of an open period (Policy §7)
    future_status: str  # Periods tab Status of a period not yet open
    # What to do with a bill dated in a Future period (Policy §7, §1; ASSUMPTIONS #43).
    future_dated_action: Literal["hold", "post_to_open"]

    @model_validator(mode="after")
    def _distinct_statuses(self) -> PeriodRules:
        if self.open_status.casefold() == self.future_status.casefold():
            raise ValueError("open_status and future_status must differ")
        return self


_ISSUE_KINDS: frozenset[str] = frozenset(get_args(MatchIssueKind))
_EXCEPTION_KEYS: tuple[str, ...] = tuple(ExceptionCodes.model_fields)
_CATEGORY_KEYS: frozenset[str] = frozenset(Categories.model_fields)


def _issue_map(value: dict[str, str]) -> dict[str, str]:
    """Matching issue kind -> exception purpose key; both must be known names."""
    unknown = sorted(set(value) - _ISSUE_KINDS)
    if unknown:
        raise ValueError(f"not matching issue kinds: {unknown} (use {sorted(_ISSUE_KINDS)})")
    bad = sorted({v for v in value.values() if v not in _EXCEPTION_KEYS})
    if bad:
        raise ValueError(f"not exception_codes keys: {bad} (use {list(_EXCEPTION_KEYS)})")
    return value


IssueMap = Annotated[dict[str, str], AfterValidator(_issue_map)]


class MatchIssueExceptions(_StrictModel):
    """Which exception each matching issue kind raises (Task 7)."""

    default: IssueMap
    by_category: dict[str, IssueMap]
    unknown_category: IssueMap

    @model_validator(mode="after")
    def _complete(self) -> MatchIssueExceptions:
        missing = sorted(_ISSUE_KINDS - set(self.default))
        if missing:
            raise ValueError(f"default must map every matching issue kind; missing {missing}")
        unknown = sorted(set(self.by_category) - _CATEGORY_KEYS)
        if unknown:
            raise ValueError(f"by_category: not categories: {unknown}")
        return self

    def exception_for(self, kind: str, category: str | None) -> str:
        """The purpose key for an issue kind, given the known or likely category."""
        override = (self.by_category.get(category, {}) if category is not None
                    else self.unknown_category)
        return override.get(kind, self.default[kind])


def _route_priority(value: list[str]) -> list[str]:
    if sorted(value) != sorted(_EXCEPTION_KEYS):
        raise ValueError(
            f"must name every exception_codes key exactly once: {list(_EXCEPTION_KEYS)}"
        )
    return value


class BankChangeRules(_StrictModel):
    # Vendor master fields compared with the invoice. Email is not offered: the vendor
    # master has no email column and the check never compares it (ASSUMPTIONS #27).
    compare: list[Literal["remit_address", "phone", "bank_last4"]]


AppliesTo = Literal["all", "pay_applications"]


class LienWaiverRules(_StrictModel):
    applies_to: AppliesTo
    required_type_words: list[str] = Field(min_length=1)
    rejected_type_words: list[str]
    note_keywords: list[str]


class CoiRules(_StrictModel):
    applies_to: AppliesTo


class InvoiceNumberRules(_StrictModel):
    """How an invoice number becomes its duplicate key (Task 8, Policy §10)."""

    # Not stripped: " " is a separator. Each separator is one character.
    model_config = ConfigDict(**{**_StrictModel.model_config, "str_strip_whitespace": False})

    separators: list[Annotated[str, Field(min_length=1, max_length=1)]] = Field(min_length=1)
    generic_prefixes: list[Annotated[str, AfterValidator(str.strip), Field(min_length=1)]]

    @model_validator(mode="after")
    def _prefixes_have_no_separators(self) -> InvoiceNumberRules:
        seps = set(self.separators)
        bad = [p for p in self.generic_prefixes if any(c in seps or c.isspace() for c in p)]
        if bad:
            raise ValueError(f"generic_prefixes must not contain separators: {bad}")
        return self


class DuplicateRules(_StrictModel):
    invoice_number: InvoiceNumberRules


# Names of the decimal module's rounding modes (decimal.ROUND_HALF_UP == "ROUND_HALF_UP").
RoundingMode = Literal[
    "ROUND_HALF_UP",
    "ROUND_HALF_EVEN",
    "ROUND_HALF_DOWN",
    "ROUND_UP",
    "ROUND_DOWN",
    "ROUND_CEILING",
    "ROUND_FLOOR",
    "ROUND_05UP",
]


class Rounding(_StrictModel):
    quantum: Money
    mode: RoundingMode
    tax_difference_to: Literal["largest_line"]
    allocation_difference_to_entity: str

    @model_validator(mode="after")
    def _positive_quantum(self) -> Rounding:
        if self.quantum <= 0:
            raise ValueError("quantum must be greater than zero")
        return self


def _term_key(text: str) -> str:
    return " ".join(text.split()).casefold()


def _term_days(value: dict[str, int]) -> dict[str, int]:
    seen: dict[str, str] = {}
    for term in value:
        key = _term_key(term)
        if key in seen:
            raise ValueError(f"terms {seen[key]!r} and {term!r} are the same")
        seen[key] = term
    return value


Keywords = Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]


class EntrataGLKeywords(_StrictModel):
    gl: str
    keywords: Keywords


class CodingRules(_StrictModel):
    """Task 9 coding policy values that are not in the master data workbook."""

    # Vendors tab Terms -> days to the due date (Policy §7).
    term_days: Annotated[dict[str, NonNegativeInt], AfterValidator(_term_days)] = Field(
        min_length=1)
    # Vendor Type values of shared corporate software vendors (Policy §2).
    shared_software_vendor_types: Keywords
    # Words marking a one-time service line on a shared software invoice (Policy §2).
    one_time_service_keywords: Keywords
    # Entrata GL per keyword (Policy §3).
    entrata_gl_keywords: list[EntrataGLKeywords] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_gls(self) -> CodingRules:
        gls = [e.gl for e in self.entrata_gl_keywords]
        repeated = sorted({g for g in gls if gls.count(g) > 1})
        if repeated:
            raise ValueError(f"entrata_gl_keywords lists {repeated} more than once")
        return self

    def days_for(self, term: str) -> int | None:
        """Days for a vendor master term (case and spacing ignored), or None if unknown."""
        key = _term_key(term)
        return next((d for t, d in self.term_days.items() if _term_key(t) == key), None)


def _exception_key(value: str) -> str:
    if value not in _EXCEPTION_KEYS:
        raise ValueError(f"not an exception_codes key: {value!r} (use {list(_EXCEPTION_KEYS)})")
    return value


class VendorTypeLimit(_StrictModel):
    """Hold a bill over `threshold` from a vendor whose Vendor Type is listed (Task 12;
    not in the policy: an extra control, off while rules.yaml lists none)."""

    vendor_types: Keywords     # Vendors tab Vendor Type values, case ignored
    threshold: Money           # held when the bill total is strictly greater
    exception: Annotated[str, AfterValidator(_exception_key)]


class Rules(_StrictModel):
    categories: Categories
    gl: GLRules
    po_matching: POMatching
    approvals: Approvals
    exception_codes: ExceptionCodes
    vendors: VendorRules
    periods: PeriodRules
    rounding: Rounding
    match_issue_exceptions: MatchIssueExceptions
    route_priority: Annotated[list[str], AfterValidator(_route_priority)]
    bank_change: BankChangeRules
    lien_waiver: LienWaiverRules
    coi: CoiRules
    duplicates: DuplicateRules
    coding: CodingRules
    vendor_type_limits: list[VendorTypeLimit]


# ---------------------------------------------------------------------------
# Combined config
# ---------------------------------------------------------------------------


class Config(_StrictModel):
    settings: Settings
    rules: Rules
    api_key: SecretStr | None  # None when the env var is unset; see require_api_key()

    def require_api_key(self) -> str:
        """Return the LLM API key, or fail naming the env var that must be set."""
        if self.api_key is None:
            raise ConfigError(
                f"environment variable {self.settings.llm.api_key_env} is not set "
                f"(put it in {self.settings.env_file})"
            )
        return self.api_key.get_secret_value()


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: top level must be a mapping of keys")
    return data


def _format_errors(exc: ValidationError, source: Path) -> str:
    lines = [f"invalid config in {source.name}:"]
    for err in exc.errors():
        key = ".".join(str(part) for part in err["loc"]) or "<root>"
        if err["type"] == "missing":
            msg = "missing required key"
        elif err["type"] == "extra_forbidden":
            msg = "unknown key"
        else:
            msg = err["msg"]
        lines.append(f"  - {key}: {msg}")
    return "\n".join(lines)


def _resolve_project_root(raw: dict[str, Any], settings_path: Path) -> Path:
    value = raw.get("project_root")
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            f"invalid config in {settings_path.name}:\n  - project_root: missing required key"
        )
    root = Path(value)
    return root if root.is_absolute() else (settings_path.parent / root).resolve()


def _input_paths(settings: Settings) -> list[tuple[str, Path, bool]]:
    """(key, path, is_dir) for every input location that must exist."""
    i = settings.inputs
    items = [
        ("inputs.brief", i.brief, False),
        ("inputs.policy", i.policy, False),
        ("inputs.master_data.path", i.master_data.path, False),
        ("inputs.history.path", i.history.path, False),
        ("inputs.import_template.path", i.import_template.path, False),
        ("inputs.contracts_dir", i.contracts_dir, True),
        ("llm.prompt_file", settings.llm.prompt_file, False),
        ("llm.retry_prompt_file", settings.llm.retry_prompt_file, False),
    ]
    items += [(f"inputs.invoice_batches.{name}", p, True) for name, p in i.invoice_batches.items()]
    return items


def _check_inputs_exist(settings: Settings, source: Path) -> None:
    problems = []
    for key, path, is_dir in _input_paths(settings):
        ok = path.is_dir() if is_dir else path.is_file()
        if not ok:
            kind = "folder" if is_dir else "file"
            problems.append(f"  - {key}: {kind} not found: {path}")
    if problems:
        raise ConfigError("\n".join([f"invalid config in {source.name}:", *problems]))


def _override_batches(settings: Settings, inbox: Sequence[str | Path]) -> Settings:
    batches: dict[str, Path] = {}
    for item in inbox:
        path = Path(item).expanduser().resolve()
        if not path.is_dir():
            raise ConfigError(f"inbox override: folder not found: {path}")
        if path.name in batches:
            raise ConfigError(f"inbox override: two inbox folders share the name '{path.name}'")
        batches[path.name] = path
    if not batches:
        raise ConfigError("inbox override: at least one folder is required")
    inputs = settings.inputs.model_copy(update={"invoice_batches": batches})
    return settings.model_copy(update={"inputs": inputs})


def load_config(
    settings_path: str | Path,
    rules_path: str | Path,
    inbox_override: Sequence[str | Path] | None = None,
) -> Config:
    """Load, resolve and validate settings, rules and secrets.

    Relative paths in settings resolve against project_root, which itself resolves against
    the folder holding the settings file. inbox_override (paths relative to the current
    directory) replaces inputs.invoice_batches for this run.
    """
    settings_path = Path(settings_path).resolve()
    rules_path = Path(rules_path).resolve()

    raw_settings = _read_yaml(settings_path)
    root = _resolve_project_root(raw_settings, settings_path)
    raw_settings = {**raw_settings, "project_root": str(root)}
    try:
        settings = Settings.model_validate(raw_settings, context={_ROOT_CONTEXT_KEY: root})
    except ValidationError as exc:
        raise ConfigError(_format_errors(exc, settings_path)) from exc

    if inbox_override is not None:
        settings = _override_batches(settings, inbox_override)
    _check_inputs_exist(settings, settings_path)

    raw_rules = _read_yaml(rules_path)
    try:
        rules = Rules.model_validate(raw_rules)
    except ValidationError as exc:
        raise ConfigError(_format_errors(exc, rules_path)) from exc

    if settings.env_file.is_file():
        load_dotenv(settings.env_file, override=False)
    key = os.environ.get(settings.llm.api_key_env, "").strip()

    return Config(settings=settings, rules=rules, api_key=SecretStr(key) if key else None)
