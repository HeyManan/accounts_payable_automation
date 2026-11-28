"""The pipeline (Task 11): one inbox folder -> one run folder, then the ledger. No printing.

    result = run_pipeline(config, inbox, ConfigFiles(settings_path, rules_path),
                          label="batch01", offline=False)
    result.run_dir, result.files, result.manifest.counts

Run setup (any failure stops the run, see `RunStopped`):
1. Run id = start time (UTC, settings `outputs.run_timestamp_format`) + label, as
   `outputs.run_id_format`. The folder `outputs.runs_dir/<run id>` is created; an existing
   folder is never reused. The execution log is written into it.
2. Reference data (Task 3), PO index sync (Task 4), the ledger (Task 8) and PriorDocuments:
   bill history + ledger + the documents decided earlier in this run.

Per document (every inbox file but lock and hidden files, by name; a file that is not a
readable PDF is held OTHER by extraction with the reason):
extract (Task 5, cache first; offline, or no API key, = cache only) -> match (Task 6) -> run_checks (Task 7,
with `prior.for_document`) + check_duplicate (Task 8) -> summarize -> code_document when
nothing holds it (Task 9; a CodingError becomes an OTHER hold) -> Decision. Its ledger
record joins the in-run documents at once, so later documents in the same run see it
(OVERPO balances, duplicates within a batch). An unexpected error on one document holds it
as OTHER ("processing error: ...") and the run goes on.

Finish: write_outputs (Task 10). Only when every file is saved are the ledger records
appended (ENTERED with what they billed against, HELD with their exception keys). The
manifest (`outputs.manifest_file`) records the inputs and their SHA-256, config and prompt
hashes, model, code version, counts, LLM usage and ledger records added. A stopped run's
manifest says `failed` with the error, and nothing is added to the ledger.
"""

from __future__ import annotations

import re
import subprocess
import traceback
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, NonNegativeInt

from ap_automation.config import Config, ConfigError, Outputs, Rules
from ap_automation.core import coding as cd
from ap_automation.core.dedupe import ENTERED, HELD, K_DUPLICATE, PriorDocuments, check_duplicate
from ap_automation.core.extract import (
    ExtractionResult,
    Prompt,
    extract_invoice,
    load_prompt,
    make_client,
    write_json_atomic,
)
from ap_automation.core.ledger import append_records, load_ledger, make_record
from ap_automation.core.match import match_invoice
from ap_automation.core.outputs import write_outputs
from ap_automation.core.po_index import file_sha256, sync_po_index
from ap_automation.core.reference import load_reference
from ap_automation.core.rules import hold, run_checks, summarize
from ap_automation.log import ExecutionLogger, relative_path, relativize
from ap_automation.models import (
    CheckResult,
    Decision,
    LedgerRecord,
    MatchResult,
    PurchaseDocIndex,
    ReferenceData,
)
from ap_automation.models.types import Confidence, DataModel, Sha256

# Execution-log steps written here (the other steps log themselves).
STEP_RUN = "run"
STEP_SETUP = "setup"
STEP_DOCUMENT = "decision"
STEP_LEDGER = "ledger"

# Check names (CheckResult.check) for holds the pipeline itself adds.
CODING = "coding"          # code_document raised CodingError
PROCESSING = "processing"  # an unexpected error while processing one document

K_OTHER = "other"  # exception purpose key (rules.yaml exception_codes)

RunStatus = Literal["completed", "failed"]
COMPLETED: RunStatus = "completed"
FAILED: RunStatus = "failed"


class RunStopped(Exception):
    """The run stopped: setup failed (reference data, PO index, ledger), or the outputs or
    the ledger could not be written. Nothing was added to the ledger, except when the
    message says otherwise. `manifest_path` is the failed run's manifest (None when no run
    folder was created)."""

    def __init__(self, message: str, run_dir: Path | None = None,
                 manifest_path: Path | None = None) -> None:
        super().__init__(message)
        self.run_dir = run_dir
        self.manifest_path = manifest_path


