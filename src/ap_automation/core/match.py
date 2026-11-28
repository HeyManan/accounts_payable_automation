"""Matching (Task 6): tie an extracted invoice to the vendor master, the PO index and the
master data. Deterministic Python, no LLM.

    result = match_invoice(invoice, reference, po_index, config, logger)   # -> MatchResult

What it works out, in order:

1. Reference. Purchase document numbers are pulled out of `reference_raw` with the
   settings.yaml `matching.reference.purchase_doc_patterns` and looked up in the PO index
   (`get_purchase_doc`). Only an active entry is used, and only through
   `usable_purchase_doc`. An inactive entry is an issue with its `inactive_reason`; an
   unknown number is an issue. A reference with no purchase document number (an order form)
   is kept as its number and is an issue only if the category needs a purchase document.
2. Vendor. With a purchase document, its vendor ID is the main signal and the printed name
   must agree with it. Without one, the printed name is matched against the vendor master:
   equal after normalizing (case, punctuation, `inputs.name_equivalents`, legal suffixes),
   then fuzzy (rapidfuzz) with a threshold and a margin over the next vendor. An inactive
   vendor is never chosen.
3. Project and category. The project comes only from the purchase document, never from the
   printed ship-to or bill-to. The category comes from the project status (rules.yaml
   `categories`). With no purchase document the document is corporate only if the vendor
   master marks the vendor as corporate (`categories.corporate.vendor_fields`).
4. Bill-to. Valid when the bill-to name or its "c/o" name is a Hillpointe legal entity on the
   Entities tab. A valid bill-to that differs from the posting entity is recorded as
   `bill_to_corrected_from` (an INFO note for Task 7, ASSUMPTIONS #8).
5. Lines. Each invoice line (pay application line for a pay app) is tied to a purchase
   document line by word overlap; a one-line document takes every line. A pay application
   line that names a change order is linked to it in the subcontract's change order log.
6. Likely purchase document. Only without a usable reference: the vendor's active purchase
   documents are scored (unit rate, project text, cost code fit) and a clear winner is
   suggested for the exception log. It is never used for the project, lines or coding.

Problems are reported as `MatchIssue`s (a kind from `MatchIssueKind` and a plain-English
message). Matching assigns no exception codes or routes: that is the rules step (Task 7).
Nothing is guessed: a value that cannot be determined is None with an issue saying why.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from rapidfuzz import fuzz

from ap_automation.config import Config, FuzzyChoice, MatchingSettings
from ap_automation.core import reference as refdata
from ap_automation.core.po_index import (
    active_purchase_docs,
    doc_no_key,
    get_purchase_doc,
    normalize_name,
    usable_purchase_doc,
)
from ap_automation.log import ExecutionLogger
from ap_automation.models import (
    ExtractedInvoice,
    LineMatch,
    MatchIssue,
    MatchIssueKind,
    MatchResult,
    PurchaseDoc,
    PurchaseDocIndex,
    PurchaseDocLine,
    ReferenceData,
    Vendor,
    VendorMatchMethod,
)

LOG_STEP = "matching"

_SCORE_QUANTUM = Decimal("0.1")
_HUNDRED = Decimal(100)


def _issue(kind: MatchIssueKind, message: str) -> MatchIssue:
    return MatchIssue(kind=kind, message=message)


def _score(value: float | Decimal) -> Decimal:
    """A 0-100 score as an exact Decimal with one decimal (rapidfuzz returns floats)."""
    return Decimal(str(value)).quantize(_SCORE_QUANTUM)


def _quote(text: str | None) -> str:
    return "(none)" if text is None else repr(text)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def name_key(name: str, settings: MatchingSettings, equivalents: dict[str, str]) -> str:
    """Comparison key for a vendor or entity name: normalize_name (case, punctuation,
    equivalents such as & = and), then legal suffixes dropped from the end
    ("Hillpointe, LLC" -> "hillpointe"). A name that is only a suffix keeps it."""
    words = normalize_name(name, equivalents).split()
    suffixes = [normalize_name(s, equivalents).split() for s in settings.legal_suffixes]
    suffixes = sorted((s for s in suffixes if s), key=len, reverse=True)
    stripped = True
    while stripped:
        stripped = False
        for suffix in suffixes:
            n = len(suffix)
            if len(words) > n and words[-n:] == suffix:
                words = words[:-n]
                stripped = True
                break
    return " ".join(words)


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


# ---------------------------------------------------------------------------
# 1. Reference
# ---------------------------------------------------------------------------


def purchase_doc_numbers(raw: str, settings: MatchingSettings) -> list[str]:
    """Purchase document numbers in a printed reference, spaces removed, in order, unique
    (case ignored). "Subcontract SC2410315-03" -> ["SC2410315-03"]."""
    found: dict[str, str] = {}
    for pattern in settings.reference.purchase_doc_patterns:
        for match in re.finditer(pattern, raw, re.IGNORECASE):
            number = "".join(match["doc_no"].split())
            found.setdefault(doc_no_key(number), number)
    return list(found.values())


def reference_number(raw: str, settings: MatchingSettings) -> str:
    """The number of a reference that is not a purchase document: the first word with a
    digit ("Order Form OF-2024-0332" -> "OF-2024-0332"), else the whole text."""
    match = re.search(settings.reference.number_pattern, raw, re.IGNORECASE)
    return match["doc_no"] if match else " ".join(raw.split())


@dataclass(frozen=True)
class ReferenceMatch:
    reference_no: str | None
    purchase_doc: PurchaseDoc | None   # the usable (active) purchase document
    is_purchase_doc_number: bool       # the reference names a purchase document number
    issues: tuple[MatchIssue, ...] = ()


def match_reference(
    raw: str | None, index: PurchaseDocIndex, settings: MatchingSettings
) -> ReferenceMatch:
    if raw is None:
        return ReferenceMatch(None, None, False, (_issue(
            "no_reference",
            "the document prints no PO, subcontract, service agreement or other reference",
        ),))
    numbers = purchase_doc_numbers(raw, settings)
    if not numbers:
        return ReferenceMatch(reference_number(raw, settings), None, False)
    if len(numbers) > 1:
        return ReferenceMatch(" ".join(raw.split()), None, True, (_issue(
            "reference_ambiguous",
            f"reference {raw!r} names more than one purchase document "
            f"({', '.join(numbers)}); none is chosen",
        ),))
    number = numbers[0]
    entry = get_purchase_doc(index, number)
    if entry is None:
        return ReferenceMatch(number, None, True, (_issue(
            "reference_not_found",
            f"reference {raw!r} names {number}, which is not in the PO index (no PO, "
            f"subcontract or service agreement file with that number)",
        ),))
    if not entry.active:
        return ReferenceMatch(number, None, True, (_issue(
            "reference_inactive",
            f"reference {raw!r} names {number}, which is inactive in the PO index "
            f"({entry.source_file}): {entry.inactive_reason}",
        ),))
    doc = usable_purchase_doc(entry)
    return ReferenceMatch(doc.doc_no, doc, True)


# ---------------------------------------------------------------------------
# 2. Vendor
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VendorMatch:
    vendor_id: str | None
    method: VendorMatchMethod
    score: Decimal | None = None
    note: str | None = None
    issues: tuple[MatchIssue, ...] = ()


@dataclass(frozen=True)
class _Candidate:
    vendor: Vendor
    active: bool
    score: Decimal
    exact: bool  # equal after normalizing


def _label(c: _Candidate) -> str:
    state = "" if c.active else f", {c.vendor.status}"
    return f"{c.vendor.vendor_id} {c.vendor.name!r} ({c.score}{state})"


def _inactive_note(v: Vendor) -> str:
    return f" (note: {v.notes!r})" if v.notes else ""


def score_vendors(name: str, ref: ReferenceData, config: Config) -> list[_Candidate]:
    """Every vendor (active or not) scored against the printed name, best first."""
    m = config.settings.matching
    eq = config.settings.inputs.name_equivalents
    key = name_key(name, m, eq)
    out = []
    for v in refdata.all_vendors(ref).values():
        other = name_key(v.name, m, eq)
        exact = key == other
        score = _HUNDRED if exact else _score(fuzz.token_sort_ratio(key, other))
        out.append(_Candidate(v, refdata.is_active_vendor(v, config.rules), score, exact))
    return sorted(out, key=lambda c: (c.exact, c.score, c.active), reverse=True)


def _contenders(cands: Sequence[_Candidate], choice: FuzzyChoice) -> list[_Candidate]:
    """Candidates at or above the threshold and within the margin of the best."""
    if not cands or cands[0].score < choice.threshold:
        return []
    best = cands[0].score
    return [c for c in cands if c.score >= choice.threshold and best - c.score < choice.margin]


def match_vendor_by_name(name: str | None, ref: ReferenceData, config: Config) -> VendorMatch:
    """The active vendor whose name matches the printed name, or None with an issue."""
    if name is None:
        return VendorMatch(None, "none", issues=(_issue(
            "vendor_not_found", "no vendor name was read from the document"),))
    choice = config.settings.matching.vendor_name
    cands = score_vendors(name, ref, config)
    closest_active = next((c for c in cands if c.active), None)
    closest = (
        f"; closest active vendor: {_label(closest_active)}" if closest_active else ""
    )

    exact = [c for c in cands if c.exact]
    if exact:
        active = [c for c in exact if c.active]
        if len(active) > 1:
            return VendorMatch(None, "none", issues=(_issue(
                "vendor_ambiguous",
                f"vendor {name!r} matches several active vendors exactly: "
                f"{', '.join(_label(c) for c in active)}",
            ),))
        if not active:
            (only,) = exact[:1]
            return VendorMatch(None, "none", issues=(_issue(
                "vendor_inactive",
                f"vendor {name!r} matches only {only.vendor.vendor_id} "
                f"{only.vendor.name!r}, which is {only.vendor.status} in the vendor master"
                f"{_inactive_note(only.vendor)}; inactive vendors are never used{closest}",
            ),))
        chosen = active[0]
        same_text = _plain(name) == _plain(chosen.vendor.name)
        others = [c for c in exact if not c.active]
        note = (
            f"inactive record {', '.join(c.vendor.vendor_id for c in others)} has the same "
            f"name and is not used" if others else None
        )
        return VendorMatch(chosen.vendor.vendor_id,
                           "exact_name" if same_text else "normalized_name",
                           chosen.score, note)

    top = _contenders(cands, choice)
    if not top:
        return VendorMatch(None, "none", issues=(_issue(
            "vendor_not_found",
            f"vendor {name!r} is not in the vendor master (no name scores "
            f"{choice.threshold} or more){closest}",
        ),))
    if len(top) > 1:
        return VendorMatch(None, "none", issues=(_issue(
            "vendor_ambiguous",
            f"vendor {name!r} matches several vendors within {choice.margin} points: "
            f"{', '.join(_label(c) for c in top)}",
        ),))
    (chosen,) = top
    if not chosen.active:
        return VendorMatch(None, "none", issues=(_issue(
            "vendor_inactive",
            f"vendor {name!r} is closest to {_label(chosen)}, which is inactive in the vendor "
            f"master{_inactive_note(chosen.vendor)}; inactive vendors are never used{closest}",
        ),))
    return VendorMatch(chosen.vendor.vendor_id, "fuzzy", chosen.score,
                       f"printed {name!r} ~ {chosen.vendor.name!r}")


def confirm_vendor(
    name: str | None, doc: PurchaseDoc, ref: ReferenceData, config: Config
) -> VendorMatch:
    """The purchase document's vendor, checked against the printed name."""
    vid = doc.vendor_id
    master = refdata.vendor(ref, vid) if vid else None
    if master is None or not refdata.is_active_vendor(master, config.rules):
        # The PO index only keeps documents with an active vendor; this guards a stale index.
        state = "not in the vendor master" if master is None else master.status
        return VendorMatch(None, "none", issues=(_issue(
            "vendor_not_found", f"{doc.doc_no} names vendor {vid}, which is {state}"),))
    if name is None:
        return VendorMatch(vid, "purchase_doc", note=f"vendor from {doc.doc_no}", issues=(
            _issue("vendor_unconfirmed",
                   f"no vendor name was read, so {doc.doc_no}'s vendor {vid} "
                   f"{master.name!r} cannot be confirmed"),))
    m = config.settings.matching
    eq = config.settings.inputs.name_equivalents
    key, master_key = name_key(name, m, eq), name_key(master.name, m, eq)
    if key == master_key:
        return VendorMatch(vid, "purchase_doc", _HUNDRED, f"vendor from {doc.doc_no}; name agrees")
    score = _score(fuzz.token_sort_ratio(key, master_key))
    free = match_vendor_by_name(name, ref, config)
    if free.vendor_id is not None and free.vendor_id != vid:
        return VendorMatch(vid, "purchase_doc", score, f"vendor from {doc.doc_no}", (_issue(
            "vendor_mismatch",
            f"{doc.doc_no} is for vendor {vid} {master.name!r}, but the document is from "
            f"{name!r}, which matches {free.vendor_id} "
            f"{refdata.vendor(ref, free.vendor_id).name!r} (score {free.score})",  # type: ignore[union-attr]
        ),))
    if free.vendor_id == vid or score >= m.vendor_name.threshold:
        return VendorMatch(vid, "purchase_doc", score,
                           f"vendor from {doc.doc_no}; printed {name!r} ~ {master.name!r}")
    return VendorMatch(vid, "purchase_doc", score, f"vendor from {doc.doc_no}", (_issue(
        "vendor_unconfirmed",
        f"{doc.doc_no} is for vendor {vid} {master.name!r}, but the document is from "
        f"{name!r} (name score {score}, needs {m.vendor_name.threshold})",
    ),))


