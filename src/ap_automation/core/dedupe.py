"""Duplicate check and the earlier documents it compares against (Task 8). No LLM.

    prior = PriorDocuments.build(reference, load_ledger(config.settings.ledger_path), config)
    for each document, in inbox order:
        dup = check_duplicate(extraction, match, prior, config, logger)
        checks = run_checks(extraction, match, ref, index, prior.for_document(invoice, match),
                            config)
        ... decide ENTERED or HELD (Task 11) ...
        prior = prior.plus_run(make_record(...))   # every document, before the next one
    append_records(ledger_path, run_records)       # Task 11, after the outputs are saved

`PriorDocuments` holds every earlier document: the bill history (all entered), the ledger
of earlier runs (ENTERED and HELD records) and the documents decided earlier in this run.
It is also the real `PriorBillings` the Task 7 checks read: entered bills only, merged
vendors mapped to the surviving vendor, and each bill counted once.

Duplicate rules (Policy §10, §11):

| Earlier document (same vendor after merges)          | Result                           |
|------------------------------------------------------|----------------------------------|
| entered, same invoice number key                     | DUP (high)                       |
| entered, same file (SHA-256), any vendor             | DUP (high)                       |
| entered, same digits (numeric core), same amount     | DUP (high)                       |
| entered, same digits, different amount               | OTHER "possible duplicate" (medium) |
| a revision's original (or its own number) entered    | DUP, both amounts, AP Manager decides |
| only held (any number of times)                      | not a duplicate; INFO "previously held in run ..." |
| other vendor with the same number; same amount with another number | not a duplicate     |

The invoice number key is upper case, without separators and generic prefixes
(rules.yaml `duplicates.invoice_number`): "INV-20417" = "20417".
"""

from __future__ import annotations

import string
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from ap_automation.config import Config, ConfigError, InvoiceNumberRules, Rules
from ap_automation.core import reference as refdata
from ap_automation.core.extract import ExtractionResult
from ap_automation.core.po_index import doc_no_key, normalize_name
from ap_automation.core.prior_billings import BillSource, PriorBill
from ap_automation.core.rules import (
    BILL_TYPES,
    CREDIT_MEMO,
    JUDGMENT,
    hold,
    info,
    mdy,
    not_applicable,
    not_checked,
    passed,
    usd,
)
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    CheckResult,
    ExtractedInvoice,
    HistoryBill,
    Ledger,
    LedgerBilling,
    LedgerRecord,
    MatchResult,
    ReferenceData,
)
from ap_automation.models.types import DataModel, DecisionStatus, DocType, Money, Sha256

LOG_STEP = "dedupe"
DUPLICATE = "duplicate"  # check name (CheckResult.check)

# Exception purpose keys (rules.yaml exception_codes keys; codes and routes are config).
K_DUPLICATE = "duplicate"
K_OTHER = "other"
EXCEPTION_KEYS_USED = (K_DUPLICATE, K_OTHER)

# DecisionStatus values.
ENTERED = "ENTERED"
HELD = "HELD"

# How a duplicate was recognized (details["basis"]).
BASIS_KEY = "invoice_key"
BASIS_FILE = "same_file"
BASIS_CORE = "numeric_core"
BASIS_REVISION = "revision"


# ---------------------------------------------------------------------------
# Invoice numbers and vendors
# ---------------------------------------------------------------------------


def _is_separator(char: str, separators: frozenset[str]) -> bool:
    return char in separators or (char.isspace() and " " in separators)


def _without_separators(text: str, separators: frozenset[str]) -> str:
    return "".join(c for c in text if not _is_separator(c, separators))


def invoice_key(text: str | None, rules: InvoiceNumberRules) -> str | None:
    """Canonical invoice number: upper case, separators removed, generic prefixes dropped
    from the start ("INV-20417" -> "20417", "PBS-604418" -> "PBS604418").

    A prefix is dropped only when a separator or a digit follows it and something is left,
    so "NOVA-12" keeps its "NO" and "INV" alone stays "INV". None when nothing is left."""
    if text is None:
        return None
    seps = frozenset(rules.separators)
    prefixes = sorted({p.upper() for p in rules.generic_prefixes}, key=len, reverse=True)
    value = text.strip().upper()
    stripped = True
    while stripped:
        stripped = False
        while value and _is_separator(value[0], seps):
            value = value[1:]
        for prefix in prefixes:
            rest = value[len(prefix):]
            if (value.startswith(prefix) and rest
                    and (_is_separator(rest[0], seps) or rest[0] in string.digits)
                    and _without_separators(rest, seps)):
                value, stripped = rest, True
                break
    return _without_separators(value, seps) or None