@dataclass(frozen=True)
class ConfigFiles:
    """The two config files this run was loaded from (hashed into the manifest)."""

    settings: Path
    rules: Path


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


class InputFile(DataModel):
    file: str
    sha256: Sha256 | None = None
    error: str | None = None  # the file could not be read


class ConfigHashes(DataModel):
    settings_file: str
    settings_sha256: Sha256
    rules_file: str
    rules_sha256: Sha256
    prompt_hash: Sha256 | None = None  # both prompt files (the extraction cache key part)
    prompt_files: dict[str, Sha256] = {}


class CodeVersion(DataModel):
    package_version: str | None = None
    git_commit: str | None = None
    git_dirty: bool | None = None  # uncommitted changes in the working tree


class RunCounts(DataModel):
    """What the run decided. `held_by_code` counts a document under each of its codes."""

    documents: NonNegativeInt = 0
    entered: NonNegativeInt = 0
    held: NonNegativeInt = 0
    intacct_bills: NonNegativeInt = 0
    intacct_lines: NonNegativeInt = 0
    entrata_documents: NonNegativeInt = 0
    entrata_rows: NonNegativeInt = 0
    held_by_code: dict[str, NonNegativeInt] = {}
    duplicates: NonNegativeInt = 0
    info_notes: NonNegativeInt = 0          # INFO notes on every document
    info_rows: NonNegativeInt = 0           # entered documents with notes (exception log INFO rows)
    processing_errors: NonNegativeInt = 0


class LLMUsage(DataModel):
    calls: NonNegativeInt = 0               # API requests (schema retries included)
    cache_hits: NonNegativeInt = 0
    not_extracted: NonNegativeInt = 0       # no invoice read (offline or no-key miss, unreadable, LLM error)
    scanned: NonNegativeInt = 0             # PDFs with no text layer, sent as PDF (held OTHER)
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    cache_read_input_tokens: NonNegativeInt = 0
    cache_creation_input_tokens: NonNegativeInt = 0


class LedgerSummary(DataModel):
    path: str
    records_before: NonNegativeInt | None = None
    records_added: NonNegativeInt = 0
    entered_added: NonNegativeInt = 0
    held_added: NonNegativeInt = 0


class Manifest(DataModel):
    """manifest.json in every run folder: what went in, under which config, what came out."""

    run_id: str
    label: str
    status: RunStatus
    error: str | None = None
    started_at: AwareDatetime
    finished_at: AwareDatetime
    inbox: str
    offline: bool
    inputs: list[InputFile] = []
    skipped_files: list[str] = []
    config: ConfigHashes
    model: str
    input_mode: str
    code_version: CodeVersion
    reference_warnings: NonNegativeInt = 0
    po_index: dict[str, NonNegativeInt] = {}
    po_index_warnings: NonNegativeInt = 0
    counts: RunCounts
    llm: LLMUsage
    ledger: LedgerSummary
    files: list[str] = []
    execution_log: str


def code_version(root: Path) -> CodeVersion:
    """The package version and git commit of the code, when they can be found."""
    try:
        version: str | None = metadata.version(__name__.split(".")[0])
    except metadata.PackageNotFoundError:
        version = None

    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                                  check=True)
        except (OSError, subprocess.CalledProcessError):
            return None
        return done.stdout.strip()

    commit = git("rev-parse", "HEAD")
    status = git("status", "--porcelain") if commit else None
    return CodeVersion(package_version=version, git_commit=commit or None,
                       git_dirty=None if status is None else bool(status))


def config_hashes(files: ConfigFiles, prompt: Prompt | None, config: Config) -> ConfigHashes:
    llm, root = config.settings.llm, config.settings.project_root
    prompts = {}
    for path in (llm.prompt_file, llm.retry_prompt_file):
        if path.is_file():
            prompts[path.name] = file_sha256(path)
    return ConfigHashes(
        settings_file=relative_path(files.settings, root),
        settings_sha256=file_sha256(files.settings),
        rules_file=relative_path(files.rules, root), rules_sha256=file_sha256(files.rules),
        prompt_hash=prompt.sha256 if prompt else None, prompt_files=prompts)