# ---------------------------------------------------------------------------
# 3. Project, category, system, entity, department
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Placement:
    project_id: str | None = None
    category: str | None = None
    system: str | None = None
    entity: str | None = None
    department: str | None = None
    issues: tuple[MatchIssue, ...] = ()


def vendor_category(v: Vendor, config: Config) -> str | None:
    """The category whose `vendor_fields` are all filled for this vendor (corporate)."""
    cats = config.rules.categories
    for name in type(cats).model_fields:
        fields = getattr(cats, name).vendor_fields
        if fields and all(getattr(v, f) is not None for f in fields):
            return name
    return None


def place_document(
    doc: PurchaseDoc | None,
    vendor_id: str | None,
    ref: ReferenceData,
    config: Config,
    ship_to: str | None = None,
) -> Placement:
    cats = config.rules.categories
    projects_tab = config.settings.inputs.master_data.sheets.projects
    if doc is not None:
        project = refdata.project(ref, doc.project_id) if doc.project_id else None
        if project is None:
            return Placement(doc.project_id, issues=(_issue(
                "project_unconfirmed",
                f"{doc.doc_no} names project {doc.project_id}, which is not on the "
                f"{projects_tab} tab"),))
        conflict = refdata.project_system_conflict(ref, cats, project.project_id)
        if conflict is not None:
            return Placement(project.project_id, issues=(_issue(
                "project_system_conflict", conflict),))
        name = refdata.category_for_status(cats, project.status)
        rule = getattr(cats, name)  # type: ignore[arg-type]  # no conflict: status maps
        return Placement(project.project_id, name, rule.system,
                         rule.entity or project.owner_entity, rule.department)

    if vendor_id is None:
        return Placement(issues=(_issue(
            "project_unconfirmed",
            "no purchase document identifies the project and the vendor is not identified, "
            "so the category cannot be determined"),))
    v = refdata.vendor(ref, vendor_id)
    name = vendor_category(v, config) if v is not None else None
    if v is None or name is None:
        headers = config.settings.inputs.master_data.columns.vendors.headers()
        fields = [headers.get(f, f) for n in type(cats).model_fields
                  for f in getattr(cats, n).vendor_fields or []]
        shown = f" {ship_to!r}" if ship_to else ""
        return Placement(issues=(_issue(
            "project_unconfirmed",
            f"no purchase document identifies the project, and vendor {vendor_id} is not "
            f"marked corporate in the vendor master ({', '.join(fields)} not all filled); "
            f"the printed ship-to{shown} and bill-to are not used to pick a project"),))
    rule = getattr(cats, name)
    return Placement(None, name, rule.system, rule.entity, rule.department or v.owner_dept)


