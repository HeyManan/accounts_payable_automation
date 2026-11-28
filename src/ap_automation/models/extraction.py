"""ExtractedInvoice: what the LLM read from one vendor document. This is its output schema.

Filled by Task 5 (LLM extraction). Read by Task 6 (matching), Task 7 (rules), Task 8 (dedupe),
Task 9 (coding).

Everything is "as printed": no lookups, no corrections, no inference. A field the document
does not show is null. The structured output schema sent to the Claude API is derived from
`ExtractedInvoice.model_json_schema()` by `core/extract.py llm_schema()`, which sends
nullable text, amounts and dates as strings where "" means null (ASSUMPTIONS #58).

`source_file` and `source_sha256` are not in the schema: the extraction code knows them and
adds them when it validates the model's answer, e.g.
`ExtractedInvoice.model_validate({**answer, "source_file": ..., "source_sha256": ...})`.
"""

from __future__ import annotations

from datetime import date

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from ap_automation.models.types import (
    DocType,
    ExtractionModel,
    Money,
    Number,
    Percent,
    Sha256,
)


class ExtractedVendor(ExtractionModel):
    """Vendor details as printed on the document (letterhead and remit-to)."""

    name: str | None = Field(None, description="Vendor name as printed in the letterhead.")
    address: str | None = Field(
        None,
        description="Vendor address from the letterhead, as printed, on one line with parts "
        "separated by ', '.",
    )
    phone: str | None = Field(None, description="Vendor phone number as printed.")
    email: str | None = Field(None, description="Vendor email address as printed.")
    remit_to: str | None = Field(
        None,
        description="Remit-to text exactly as printed (name and address on one line), or a "
        "remark such as 'Remit to address on file'. null when there is none.",
    )
    bank_name: str | None = Field(
        None, description="Bank name, if the document prints payment bank details."
    )
    bank_account_last4: str | None = Field(
        None,
        description="Last four digits of any bank account number printed on the document, "
        "digits only.",
    )


class ExtractedLine(ExtractionModel):
    """One line of an invoice or credit memo line table."""

    description: str | None = Field(
        None,
        description="Line description as printed. Join text that wraps onto the next row.",
    )
    qty: Number | None = Field(None, description="Quantity as printed.")
    unit: str | None = Field(None, description="Unit as printed, e.g. 'EA', 'TON', '4WK'.")
    rate: Number | None = Field(
        None, description="Unit price as printed. Negative when shown in parentheses."
    )
    amount: Money | None = Field(
        None, description="Line amount as printed. Negative when shown in parentheses."
    )
    taxable: bool | None = Field(
        None,
        description="Only when the document marks this line taxable (true) or non-taxable "
        "(false); otherwise null.",
    )


class ExtractedPayAppLine(ExtractionModel):
    """One line of a pay application continuation sheet (work completed this period)."""

    description: str | None = Field(None, description="Description of work as printed.")
    this_period: Money | None = Field(
        None, description="Work completed this period on this line, as printed."
    )
    retainage: Money | None = Field(
        None, description="Retainage on this line for this period, as printed (positive)."
    )
    change_order_ref: str | None = Field(
        None,
        description="Change order this line bills, as printed (e.g. 'Change Order 2'). null "
        "when the line is not a change order.",
    )


class ExtractedPayApp(ExtractionModel):
    """The application-for-payment block of a subcontractor pay application."""

    application_no: str | None = Field(None, description="Application number as printed.")
    period_from: date | None = Field(None, description="First day of the billing period.")
    period_to: date | None = Field(None, description="Last day of the billing period.")
    retainage_pct: Percent | None = Field(
        None, description="Retainage percentage as printed; 10 means 10%."
    )
    original_contract_sum: Money | None = Field(None, description="Line 1: original contract sum.")
    net_change_orders: Money | None = Field(None, description="Line 2: net change by change orders.")
    contract_sum_to_date: Money | None = Field(None, description="Line 3: contract sum to date.")
    total_completed_to_date: Money | None = Field(
        None, description="Line 4: total completed and stored to date."
    )
    retainage_to_date: Money | None = Field(None, description="Line 5: retainage to date.")
    total_earned_less_retainage: Money | None = Field(
        None, description="Line 6: total earned less retainage."
    )
    previous_certificates: Money | None = Field(
        None, description="Line 7: less previous certificates for payment."
    )
    current_payment_due: Money | None = Field(None, description="Line 8: current payment due.")
    lines: list[ExtractedPayAppLine] = Field(
        default_factory=list,
        description="Continuation sheet lines for this period, in printed order, excluding the "
        "total row.",
    )
    total_this_period: Money | None = Field(
        None, description="Total of work completed this period, as printed."
    )
    total_retainage_this_period: Money | None = Field(
        None, description="Total retainage this period, as printed."
    )