def run_counts(decisions: Sequence[Decision], rules: Rules) -> RunCounts:
    entered = [d for d in decisions if d.status == ENTERED]
    held = [d for d in decisions if d.status == HELD]
    codes = rules.exception_codes
    by_key = Counter(k for d in held for k in d.exception_keys)
    held_by_code = {getattr(codes, k).code: by_key[k] for k in rules.route_priority if by_key[k]}
    return RunCounts(
        documents=len(decisions), entered=len(entered), held=len(held),
        intacct_bills=sum(1 for d in entered if d.bill_lines),
        intacct_lines=sum(len(d.bill_lines) for d in entered),
        entrata_documents=sum(1 for d in entered if d.entrata_rows),
        entrata_rows=sum(len(d.entrata_rows) for d in entered),
        held_by_code=held_by_code,
        duplicates=sum(1 for d in held if K_DUPLICATE in d.exception_keys),
        info_notes=sum(len(d.info_notes) for d in decisions),
        info_rows=sum(1 for d in entered if d.info_notes),
        processing_errors=sum(1 for d in decisions
                              if any(c.check == PROCESSING for c in d.checks)),
    )


def llm_usage(extractions: Sequence[ExtractionResult]) -> LLMUsage:
    return LLMUsage(
        calls=sum(e.attempts for e in extractions),
        cache_hits=sum(1 for e in extractions if e.cache_hit),
        not_extracted=sum(1 for e in extractions if e.invoice is None),
        scanned=sum(1 for e in extractions if e.scanned),
        input_tokens=sum(e.usage.input_tokens for e in extractions),
        output_tokens=sum(e.usage.output_tokens for e in extractions),
        cache_read_input_tokens=sum(e.usage.cache_read_input_tokens for e in extractions),
        cache_creation_input_tokens=sum(e.usage.cache_creation_input_tokens
                                        for e in extractions),
    )


# ---------------------------------------------------------------------------
# Run id and label
# ---------------------------------------------------------------------------


def run_label(label: str | None, inbox: Path, outputs: Outputs) -> str:
    """The label as given, else the inbox folder name. Must match `run_label_pattern`."""
    value = label if label is not None else inbox.name
    if not re.fullmatch(outputs.run_label_pattern, value):
        source = "--label" if label is not None else f"the inbox folder name {value!r}"
        raise ConfigError(f"{source} cannot be used as a run label: it must match "
                          f"outputs.run_label_pattern {outputs.run_label_pattern!r}"
                          + ("" if label is not None else "; pass --label"))
    return value


def run_id_for(started: datetime, label: str, outputs: Outputs) -> str:
    stamp = started.astimezone(timezone.utc).strftime(outputs.run_timestamp_format)
    return outputs.run_id_format.format(timestamp=stamp, label=label)


# ---------------------------------------------------------------------------
# One document
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Context:
    """What every document of the run reads."""

    config: Config
    reference: ReferenceData
    index: PurchaseDocIndex
    prompt: Prompt
    client: Any
    offline: bool
    logger: ExecutionLogger
    run_id: str
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class DocumentOutcome:
    decision: Decision
    record: LedgerRecord | None  # None only when not even the file could be hashed
    extraction: ExtractionResult | None


def build_decision(
    extraction: ExtractionResult,
    match: MatchResult | None,
    checks: Sequence[CheckResult],
    held: bool,
    routes: Sequence[str],
    confidence: Confidence,
    confidence_reason: str,
    info_notes: Sequence[str],
    coded: cd.CodingResult | None,
) -> Decision:
    inv = extraction.invoice
    return Decision(
        supdoc_id=cd.supdoc_id(inv) if inv else Path(extraction.source_file).stem,
        source_file=extraction.source_file,
        vendor_id=match.vendor_id if match else None,
        vendor_name=inv.vendor.name if inv else None,
        invoice_no=inv.invoice_no if inv else None,
        amount=inv.total if inv else None,
        doc_type=inv.doc_type if inv else None,
        category=match.category if match else None,
        system=match.system if match else None,
        status=HELD if held else ENTERED,
        checks=list(checks), routes=list(routes),
        confidence=confidence, confidence_reason=confidence_reason,
        approvers=coded.approvers if coded else [],
        approval_basis=coded.approval_basis if coded else [],
        bill_lines=coded.bill_lines if coded else [],
        entrata_rows=coded.entrata_rows if coded else [],
        info_notes=list(info_notes), match=match,
    )