def requires_purchase_doc(category: str | None, config: Config) -> bool:
    """True when the category needs a purchase document, or is unknown."""
    if category is None:
        return True
    return getattr(config.rules.categories, category).requires_purchase_doc


# ---------------------------------------------------------------------------
# 4. Bill-to
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BillTo:
    entity_id: str | None = None
    valid: bool | None = None
    corrected_from: str | None = None
    issues: tuple[MatchIssue, ...] = ()


def bill_to_names(inv: ExtractedInvoice, settings: MatchingSettings) -> list[str]:
    """The bill-to name and its c/o name, also split at a c/o marker inside the text."""
    markers = "|".join(re.escape(m) for m in settings.care_of_markers)
    names: list[str] = []
    for text in (inv.bill_to_name, inv.bill_to_care_of):
        if text is None:
            continue
        for part in re.split(rf"\s*(?:{markers})\s*", text, flags=re.IGNORECASE):
            if part.strip() and part.strip() not in names:
                names.append(part.strip())
    return names


def match_bill_to(
    inv: ExtractedInvoice, ref: ReferenceData, config: Config, posting_entity: str | None
) -> BillTo:
    m = config.settings.matching
    eq = config.settings.inputs.name_equivalents
    entities_tab = config.settings.inputs.master_data.sheets.entities
    names = bill_to_names(inv, m)
    if not names:
        return BillTo(issues=(_issue("bill_to_missing", "no bill-to name was read"),))
    by_key: dict[str, list[str]] = {}
    for e in ref.entities.values():
        by_key.setdefault(name_key(e.legal_name, m, eq), []).append(e.entity_id)
    for name in names:
        ids = by_key.get(name_key(name, m, eq), [])
        if len(ids) == 1:
            entity_id = ids[0]
            corrected = (
                entity_id if posting_entity is not None and entity_id != posting_entity else None
            )
            return BillTo(entity_id, True, corrected)
    printed = " c/o ".join(names) if len(names) > 1 else names[0]
    return BillTo(valid=False, issues=(_issue(
        "bill_to_invalid",
        f"bill-to {printed!r} is not a Hillpointe legal entity on the {entities_tab} tab"),))