class ExtractedInvoice(ExtractionModel):
    """One vendor document as read by the LLM. See the module docstring.

    Filled by Task 5. Read by Tasks 6-9.
    """

    # Set by the extraction code, not by the model (not in the JSON Schema).
    source_file: SkipJsonSchema[str]
    source_sha256: SkipJsonSchema[Sha256]

    doc_type: DocType = Field(
        description="invoice: a bill for goods or services. pay_application: a subcontractor "
        "application for payment. credit_memo: a vendor credit. other: anything else (e.g. a "
        "standalone lien waiver, statement or letter).",
    )
    document_title: str | None = Field(
        None,
        description="Document title as printed, e.g. 'INVOICE', 'REVISED INVOICE', "
        "'CREDIT MEMO', 'APPLICATION FOR PAYMENT'.",
    )
    vendor: ExtractedVendor = Field(default_factory=ExtractedVendor)

    invoice_no: str | None = Field(
        None,
        description="Invoice, credit memo or application number exactly as printed, with any "
        "prefix and punctuation.",
    )
    invoice_date: date | None = Field(None, description="Document date as printed.")
    bill_to_name: str | None = Field(
        None, description="First line of the BILL TO block (the addressee), as printed."
    )
    bill_to_care_of: str | None = Field(
        None, description="The name after 'c/o' in the BILL TO block, as printed."
    )
    bill_to_attention: str | None = Field(
        None, description="The 'Attn' line of the BILL TO block, as printed."
    )
    bill_to_address: str | None = Field(
        None, description="BILL TO street address, as printed, on one line."
    )
    ship_to: str | None = Field(
        None, description="PROJECT / SHIP TO text as printed, on one line."
    )
    reference_raw: str | None = Field(
        None,
        description="Customer reference, PO, subcontract or order form field exactly as "
        "printed, e.g. 'Subcontract SC2410315-03'. null when blank or an empty fill-in line.",
    )
    terms_printed: str | None = Field(None, description="Payment terms as printed.")

    lines: list[ExtractedLine] = Field(
        default_factory=list,
        description="Invoice or credit memo line table, in printed order, excluding subtotal, "
        "tax and total rows. Empty for a pay application.",
    )
    subtotal: Money | None = Field(None, description="Subtotal as printed.")
    tax_amount: Money | None = Field(None, description="Sales tax amount as printed.")
    tax_description: str | None = Field(
        None, description="Tax label as printed, e.g. 'SC sales tax 6% + Richland local 2%'."
    )
    total: Money | None = Field(
        None,
        description="Total due or total credit as printed. Negative for a credit shown in "
        "parentheses. For a pay application, the current payment due.",
    )

    pay_app: ExtractedPayApp | None = Field(
        None, description="Application for payment details. null unless a pay application."
    )

    lien_waiver_attached: bool | None = Field(
        None,
        description="true when a lien waiver is part of this document; false when it is not "
        "(including 'to follow under separate cover').",
    )
    lien_waiver_type: str | None = Field(
        None,
        description="Lien waiver title as printed, e.g. 'Conditional waiver and release on "
        "progress payment'.",
    )
    lien_waiver_amount: Money | None = Field(
        None, description="Payment amount stated on the lien waiver."
    )
    lien_waiver_through_date: date | None = Field(
        None, description="Through date stated on the lien waiver."
    )

    payment_instruction_change: bool | None = Field(
        None,
        description="true when the document says bank, remittance or payment details have "
        "changed or asks to update them.",
    )
    payment_instruction_text: str | None = Field(
        None, description="The payment instruction change text, verbatim."
    )

    revised: bool | None = Field(
        None,
        description="true when the document is marked revised, corrected or a replacement.",
    )
    replaces_invoice_no: str | None = Field(
        None, description="Invoice number this document says it replaces, as printed."
    )
    stamps: list[str] = Field(
        default_factory=list,
        description="Stamp or watermark words as printed, e.g. 'REPRINT', 'PAST DUE', 'COPY'.",
    )
    original_invoice_ref: str | None = Field(
        None,
        description="For a credit: the original invoice number it applies to, as printed.",
    )
    original_invoice_date: date | None = Field(
        None, description="For a credit: the original invoice date, if printed."
    )
    notes: list[str] = Field(
        default_factory=list,
        description="Other printed remarks a reviewer should see, verbatim, one per item. Do "
        "not summarize or interpret.",
    )