def numeric_core(text: str | None) -> str | None:
    """The digits of an invoice number without leading zeros ("CSS-088502" -> "88502").
    A secondary check only. None when the number has no digits."""
    if text is None:
        return None
    digits = "".join(c for c in text if c in string.digits)
    if not digits:
        return None
    return digits.lstrip("0") or "0"


def surviving_vendor(vendor_id: str | None, merged_into: Mapping[str, str]) -> str | None:
    """The vendor a retired ID was merged into (V1092 -> V1002), following chains."""
    while vendor_id is not None and vendor_id in merged_into:
        vendor_id = merged_into[vendor_id]
    return vendor_id


def check_merges(ref: ReferenceData, rules: Rules) -> None:
    """rules.yaml vendors.merged_into must agree with the vendor master: each retired ID is
    on the Vendors tab and not Active, each surviving ID is Active. Raises ConfigError."""
    problems = []
    for retired, survivor in rules.vendors.merged_into.items():
        old = refdata.vendor(ref, retired)
        if old is None:
            problems.append(f"{retired} is not on the vendor master")
        elif refdata.is_active_vendor(old, rules):
            problems.append(f"{retired} is still {old.status} on the vendor master")
        new = refdata.vendor(ref, survivor)
        if new is None or not refdata.is_active_vendor(new, rules):
            problems.append(f"{survivor} (surviving vendor of {retired}) is not an active vendor")
    if problems:
        raise ConfigError("invalid config in rules.yaml:\n" + "\n".join(
            f"  - vendors.merged_into: {p}" for p in problems))


# ---------------------------------------------------------------------------
# Earlier documents
# ---------------------------------------------------------------------------


class PriorDocument(DataModel):
    """One earlier document: a bill history row, a ledger record or a document decided
    earlier in this run. `amount` is the bill total (net of retainage; negative for a
    credit). `vendor_id` is as recorded, before the merged-vendor mapping."""

    source: BillSource
    status: DecisionStatus
    vendor_id: str | None = None
    vendor_name: str | None = None
    invoice_no: str | None = None  # as printed, or as keyed in the ERP
    invoice_key: str | None = None  # as stored (used only when invoice_no is unknown)
    doc_type: DocType | None = None  # None for bill history rows
    bill_date: date | None = None
    amount: Money | None = None
    gross_amount: Money | None = None
    retainage: Money | None = None
    billed_against: list[LedgerBilling] = []
    exception_keys: list[str] = []
    hold_codes: list[str] = []
    record_id: str | None = None  # history: e.g. AP-260917
    system: str | None = None  # history: Sage Intacct or Entrata
    run_id: str | None = None
    supdoc_id: str | None = None
    source_file: str | None = None
    source_sha256: Sha256 | None = None

    @property
    def is_credit(self) -> bool:
        return self.doc_type == CREDIT_MEMO or (self.amount is not None and self.amount < 0)


def from_history(bill: HistoryBill) -> PriorDocument:
    """A bill history row: entered in Sage Intacct or Entrata, whatever its status."""
    billed = ([LedgerBilling(doc_no=bill.reference, amount=bill.bill_total)]
              if bill.reference else [])
    return PriorDocument(
        source="history", status=ENTERED, vendor_id=bill.vendor_id, vendor_name=bill.vendor_name,
        invoice_no=bill.bill_no, bill_date=bill.bill_date, amount=bill.bill_total,
        gross_amount=bill.gross_amount, retainage=bill.retainage, billed_against=billed,
        record_id=bill.record_id, system=bill.system,
    )