# ---------------------------------------------------------------------------
# 5. Invoice line -> purchase document line
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DocLine:
    """One line of the document as matching sees it (invoice line or pay app line)."""

    no: int
    description: str | None
    change_order_ref: str | None = None


def document_lines(inv: ExtractedInvoice) -> list[DocLine]:
    """Pay application lines for a pay application, else the invoice / credit lines."""
    if inv.doc_type == "pay_application" and inv.pay_app is not None:
        return [DocLine(i, ln.description, ln.change_order_ref)
                for i, ln in enumerate(inv.pay_app.lines, start=1)]
    return [DocLine(i, ln.description) for i, ln in enumerate(inv.lines, start=1)]


def content_words(text: str | None, config: Config) -> list[str]:
    """Normalized words that can identify a line: no stopwords, no short words, no words
    with digits (dates, unit numbers, sizes)."""
    if not text:
        return []
    s = config.settings.matching.invoice_lines
    stop = {w.casefold() for w in s.stopwords}
    words = normalize_name(text, config.settings.inputs.name_equivalents).split()
    keep = (w for w in words
            if len(w) >= s.min_word_length and w not in stop and not any(c.isdigit() for c in w))
    return list(dict.fromkeys(keep))


def _same_word(a: str, b: str, similarity: int) -> bool:
    return a == b or fuzz.ratio(a, b) >= similarity