def decide(
    extraction: ExtractionResult, prior: PriorDocuments, ctx: _Context
) -> tuple[Decision, MatchResult | None, list[str]]:
    """Match, check, dedupe, summarize and code one extracted document. Returns the
    decision, the match and the exception keys in route_priority order."""
    config, ref, index, logger = ctx.config, ctx.reference, ctx.index, ctx.logger
    invoice = extraction.invoice
    match = match_invoice(invoice, ref, index, config, logger) if invoice is not None else None
    checks = run_checks(extraction, match, ref, index, prior.for_document(invoice, match),
                        config, logger)
    checks.append(check_duplicate(extraction, match, prior, config, logger))
    summary = summarize(checks, config.rules)
    coded = None
    if not summary.held:
        if invoice is None or match is None:  # cannot happen: check_extraction holds it
            raise ValueError("a document with no invoice or match passed every check")
        try:
            coded = cd.code_document(invoice, match, ref, index, config, logger)
        except cd.CodingError as exc:
            checks.append(hold(CODING, K_OTHER, f"cannot be coded: {exc}"))
            summary = summarize(checks, config.rules)
    decision = build_decision(extraction, match, checks, summary.held, summary.routes,
                              summary.confidence, summary.confidence_reason, summary.info,
                              coded)
    return decision, match, summary.exception_keys


def _error_outcome(
    path: Path, extraction: ExtractionResult | None, match: MatchResult | None,
    exc: Exception, ctx: _Context,
) -> DocumentOutcome:
    """Hold a document whose processing raised: OTHER with the error, nothing else."""
    rules = ctx.config.rules
    check = hold(PROCESSING, K_OTHER, f"processing error: {type(exc).__name__}: {exc}")
    routes = summarize([check], rules).routes
    inv = extraction.invoice if extraction else None
    decision = Decision(
        supdoc_id=path.stem, source_file=path.name,
        vendor_id=match.vendor_id if match else None,
        vendor_name=inv.vendor.name if inv else None,
        invoice_no=inv.invoice_no if inv else None, amount=inv.total if inv else None,
        doc_type=inv.doc_type if inv else None,
        status=HELD, checks=[check], routes=routes, confidence="low",
        confidence_reason="processing error: the document was not fully checked", match=match,
    )
    record = None
    try:
        if extraction is not None:
            record = make_record(extraction, match, HELD, [K_OTHER], run_id=ctx.run_id,
                                 supdoc_id=decision.supdoc_id, config=ctx.config,
                                 recorded_at=ctx.clock())
    except Exception:  # noqa: BLE001 - fall back to a record without the invoice
        record = None
    if record is None:
        try:
            record = LedgerRecord(
                status=HELD, exception_keys=[K_OTHER],
                hold_codes=[rules.exception_codes.other.code], run_id=ctx.run_id,
                supdoc_id=decision.supdoc_id, source_file=path.name,
                source_sha256=file_sha256(path), recorded_at=ctx.clock())
        except OSError:
            record = None
    return DocumentOutcome(decision, record, extraction)