def from_record(record: LedgerRecord, source: BillSource) -> PriorDocument:
    """A ledger record, from an earlier run ("ledger") or this run ("run")."""
    return PriorDocument(
        source=source, status=record.status, vendor_id=record.vendor_id,
        vendor_name=record.vendor_name, invoice_no=record.invoice_no_raw,
        invoice_key=record.invoice_key, doc_type=record.doc_type, bill_date=record.invoice_date,
        amount=record.amount, gross_amount=record.gross_amount, retainage=record.retainage,
        billed_against=record.billed_against, exception_keys=record.exception_keys,
        hold_codes=record.hold_codes, run_id=record.run_id, supdoc_id=record.supdoc_id,
        source_file=record.source_file, source_sha256=record.source_sha256,
    )


@dataclass(frozen=True)
class _Entry:
    """A PriorDocument with its comparison keys, worked out with the current rules."""

    prior: PriorDocument
    vendor: str | None  # surviving vendor ID
    key: str | None
    core: str | None
    name: str | None  # normalized printed vendor name

    @property
    def entered(self) -> bool:
        return self.prior.status == ENTERED


@dataclass(frozen=True)
class PriorDocuments:
    """Every earlier document, oldest source first (history, ledger, this run).

    Immutable: `plus_run` returns a copy. Implements the PriorBillings protocol
    (`billed_against`, `bills_against`, `bills_for`) over the entered documents."""

    entries: tuple[_Entry, ...]
    numbering: InvoiceNumberRules
    merged_into: Mapping[str, str]
    equivalents: Mapping[str, str]
    # (vendor, key) pairs left out of the billings: the document being checked (for_document)
    excluded: frozenset[tuple[str, str]] = field(default_factory=frozenset)

    @classmethod
    def build(cls, ref: ReferenceData, ledger: Ledger, config: Config) -> PriorDocuments:
        """Bill history + every ledger record. Checks vendors.merged_into first."""
        check_merges(ref, config.rules)
        empty = cls((), config.rules.duplicates.invoice_number, config.rules.vendors.merged_into,
                    config.settings.inputs.name_equivalents)
        return empty.plus([from_history(b) for b in ref.history]).plus(
            [from_record(r, "ledger") for r in ledger.records])

    # --- building ---------------------------------------------------------

    def vendor(self, vendor_id: str | None) -> str | None:
        return surviving_vendor(vendor_id, self.merged_into)

    def key(self, invoice_no: str | None) -> str | None:
        return invoice_key(invoice_no, self.numbering)

    def _entry(self, doc: PriorDocument) -> _Entry:
        key = self.key(doc.invoice_no) if doc.invoice_no is not None else doc.invoice_key
        name = normalize_name(doc.vendor_name, self.equivalents) if doc.vendor_name else None
        return _Entry(doc, self.vendor(doc.vendor_id), key, numeric_core(doc.invoice_no), name)

    def plus(self, docs: Iterable[PriorDocument]) -> PriorDocuments:
        return replace(self, entries=self.entries + tuple(self._entry(d) for d in docs))

    def plus_run(self, *records: LedgerRecord) -> PriorDocuments:
        """Add documents decided earlier in this run (entered or held)."""
        return self.plus(from_record(r, "run") for r in records)

    def for_document(
        self, invoice: ExtractedInvoice | None, match: MatchResult | None
    ) -> PriorDocuments:
        """The billings the rule checks should see for this document: without the
        document's own earlier entries (same vendor and invoice number, or the invoice a
        revision replaces). A resent document is then not counted against itself in OVERPO
        or the pay application history; it is held as DUP instead."""
        vendor = self.vendor(match.vendor_id if match else None)
        if invoice is None or vendor is None:
            return self
        keys = {self.key(invoice.invoice_no), self.key(invoice.replaces_invoice_no)} - {None}
        return replace(self, excluded=self.excluded | {(vendor, k) for k in keys if k})

    # --- PriorBillings ----------------------------------------------------

    def bills(self) -> list[PriorBill]:
        """Every entered bill, once: the first entry for a vendor and key wins (history,
        then ledger, then this run). One PriorBill per purchase document billed."""
        seen: set[tuple[str, str]] = set()
        bills: list[PriorBill] = []
        for e in self.entries:
            if not e.entered or e.vendor is None or e.key is None:
                continue
            ident = (e.vendor, e.key)
            if ident in seen or ident in self.excluded:
                continue
            seen.add(ident)
            bills.extend(_prior_bills(e))
        return bills

    def bills_against(self, doc_no: str) -> list[PriorBill]:
        return [b for b in self.bills()
                if b.doc_no is not None and doc_no_key(b.doc_no) == doc_no_key(doc_no)]

    def billed_against(self, doc_no: str) -> Decimal:
        return sum((b.amount for b in self.bills_against(doc_no)), Decimal(0))

    def bills_for(self, vendor_id: str, doc_no: str | None = None) -> list[PriorBill]:
        vendor = self.vendor(vendor_id)
        return [b for b in self.bills() if b.vendor_id == vendor and (
            doc_no is None or (b.doc_no is not None and doc_no_key(b.doc_no) == doc_no_key(doc_no)))]

    # --- lookups ----------------------------------------------------------

    def is_entered(self, vendor_id: str | None, invoice_no: str | None) -> bool:
        """True when any earlier document of this vendor (after merges) with this invoice
        number key is entered: an ENTERED record wins over any HELD one."""
        vendor, key = self.vendor(vendor_id), self.key(invoice_no)
        return vendor is not None and key is not None and any(
            e.entered and e.vendor == vendor and e.key == key for e in self.entries)