@dataclass(frozen=True)
class LineScores:
    scores: list[Decimal]            # one per purchase document line, 0-100
    matched: list[list[str]]         # the distinguishing invoice words found on each line


def score_lines(text: str | None, doc_lines: Sequence[PurchaseDocLine], config: Config) -> LineScores:
    """Score one invoice line against each purchase document line.

    Each content word of the invoice line that appears on at least one document line
    weighs (n - lines with the word) / (n - 1): 1 on a single line, 0 on every line, so
    only words that tell the lines apart count. Words on no line carry no evidence and are
    left out. Score = 100 x weight found on that line / total weight.
    """
    sim = config.settings.matching.invoice_lines.word_similarity
    n = len(doc_lines)
    line_words = [content_words(ln.description, config) for ln in doc_lines]
    total = Decimal(0)
    weight_on = [Decimal(0)] * n
    matched: list[list[str]] = [[] for _ in range(n)]
    for word in content_words(text, config):
        hits = [j for j, words in enumerate(line_words)
                if any(_same_word(word, w, sim) for w in words)]
        if not hits or n < 2:
            continue
        weight = Decimal(n - len(hits)) / Decimal(n - 1)
        total += weight
        for j in hits:
            weight_on[j] += weight
            if weight > 0:
                matched[j].append(word)
    if total == 0:
        return LineScores([Decimal(0)] * n, matched)
    return LineScores([_score(_HUNDRED * w / total) for w in weight_on], matched)


