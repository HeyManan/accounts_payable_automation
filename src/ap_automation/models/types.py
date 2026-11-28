"""Shared field types, internal enums and base classes for the data models.

Money rules (CLAUDE.md rule 4):
- Money is decimal.Decimal in whole cents. Strings and ints are accepted, floats are rejected
  so binary rounding errors cannot get in. Amounts with fractions of a cent are rejected:
  round them with the configured quantum (rules.yaml rounding.quantum) before building a model.
- In JSON, money is a string with exactly 2 decimals ("146000.00").

Internal enums (document kind, severity, status, category, confidence) are Literals here.
Policy values (exception codes, routes, GL accounts, entity IDs, approver titles) are plain
strings that come from config or the master data workbook.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    PlainSerializer,
    WithJsonSchema,
    field_validator,
)

# The currency's minor unit (US cents). A data-format fact, not a policy value: how amounts
# are rounded and where rounding differences go is policy and lives in rules.yaml.
CENT = Decimal("0.01")

# ---------------------------------------------------------------------------
# Internal enums
# ---------------------------------------------------------------------------

# What kind of vendor document a PDF is (set by extraction).
DocType = Literal["invoice", "pay_application", "credit_memo", "other"]

# What kind of purchase document an invoice bills against (set by the PO index).
PurchaseDocType = Literal["purchase_order", "subcontract", "service_agreement"]

# Policy §2 categories. Same names as the keys of rules.yaml `categories`.
Category = Literal["construction", "stabilized", "corporate"]

# Outcome of a check that did not pass: HOLD stops the document, INFO is only noted.
Severity = Literal["HOLD", "INFO"]

# Final outcome for one document.
DecisionStatus = Literal["ENTERED", "HELD"]

Confidence = Literal["high", "medium", "low"]

# How the vendor on a document was identified in the vendor master.
#   exact_name       printed name equals the master name
#   normalized_name  equal after normalizing case, punctuation, "&"/"and", suffixes
#   fuzzy            closest active vendor by fuzzy score, above the threshold and clearly
#                    ahead of the next one (settings.yaml matching.vendor_name)
#   purchase_doc     vendor ID taken from the referenced PO / subcontract / agreement
#   none             not identified
VendorMatchMethod = Literal["exact_name", "normalized_name", "fuzzy", "purchase_doc", "none"]

# What matching (Task 6) found wrong or could not determine. Matching only reports these;
# the rules (Task 7) turn them into exception codes, holds and routes.
MatchIssueKind = Literal[
    "no_reference",                # the document prints no PO / subcontract / order reference
    "reference_not_found",         # a purchase document number that is not in the PO index
    "reference_inactive",          # in the PO index but inactive (removed, invalid, unparseable)
    "reference_ambiguous",         # more than one purchase document number in the reference
    "reference_not_purchase_doc",  # a reference that is no indexed document, where one is needed
    "vendor_not_found",            # no active vendor matches the printed name
    "vendor_ambiguous",            # two or more active vendors match about equally well
    "vendor_inactive",             # the name matches only an inactive vendor (e.g. merged V1092)
    "vendor_mismatch",             # the name clearly matches a different vendor than the PO's
    "vendor_unconfirmed",          # the name does not match the PO's vendor (nor clearly another)
    "project_unconfirmed",         # category / project cannot be determined
    "project_system_conflict",     # Projects tab AP System disagrees with the project status
    "bill_to_missing",             # no bill-to name was read
    "bill_to_invalid",             # the bill-to is not a Hillpointe legal entity
    "line_unmapped",               # an invoice line cannot be tied to one purchase document line
    "change_order_not_in_log",     # a line bills a change order the subcontract log does not have
]


# ---------------------------------------------------------------------------
# Decimal field types
# ---------------------------------------------------------------------------


def _reject_float(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("expected a decimal number, not a boolean")
    if isinstance(value, float):
        raise ValueError(
            f"floats are not accepted for exact amounts; pass a string such as '{value}'"
        )
    return value


def _finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("must be a finite number")
    return value


def _whole_cents(value: Decimal) -> Decimal:
    value = _finite(value)
    cents = value.quantize(CENT)
    if cents != value:
        raise ValueError(
            f"{value} has fractions of a cent; round it before building the model"
        )
    return cents  # normalized to 2 decimal places


def _percent(value: Decimal) -> Decimal:
    value = _finite(value)
    if not Decimal(0) <= value <= Decimal(100):
        raise ValueError("percent must be between 0 and 100 (10 means 10%)")
    return value


def _fraction(value: Decimal) -> Decimal:
    value = _finite(value)
    if not Decimal(0) <= value <= Decimal(1):
        raise ValueError("fraction must be between 0 and 1 (0.40 means 40%)")
    return value


def _plain_decimal_str(value: Decimal) -> str:
    return format(value, "f")  # never scientific notation


_MONEY_SCHEMA = {
    "type": "string",
    "description": (
        "Amount as a plain decimal string without currency symbol or thousands separators, "
        'e.g. "1234.56". Amounts printed in parentheses or with a minus sign are negative '
        'and start with "-".'
    ),
}
_NUMBER_SCHEMA = {
    "type": "string",
    "description": (
        'Number as a plain decimal string without thousands separators, e.g. "412.5" or "1800".'
    ),
}

Money = Annotated[
    Decimal,
    BeforeValidator(_reject_float),
    AfterValidator(_whole_cents),
    PlainSerializer(_plain_decimal_str, return_type=str, when_used="json"),
    WithJsonSchema(_MONEY_SCHEMA),
]
"""Signed amount in whole cents. JSON: string with 2 decimals."""

Number = Annotated[
    Decimal,
    BeforeValidator(_reject_float),
    AfterValidator(_finite),
    PlainSerializer(_plain_decimal_str, return_type=str, when_used="json"),
    WithJsonSchema(_NUMBER_SCHEMA),
]
"""Exact non-money number (quantity, unit rate). Any precision. JSON: string."""

Percent = Annotated[
    Decimal,
    BeforeValidator(_reject_float),
    AfterValidator(_percent),
    PlainSerializer(_plain_decimal_str, return_type=str, when_used="json"),
    WithJsonSchema(_NUMBER_SCHEMA),
]
"""Percentage as printed: 10 means 10%. Fields named *_pct use this."""

Fraction = Annotated[
    Decimal,
    BeforeValidator(_reject_float),
    AfterValidator(_fraction),
    PlainSerializer(_plain_decimal_str, return_type=str, when_used="json"),
    WithJsonSchema(_NUMBER_SCHEMA),
]
"""Share between 0 and 1: 0.40 means 40%. Fields named *fraction use this."""


def _sha256(value: str) -> str:
    value = value.lower()
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("must be a 64-character hex SHA-256 digest")
    return value


Sha256 = Annotated[str, AfterValidator(_sha256)]


def _last4(value: str) -> str:
    if len(value) != 4 or not value.isdigit():
        raise ValueError("must be exactly 4 digits (keep leading zeros, e.g. '0918')")
    return value


Last4 = Annotated[str, AfterValidator(_last4)]


# ---------------------------------------------------------------------------
# Base classes
# ---------------------------------------------------------------------------


class DataModel(BaseModel):
    """Base for reference, purchase-doc and pipeline models.

    Strict: unknown fields are rejected, instances are immutable, strings are stripped and
    may not be empty (a missing value is None, never "").
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        str_min_length=1,
    )


def _llm_schema(schema: dict[str, Any], cls: type) -> None:
    """Post-process an extraction model's JSON Schema for Claude structured outputs.

    - every property is listed in `required`: the model must answer each field, with null
      when the document does not show it (nothing is left out silently);
    - `title`, `default` and the class docstring are dropped (developer notes, not
      instructions for the model). Field descriptions are kept.
    """
    schema.pop("title", None)
    schema.pop("description", None)
    properties = schema.get("properties", {})
    for prop in properties.values():
        prop.pop("title", None)
        prop.pop("default", None)
    schema["required"] = list(properties)


class ExtractionModel(BaseModel):
    """Base for the LLM output schema (ExtractedInvoice and its parts).

    Its JSON Schema uses only what Claude structured outputs support: object, array, string,
    boolean, integer, null, enum, anyOf, $ref/$defs, format "date", and
    additionalProperties false on every object. No pattern/length/number constraints:
    value formats are checked by the validators here instead.

    Blank strings become None, because "not printed" is null, never "".
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        json_schema_extra=_llm_schema,
    )

    @field_validator("*", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value