def _prior_bills(e: _Entry) -> list[PriorBill]:
    d = e.prior
    base: dict[str, Any] = dict(
        source=d.source, vendor_id=e.vendor, bill_no=d.invoice_no or e.key,
        bill_date=d.bill_date, source_file=d.source_file, record_id=d.record_id,
        run_id=d.run_id, supdoc_id=d.supdoc_id)
    if len(d.billed_against) <= 1:
        base.update(gross_amount=d.gross_amount, retainage=d.retainage)
    if not d.billed_against:
        return [PriorBill(**base, amount=d.amount)] if d.amount is not None else []
    return [PriorBill(**base, doc_no=b.doc_no, amount=b.amount) for b in d.billed_against]


# ---------------------------------------------------------------------------
# The duplicate check
# ---------------------------------------------------------------------------


def _where(d: PriorDocument) -> str:
    """Where an earlier document was entered (or held)."""
    if d.source == "history":
        return f"as {d.record_id} in {d.system}"
    if d.source == "ledger":
        return f"in run {d.run_id} from {d.supdoc_id}"
    return f"earlier in this run ({d.run_id}) from {d.supdoc_id}"


def _what(d: PriorDocument) -> str:
    parts = [d.invoice_no or d.invoice_key or "number not read"]
    if d.amount is not None:
        parts.append(usd(d.amount))
    if d.bill_date is not None:
        parts.append(f"dated {mdy(d.bill_date)}")
    return ", ".join(parts)


def _found(e: _Entry) -> dict[str, Any]:
    d = e.prior
    return {"source": d.source, "invoice_no": d.invoice_no, "amount": d.amount,
            "record_id": d.record_id, "run_id": d.run_id, "supdoc_id": d.supdoc_id}


def _codes(d: PriorDocument, rules: Rules) -> list[str]:
    if d.hold_codes:
        return d.hold_codes
    return [getattr(rules.exception_codes, k).code if k in type(rules.exception_codes).model_fields
            else k for k in d.exception_keys]


def _held_text(held: Sequence[_Entry], rules: Rules) -> str:
    """'previously held in run R1 for NOPO and in run R2 for NOPO, OTHER' ('' if never)."""
    by_run: dict[tuple[str, str | None], list[str]] = {}
    for e in held:
        codes = by_run.setdefault((e.prior.source, e.prior.run_id), [])
        codes.extend(c for c in _codes(e.prior, rules) if c not in codes)
    parts = [(f"in run {run_id}" if source == "ledger" else f"earlier in this run ({run_id})")
             + f" for {', '.join(codes)}" for (source, run_id), codes in by_run.items()]
    return f"previously held {' and '.join(parts)}" if parts else ""


@dataclass(frozen=True)
class _Doc:
    """The document being checked, with its keys."""

    invoice: ExtractedInvoice
    sha256: str
    vendor: str | None
    name: str | None
    key: str | None
    core: str | None
    revised: bool
    original_key: str | None
    original_core: str | None

    @property
    def keys(self) -> set[str]:
        return {k for k in (self.key, self.original_key) if k}

    @property
    def cores(self) -> set[str]:
        return {c for c in (self.core, self.original_core) if c}

    @property
    def is_credit(self) -> bool:
        total = self.invoice.total
        return self.invoice.doc_type == CREDIT_MEMO or (total is not None and total < 0)

    def details(self) -> dict[str, Any]:
        return {"vendor_id": self.vendor, "invoice_key": self.key, "numeric_core": self.core,
                "revised": self.revised, "original_key": self.original_key}