def _pick(scores: Sequence[Decimal], choice: FuzzyChoice) -> int | None:
    """Index of the best score if it is above the threshold and clearly ahead."""
    order = sorted(range(len(scores)), key=lambda j: scores[j], reverse=True)
    best = scores[order[0]]
    second = scores[order[1]] if len(order) > 1 else Decimal(0)
    if best >= choice.threshold and best - second >= choice.margin:
        return order[0]
    return None


def change_order_number(text: str | None, config: Config) -> int | None:
    if not text:
        return None
    match = re.search(config.settings.matching.change_order_pattern, text, re.IGNORECASE)
    return int(match["number"]) if match else None


def _map_line(
    line: DocLine, doc: PurchaseDoc, config: Config
) -> tuple[LineMatch, MatchIssue | None]:
    choice = config.settings.matching.invoice_lines
    desc = _quote(line.description)
    if not doc.lines:
        return LineMatch(
            doc_line_no=line.no,
            basis=f"{doc.doc_no} lists no fee components: the whole invoice bills the agreement",
        ), None
    if len(doc.lines) == 1:
        (only,) = doc.lines
        return LineMatch(
            doc_line_no=line.no, purchase_doc_line_no=only.line_no, cost_code=only.cost_code,
            cost_type=only.cost_type, basis=f"{doc.doc_no} has one line",
        ), None
    result = score_lines(line.description, doc.lines, config)
    j = _pick(result.scores, choice)
    shown = ", ".join(
        f"line {ln.line_no} {s}" for ln, s in zip(doc.lines, result.scores)
    )
    if j is None:
        why = (f"invoice line {line.no} {desc} cannot be tied to one line of {doc.doc_no} "
               f"(scores: {shown}; needs {choice.threshold} and {choice.margin} ahead)")
        return LineMatch(doc_line_no=line.no, basis=why), _issue("line_unmapped", why)
    target = doc.lines[j]
    return LineMatch(
        doc_line_no=line.no, purchase_doc_line_no=target.line_no, cost_code=target.cost_code,
        cost_type=target.cost_type,
        basis=f"words {', '.join(result.matched[j])} match {doc.doc_no} line {target.line_no} "
              f"{_quote(target.description)} (scores: {shown})",
    ), None


def _link_change_order(
    line: DocLine, match: LineMatch, doc: PurchaseDoc, config: Config
) -> tuple[LineMatch, MatchIssue | None]:
    """Link a pay application line that names a change order to the subcontract's log."""
    text = line.change_order_ref or line.description
    number = change_order_number(text, config)
    if number is None:
        return match, None
    for co in doc.change_orders:
        if change_order_number(co.co_id, config) == number:
            return match.model_copy(update={
                "change_order_id": co.co_id,
                "basis": f"{match.basis}; bills {co.co_id} {_quote(co.description)} "
                         f"({co.status}) in the change order log",
            }), None
    log = ", ".join(co.co_id for co in doc.change_orders) or "empty"
    return match, _issue(
        "change_order_not_in_log",
        f"pay application line {line.no} {_quote(line.description)} bills {text!r} "
        f"(change order {number}), which is not in the change order log of {doc.doc_no} "
        f"(log: {log})",
    )