def process_document(path: Path, prior: PriorDocuments, ctx: _Context) -> DocumentOutcome:
    """Decide one document. Never raises: an unexpected error holds it as OTHER."""
    extraction: ExtractionResult | None = None
    match: MatchResult | None = None
    try:
        extraction = extract_invoice(path, ctx.config, ctx.client, logger=ctx.logger,
                                     prompt=ctx.prompt, offline=ctx.offline)
        decision, match, keys = decide(extraction, prior, ctx)
        record = make_record(extraction, match, decision.status, keys,
                             run_id=ctx.run_id, supdoc_id=decision.supdoc_id,
                             config=ctx.config, recorded_at=ctx.clock())
        outcome = DocumentOutcome(decision, record, extraction)
    except Exception as exc:  # noqa: BLE001 - one bad document must not stop the run
        ctx.logger.log_event(path.name, PROCESSING, "ERROR", {
            "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()})
        outcome = _error_outcome(path, extraction, match, exc, ctx)
    _log_decision(ctx, outcome)
    return outcome


def _log_decision(ctx: _Context, outcome: DocumentOutcome) -> None:
    d = outcome.decision
    codes = [getattr(ctx.config.rules.exception_codes, k).code for k in d.exception_keys]
    ctx.logger.log_event(d.source_file, STEP_DOCUMENT, d.status, {
        "supdoc_id": d.supdoc_id, "vendor_id": d.vendor_id, "invoice_no": d.invoice_no,
        "amount": d.amount, "category": d.category, "system": d.system,
        "codes": codes, "routes": d.routes, "confidence": d.confidence,
        "confidence_reason": d.confidence_reason, "info_notes": d.info_notes,
        "hold_reasons": [c.reason for c in d.checks if not c.passed and c.severity == "HOLD"],
        "approvers": d.approvers, "bill_lines": len(d.bill_lines),
        "entrata_rows": len(d.entrata_rows),
        "ledger_record": outcome.record is not None,
    })


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


@dataclass
class _RunState:
    """Everything the manifest reports, filled in as the run goes."""

    run_id: str
    label: str
    run_dir: Path
    inbox: Path
    offline: bool
    started_at: datetime
    files: ConfigFiles
    inputs: list[InputFile] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    prompt: Prompt | None = None
    reference_warnings: int = 0
    po_index: dict[str, int] = field(default_factory=dict)
    po_index_warnings: int = 0
    ledger_before: int | None = None
    extractions: list[ExtractionResult] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    records: list[LedgerRecord] = field(default_factory=list)
    ledger_added: list[LedgerRecord] = field(default_factory=list)
    written: list[Path] = field(default_factory=list)


@dataclass(frozen=True)
class RunResult:
    """A completed run. Holds are normal results: `status` is always completed here."""

    run_id: str
    run_dir: Path
    manifest_path: Path
    manifest: Manifest
    decisions: list[Decision]
    files: list[Path]            # the deliverable files written (Task 10)
    ledger_records: list[LedgerRecord]
    execution_log: Path

    @property
    def counts(self) -> RunCounts:
        return self.manifest.counts


def _manifest(state: _RunState, config: Config, status: RunStatus, error: str | None,
              finished: datetime) -> Manifest:
    settings = config.settings
    root = settings.project_root
    return Manifest(
        run_id=state.run_id, label=state.label, status=status,
        error=relativize(error, root) if error is not None else None,
        started_at=state.started_at, finished_at=finished,
        inbox=relative_path(state.inbox, root),
        offline=state.offline, inputs=state.inputs, skipped_files=state.skipped,
        config=config_hashes(state.files, state.prompt, config),
        model=settings.llm.model, input_mode=settings.llm.input_mode,
        code_version=code_version(settings.project_root),
        reference_warnings=state.reference_warnings, po_index=state.po_index,
        po_index_warnings=state.po_index_warnings,
        counts=run_counts(state.decisions, config.rules),
        llm=llm_usage(state.extractions),
        ledger=LedgerSummary(
            path=relative_path(settings.ledger_path, root), records_before=state.ledger_before,
            records_added=len(state.ledger_added),
            entered_added=sum(1 for r in state.ledger_added if r.status == ENTERED),
            held_added=sum(1 for r in state.ledger_added if r.status == HELD)),
        files=[p.name for p in state.written],
        execution_log=settings.logging.execution_log_file,
    )


def _write_manifest(state: _RunState, config: Config, status: RunStatus, error: str | None,
                    clock: Callable[[], datetime]) -> tuple[Manifest, Path]:
    manifest = _manifest(state, config, status, error, clock())
    path = state.run_dir / config.settings.outputs.manifest_file
    write_json_atomic(path, manifest.model_dump_json(indent=2))
    return manifest, path


def _stop(state: _RunState, config: Config, logger: ExecutionLogger, stage: str,
          exc: BaseException, clock: Callable[[], datetime], note: str = "") -> RunStopped:
    """Log the failure, write the failed manifest, and return the exception to raise."""
    message = f"run stopped at {stage}: {exc}{note}"
    logger.log_event(None, STEP_RUN, "ERROR", {
        "stage": stage, "error": f"{type(exc).__name__}: {exc}",
        "traceback": "".join(traceback.format_exception(exc))})
    manifest_path = None
    try:
        _, manifest_path = _write_manifest(state, config, FAILED, message, clock)
    except Exception as write_exc:  # noqa: BLE001 - report the original failure anyway
        logger.log_event(None, STEP_RUN, "ERROR", {"stage": "manifest",
                                                   "error": f"{type(write_exc).__name__}: {write_exc}"})
    return RunStopped(message, state.run_dir, manifest_path)


def inbox_files(inbox: Path, config: Config) -> tuple[list[Path], list[str]]:
    """The documents of an inbox, by file name, and what was skipped.

    Every file is a document except lock and hidden files (`inputs.ignore_file_prefixes`):
    a file that is not a PDF is not skipped silently, extraction holds it with the reason.
    Subfolders are skipped and listed with a trailing "/"."""
    prefixes = tuple(config.settings.inputs.ignore_file_prefixes)
    entries = sorted(inbox.iterdir())
    docs = [p for p in entries if p.is_file() and not p.name.startswith(prefixes)]
    skipped = [p.name + ("/" if p.is_dir() else "") for p in entries
               if p not in docs and not (p.is_dir() and p.name.startswith(prefixes))]
    return docs, skipped


def _input_file(path: Path) -> InputFile:
    try:
        return InputFile(file=path.name, sha256=file_sha256(path))
    except OSError as exc:
        return InputFile(file=path.name, error=f"{type(exc).__name__}: {exc}")


def run_pipeline(
    config: Config,
    inbox: str | Path,
    files: ConfigFiles,
    *,
    label: str | None = None,
    offline: bool = False,
    client: Any = None,
    clock: Callable[[], datetime] = _utc_now,
) -> RunResult:
    """Process one inbox folder into a new run folder and update the ledger.

    Raises ConfigError before anything is created (bad inbox or label) and RunStopped when
    the run stops after its folder exists. `client` is the Anthropic client (tests pass a
    fake); it is made from config when the API key is set. Without a key the run still
    goes ahead from the cache: only a document with no cached extraction needs the key, and
    it is held OTHER ("not extracted: ... not set")."""
    settings = config.settings
    inbox = Path(inbox).expanduser().resolve()
    if not inbox.is_dir():
        raise ConfigError(f"inbox folder not found: {inbox}")
    label = run_label(label, inbox, settings.outputs)
    if not offline and client is None and config.api_key is not None:
        client = make_client(config)

    started = clock()
    run_id = run_id_for(started, label, settings.outputs)
    run_dir = settings.outputs.runs_dir / run_id
    settings.outputs.runs_dir.mkdir(parents=True, exist_ok=True)
    try:
        run_dir.mkdir()
    except FileExistsError as exc:
        raise RunStopped(f"run folder {run_dir} already exists; it is never reused. Wait a "
                         f"moment or use another --label") from exc
    logger = ExecutionLogger(run_dir / settings.logging.execution_log_file, run_id,
                             root=settings.project_root)
    state = _RunState(run_id=run_id, label=label, run_dir=run_dir, inbox=inbox,
                      offline=offline, started_at=started, files=files)

    # --- setup -------------------------------------------------------------
    try:
        pdfs, state.skipped = inbox_files(inbox, config)
        state.inputs = [_input_file(p) for p in pdfs]
        logger.log_event(None, STEP_RUN, "START", {
            "run_id": run_id, "label": label, "inbox": inbox, "offline": offline,
            "api_available": client is not None,
            "documents": [p.name for p in pdfs], "skipped": state.skipped})
        state.prompt = load_prompt(settings.llm)
        reference = load_reference(config, logger)
        state.reference_warnings = len(reference.warnings)
        sync = sync_po_index(config, reference.data, logger)
        state.po_index, state.po_index_warnings = sync.counts, len(sync.warnings)
        ledger = load_ledger(settings.ledger_path)
        state.ledger_before = len(ledger.records)
        prior = PriorDocuments.build(reference.data, ledger, config)
        logger.log_event(None, STEP_SETUP, "WARN" if reference.warnings or sync.warnings
                         else "OK", {
            "reference_warnings": [w.model_dump(mode="json") for w in reference.warnings],
            "po_index": sync.counts,
            "po_index_warnings": [w.model_dump(mode="json") for w in sync.warnings],
            "ledger": settings.ledger_path, "ledger_records": len(ledger.records),
            "history_bills": len(reference.data.history)})
    except Exception as exc:  # noqa: BLE001 - every setup failure stops the run
        raise _stop(state, config, logger, STEP_SETUP, exc, clock) from exc

    # --- documents ---------------------------------------------------------
    ctx = _Context(config=config, reference=reference.data, index=sync.index,
                   prompt=state.prompt, client=client, offline=offline, logger=logger,
                   run_id=run_id, clock=clock)
    try:
        for path in pdfs:
            outcome = process_document(path, prior, ctx)
            state.decisions.append(outcome.decision)
            if outcome.extraction is not None:
                state.extractions.append(outcome.extraction)
            if outcome.record is not None:
                state.records.append(outcome.record)
                prior = prior.plus_run(outcome.record)
    except Exception as exc:  # noqa: BLE001 - process_document itself never raises
        raise _stop(state, config, logger, STEP_DOCUMENT, exc, clock) from exc

    # --- outputs, then the ledger -------------------------------------------
    try:
        state.written = write_outputs(state.decisions, run_dir, config, reference.data, logger)
    except Exception as exc:  # noqa: BLE001 - OutputValidationError and write failures
        raise _stop(state, config, logger, "outputs", exc, clock,
                    note="; no ledger records were added") from exc
    try:
        append_records(settings.ledger_path, state.records)
        state.ledger_added = list(state.records)
        logger.log_event(None, STEP_LEDGER, "OK", {
            "ledger": settings.ledger_path, "records_added": len(state.records),
            "records": [{"supdoc_id": r.supdoc_id, "status": r.status,
                         "codes": r.hold_codes} for r in state.records]})
    except Exception as exc:  # noqa: BLE001
        raise _stop(state, config, logger, STEP_LEDGER, exc, clock,
                    note="; the output files were written but the ledger was NOT updated: do "
                         "not upload them, fix the ledger and run again") from exc

    manifest, manifest_path = _write_manifest(state, config, COMPLETED, None, clock)
    logger.log_event(None, STEP_RUN, "OK", {"counts": manifest.counts.model_dump(),
                                             "llm": manifest.llm.model_dump(),
                                             "files": manifest.files})
    return RunResult(run_id=run_id, run_dir=run_dir, manifest_path=manifest_path,
                     manifest=manifest, decisions=state.decisions, files=state.written,
                     ledger_records=state.ledger_added, execution_log=logger.path)


# ---------------------------------------------------------------------------
# Past runs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunListing:
    run_dir: Path
    manifest: Manifest | None
    error: str | None = None  # the manifest could not be read


def list_runs(config: Config) -> list[RunListing]:
    """Every run folder with a manifest, oldest first (run ids start with the start time)."""
    outputs = config.settings.outputs
    if not outputs.runs_dir.is_dir():
        return []
    listings = []
    for folder in sorted(p for p in outputs.runs_dir.iterdir() if p.is_dir()):
        path = folder / outputs.manifest_file
        if not path.is_file():
            continue
        try:
            listings.append(RunListing(folder, Manifest.model_validate_json(
                path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            listings.append(RunListing(folder, None, f"{type(exc).__name__}: {exc}"))
    return listings