def _same_document(e: _Entry, doc: _Doc) -> bool:
    """For the 'previously held' note: same file, or same vendor (or, when either vendor is
    unknown, the same printed name) and the same invoice number key."""
    if e.prior.source_sha256 is not None and e.prior.source_sha256 == doc.sha256:
        return True
    if e.key is None or e.key not in doc.keys:
        return False
    if doc.vendor is not None and e.vendor is not None:
        return e.vendor == doc.vendor
    return doc.name is not None and e.name == doc.name


def _key_duplicate(doc: _Doc, e: _Entry) -> CheckResult:
    inv, d = doc.invoice, e.prior
    same_file = d.source_sha256 == doc.sha256
    file_note = f"; same file as {d.source_file}" if same_file and d.source_file else ""
    numbers = dict(basis=BASIS_REVISION if doc.revised else BASIS_KEY, found=_found(e),
                   this_amount=inv.total, **doc.details())
    if doc.revised:
        amounts = ""
        if inv.total is not None and d.amount is not None and inv.total != d.amount:
            amounts = (f"; revised amount {usd(inv.total)}, amount entered {usd(d.amount)} "
                       f"(difference {usd(inv.total - d.amount)})")
        return hold(DUPLICATE, K_DUPLICATE,
                    f"revised invoice {inv.invoice_no} from {doc.vendor} is a revision of an "
                    f"invoice already entered {_where(d)} ({_what(d)}); AP Manager to decide "
                    f"whether an adjustment is needed{amounts}{file_note} (Policy §10)", **numbers)
    same = "" if d.invoice_no == inv.invoice_no else f" (same invoice number as {d.invoice_no})"
    return hold(DUPLICATE, K_DUPLICATE,
                f"duplicate: {doc.vendor} invoice {inv.invoice_no}{same} was already entered "
                f"{_where(d)} ({_what(d)}){file_note} (Policy §10)", **numbers)


def _file_duplicate(doc: _Doc, e: _Entry) -> CheckResult:
    d = e.prior
    return hold(DUPLICATE, K_DUPLICATE,
                f"duplicate: the same file as {d.source_file} ({_what(d)}), already entered "
                f"{_where(d)} (Policy §10)",
                basis=BASIS_FILE, found=_found(e), this_amount=doc.invoice.total, **doc.details())


def _core_result(doc: _Doc, hits: Sequence[_Entry]) -> CheckResult:
    inv = doc.invoice
    same_amount = [e for e in hits if inv.total is not None and e.prior.amount == inv.total]
    e = (same_amount or list(hits))[0]
    d = e.prior
    numbers = dict(basis=BASIS_CORE, found=_found(e), this_amount=inv.total, **doc.details())
    if same_amount and not doc.revised:
        return hold(DUPLICATE, K_DUPLICATE,
                    f"duplicate: {doc.vendor} invoice {inv.invoice_no} has the same number "
                    f"({doc.core}) and amount ({usd(d.amount)}) as {d.invoice_no}, already "
                    f"entered {_where(d)} ({_what(d)}) (Policy §10)", **numbers)
    label = f"possible duplicate of {d.invoice_no}"
    this = usd(inv.total) if inv.total is not None else "not read"
    why = ("a revised invoice" if doc.revised else "the amount differs")
    return hold(DUPLICATE, K_OTHER,
                f"{label}: {doc.vendor} invoice {inv.invoice_no} has the same number digits "
                f"({e.core}) as {d.invoice_no}, already entered {_where(d)} ({_what(d)}), but "
                f"{why} ({this} against {usd(d.amount) if d.amount is not None else 'unknown'}); "
                f"AP Manager to confirm whether it is the same bill (Policy §10)",
                **numbers, **{JUDGMENT: label})