def match_lines(
    inv: ExtractedInvoice, doc: PurchaseDoc | None, config: Config
) -> tuple[list[LineMatch], list[MatchIssue]]:
    if doc is None:
        return [], []
    is_pay_app = inv.doc_type == "pay_application"
    matches: list[LineMatch] = []
    issues: list[MatchIssue] = []
    for line in document_lines(inv):
        match, problem = _map_line(line, doc, config)
        co_problem = None
        if is_pay_app:
            match, co_problem = _link_change_order(line, match, doc, config)
        matches.append(match)
        issues += [p for p in (problem, co_problem) if p is not None]
    return matches, issues


# ---------------------------------------------------------------------------
# 6. Likely purchase document (exception log hint only)
# ---------------------------------------------------------------------------


@dataclass
class _Suggestion:
    purchase_doc: PurchaseDoc
    score: int = 0
    reasons: list[str] = field(default_factory=list)


def _rate_reason(inv: ExtractedInvoice, doc: PurchaseDoc, config: Config) -> str | None:
    sim = config.settings.matching.invoice_lines.word_similarity
    for line in inv.lines:
        if line.rate is None:
            continue
        for po_line in doc.lines:
            if po_line.unit_rate is None or po_line.unit_rate != line.rate:
                continue
            if line.unit and po_line.unit and not _same_word(
                line.unit.casefold(), po_line.unit.casefold(), sim
            ):
                continue
            per = f" per {line.unit}" if line.unit else ""
            return (f"invoice rate {line.rate}{per} equals line {po_line.line_no} pricing "
                    f"{_quote(po_line.pricing)}")
    return None


def _project_reason(
    inv: ExtractedInvoice, doc: PurchaseDoc, ref: ReferenceData, config: Config
) -> str | None:
    project = refdata.project(ref, doc.project_id) if doc.project_id else None
    if project is None:
        return None
    eq = config.settings.inputs.name_equivalents
    for label, text in (("ship-to", inv.ship_to), ("bill-to address", inv.bill_to_address)):
        if not text:
            continue
        words = f" {normalize_name(text, eq)} "
        for needle in (project.name, project.project_id):
            if f" {normalize_name(needle, eq)} " in words:
                return f"{label} {text!r} names project {project.project_id} {project.name!r}"
    return None


def _cost_code_reason(
    inv: ExtractedInvoice, doc: PurchaseDoc, ref: ReferenceData, config: Config
) -> str | None:
    threshold = config.settings.matching.likely_purchase_doc.description_threshold
    eq = config.settings.inputs.name_equivalents
    for line in document_lines(inv):  # pay application lines for a pay application
        if not line.description:
            continue
        text = normalize_name(line.description, eq)
        for po_line in doc.lines:
            cc = ref.cost_codes.get(po_line.cost_code) if po_line.cost_code else None
            targets = [po_line.description, cc.description if cc else None]
            for target in targets:
                if target and fuzz.token_set_ratio(text, normalize_name(target, eq)) >= threshold:
                    code = f" (cost code {po_line.cost_code})" if po_line.cost_code else ""
                    return (f"line {line.description!r} fits line {po_line.line_no} "
                            f"{target!r}{code}")
    return None


def suggest_purchase_doc(
    inv: ExtractedInvoice, vendor_id: str, index: PurchaseDocIndex, ref: ReferenceData,
    config: Config,
) -> tuple[str | None, str | None]:
    """(doc_no, reason) of the vendor's active purchase document that clearly fits best."""
    s = config.settings.matching.likely_purchase_doc
    candidates = []
    for doc in active_purchase_docs(index):
        if doc.vendor_id != vendor_id:
            continue
        sug = _Suggestion(doc)
        for weight, reason in (
            (s.weights.unit_rate, _rate_reason(inv, doc, config)),
            (s.weights.project_text, _project_reason(inv, doc, ref, config)),
            (s.weights.cost_code_fit, _cost_code_reason(inv, doc, ref, config)),
        ):
            if reason is not None and weight > 0:
                sug.score += weight
                sug.reasons.append(reason)
        candidates.append(sug)
    if not candidates:
        return None, None
    candidates.sort(key=lambda c: c.score, reverse=True)
    best = candidates[0]
    second = candidates[1].score if len(candidates) > 1 else 0
    if best.score < s.min_score or best.score - second < s.margin:
        return None, None
    pick = best.purchase_doc
    others = "; ".join(f"{c.purchase_doc.doc_no} scores {c.score}" for c in candidates[1:])
    reason = (f"likely {pick.doc_no} (project {pick.project_id}, score {best.score}): "
              f"{'; '.join(best.reasons)}" + (f". Other {vendor_id} documents: {others}" if others
                                              else ""))
    return pick.doc_no, reason


# ---------------------------------------------------------------------------
# Whole document
# ---------------------------------------------------------------------------


def match_invoice(
    inv: ExtractedInvoice,
    ref: ReferenceData,
    index: PurchaseDocIndex,
    config: Config,
    logger: ExecutionLogger | None = None,
) -> MatchResult:
    """Match one extracted document. Writes one execution-log event when a logger is given."""
    m = config.settings.matching
    issues: list[MatchIssue] = []

    reference = match_reference(inv.reference_raw, index, m)
    issues += reference.issues
    doc = reference.purchase_doc

    vendor = (confirm_vendor(inv.vendor.name, doc, ref, config) if doc is not None
              else match_vendor_by_name(inv.vendor.name, ref, config))
    issues += vendor.issues

    placement = place_document(doc, vendor.vendor_id, ref, config, inv.ship_to)
    issues += placement.issues

    if (reference.reference_no is not None and not reference.is_purchase_doc_number
            and requires_purchase_doc(placement.category, config)):
        why = (f"{placement.category} documents must bill against one"
               if placement.category else "the category could not be determined without one")
        issues.append(_issue(
            "reference_not_purchase_doc",
            f"reference {inv.reference_raw!r} ({reference.reference_no}) is not a PO, "
            f"subcontract or service agreement number, and {why}"))

    bill_to = match_bill_to(inv, ref, config, placement.entity)
    issues += bill_to.issues

    line_matches, line_issues = match_lines(inv, doc, config)
    issues += line_issues

    likely_no = likely_reason = None
    if doc is None and placement.category is None and vendor.vendor_id is not None:
        likely_no, likely_reason = suggest_purchase_doc(inv, vendor.vendor_id, index, ref, config)

    result = MatchResult(
        vendor_id=vendor.vendor_id,
        vendor_match_method=vendor.method,
        vendor_match_score=vendor.score,
        vendor_match_note=vendor.note,
        reference_no=reference.reference_no,
        purchase_doc_no=doc.doc_no if doc else None,
        purchase_doc_type=doc.doc_type if doc else None,
        likely_purchase_doc_no=likely_no,
        likely_purchase_doc_reason=likely_reason,
        project_id=placement.project_id,
        category=placement.category,  # type: ignore[arg-type]  # a rules.yaml category key
        system=placement.system,
        posting_entity=placement.entity,
        department=placement.department,
        bill_to_entity_id=bill_to.entity_id,
        bill_to_valid=bill_to.valid,
        bill_to_corrected_from=bill_to.corrected_from,
        line_matches=line_matches,
        issues=issues,
    )
    if logger is not None:
        log_match(logger, inv, result)
    return result


def log_match(logger: ExecutionLogger, inv: ExtractedInvoice, result: MatchResult) -> None:
    """One execution-log event per document: the match result and its issues."""
    logger.log_event(inv.source_file, LOG_STEP, "WARN" if result.issues else "OK", {
        "file": inv.source_file,
        "source_sha256": inv.source_sha256,
        "reference_raw": inv.reference_raw,
        "vendor_name": inv.vendor.name,
        "match": result.model_dump(mode="json"),
        "issue_kinds": result.issue_kinds,
    })


def match_all(
    invoices: Iterable[ExtractedInvoice],
    ref: ReferenceData,
    index: PurchaseDocIndex,
    config: Config,
    logger: ExecutionLogger | None = None,
) -> list[MatchResult]:
    """match_invoice for each document, in order."""
    return [match_invoice(inv, ref, index, config, logger) for inv in invoices]