def _describe(extraction: ExtractionResult, match: MatchResult | None,
              prior: PriorDocuments) -> _Doc | None:
    inv = extraction.invoice
    if inv is None:
        return None
    revised = inv.revised is True or inv.replaces_invoice_no is not None
    name = normalize_name(inv.vendor.name, prior.equivalents) if inv.vendor.name else None
    return _Doc(
        invoice=inv, sha256=extraction.source_sha256,
        vendor=prior.vendor(match.vendor_id if match else None), name=name,
        key=prior.key(inv.invoice_no), core=numeric_core(inv.invoice_no), revised=revised,
        original_key=prior.key(inv.replaces_invoice_no) if revised else None,
        original_core=numeric_core(inv.replaces_invoice_no) if revised else None,
    )


def _check(doc: _Doc | None, prior: PriorDocuments, rules: Rules) -> CheckResult:
    if doc is None:
        return not_checked(DUPLICATE, "no invoice was read")
    inv = doc.invoice
    if inv.doc_type not in BILL_TYPES:
        return not_applicable(DUPLICATE, "not a bill, pay application or credit memo")
    entered = [e for e in prior.entries if e.entered]

    # 1. Same vendor and invoice number key (or the invoice a revision replaces).
    if doc.vendor is not None:
        hits = [e for e in entered if e.vendor == doc.vendor and e.key in doc.keys]
        if hits:
            same_file = [e for e in hits if e.prior.source_sha256 == doc.sha256]
            return _key_duplicate(doc, (same_file or hits)[0])
    # 2. The same file was entered before (whatever vendor or number it was read with).
    same_file = [e for e in entered if e.prior.source_sha256 == doc.sha256]
    if same_file:
        return _file_duplicate(doc, same_file[0])

    held = [e for e in prior.entries if not e.entered and _same_document(e, doc)]
    held_note = _held_text(held, rules)
    if doc.vendor is None or doc.key is None:
        missing = "vendor not identified" if doc.vendor is None else "invoice number not read"
        if held_note:
            return info(DUPLICATE, f"not checked for duplicates ({missing}); {held_note} "
                                   f"(Policy §11)", **doc.details())
        return not_checked(DUPLICATE, missing)

    # 3. Same digits, different key: a duplicate only with the same amount.
    core_hits = [e for e in entered if e.vendor == doc.vendor and e.core is not None
                 and e.core in doc.cores and e.key not in doc.keys
                 and e.prior.is_credit == doc.is_credit]
    if core_hits:
        result = _core_result(doc, core_hits)
        if held_note and result.exception_key == K_OTHER:
            result = result.model_copy(update={"reason": f"{result.reason}; {held_note}"})
        return result

    # 4. Not a duplicate. Held before: checked again, with a note.
    original = (f" replaces {inv.replaces_invoice_no}, which" if inv.replaces_invoice_no
                else ", whose original")
    if held_note:
        lead = (f"revised invoice {inv.invoice_no}{original} was never entered, so it is not "
                f"a duplicate: " if doc.revised else
                f"not a duplicate: {inv.invoice_no} was never entered; ")
        return info(DUPLICATE, f"{lead}{held_note}; checked again as a new document "
                               f"(Policy §10, §11)", basis="previously_held",
                    held=[_found(e) for e in held], **doc.details())
    if doc.revised:
        return passed(DUPLICATE, f"revised invoice {inv.invoice_no}{original} was never "
                                 f"entered, so it is checked as a new bill (Policy §10)",
                      **doc.details())
    return passed(DUPLICATE, f"no earlier bill from {doc.vendor} with invoice number "
                             f"{inv.invoice_no} (key {doc.key})", **doc.details())


def check_duplicate(
    extraction: ExtractionResult,
    match: MatchResult | None,
    prior: PriorDocuments,
    config: Config,
    logger: ExecutionLogger | None = None,
) -> CheckResult:
    """The duplicate check for one document (Policy §10, §11). With a logger, one
    execution-log event (step `dedupe`) with the result and the key used."""
    doc = _describe(extraction, match, prior)
    result = _check(doc, prior, config.rules)
    if logger is not None:
        logger.log_event(extraction.source_file, LOG_STEP, "OK" if result.passed else "WARN", {
            "invoice_key": doc.key if doc else None,
            "numeric_core": doc.core if doc else None,
            "vendor_id": doc.vendor if doc else None,
            "result": result.model_dump(mode="json"),
        })
    return result
