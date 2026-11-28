"""Command-line entry points. Thin layer over the core package: parse, call, print.

ap-run          Process one inbox folder into a new run folder, then update the ledger.
ap-reset-state  Reset the ledger (a backup is kept). Needs --confirm.
ap-runs         List past runs from their manifests.
ap-extract      Extract every invoice PDF in one folder with the LLM and write JSON results.

Exit codes: 0 the command completed (holds are normal results); 1 the run stopped (reference
data, PO index, ledger or output validation), or ap-reset-state was refused; 2 a
configuration error.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from ap_automation.config import Config, ConfigError, load_config
from ap_automation.core.extract import (
    ExtractionError,
    ExtractionResult,
    extract_folder,
    make_client,
    write_results,
)
from ap_automation.core.ledger import LedgerError, load_ledger, reset_ledger
from ap_automation.core.pipeline import (
    ConfigFiles,
    RunCounts,
    RunResult,
    RunStopped,
    list_runs,
    run_pipeline,
)
from ap_automation.log import ExecutionLogger

# Bootstrap locations: the only paths not read from settings.yaml, because they locate it.
# Relative to the current directory; override with --settings / --rules.
DEFAULT_SETTINGS = "config/settings.yaml"
DEFAULT_RULES = "config/rules.yaml"

EXIT_OK = 0
EXIT_STOPPED = 1
EXIT_CONFIG = 2


def _config_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--settings", default=DEFAULT_SETTINGS, help="path to settings.yaml")
    parser.add_argument("--rules", default=DEFAULT_RULES, help="path to rules.yaml")


def _load(args: argparse.Namespace, inbox: str | None = None) -> Config:
    return load_config(args.settings, args.rules,
                       inbox_override=[inbox] if inbox is not None else None)


def _config_error(exc: Exception) -> int:
    print(f"config error: {exc}", file=sys.stderr)
    return EXIT_CONFIG


# ---------------------------------------------------------------------------
# ap-run
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ap-run",
        description="Process one folder of invoice PDFs: run folder with the Intacct import, "
                    "Entrata handoff, exception log and approvals; then update the ledger")
    parser.add_argument("--inbox", required=True, metavar="FOLDER",
                        help="folder of invoice PDFs to process")
    parser.add_argument("--label", metavar="NAME",
                        help="run label, part of the run folder name (default: the inbox "
                             "folder name)")
    _config_args(parser)
    parser.add_argument("--offline", action="store_true",
                        help="use cached extractions only; a document with no cache entry is "
                             "held (OTHER) instead of calling the API")
    return parser


def _counts_text(c: RunCounts) -> list[str]:
    held = ", ".join(f"{code} {n}" for code, n in c.held_by_code.items()) or "none"
    return [
        f"documents: {c.documents}  entered: {c.entered}  held: {c.held}",
        f"Sage Intacct: {c.intacct_bills} bill(s), {c.intacct_lines} line(s)  "
        f"Entrata: {c.entrata_documents} document(s), {c.entrata_rows} row(s)",
        f"held by code: {held}",
        f"duplicates: {c.duplicates}  INFO notes: {c.info_notes}  "
        f"processing errors: {c.processing_errors}",
    ]


def _summary(result: RunResult) -> str:
    m = result.manifest
    lines = [f"run {result.run_id} completed ({m.counts.documents} document(s) from {m.inbox})"]
    lines += [f"  {line}" for line in _counts_text(m.counts)]
    lines.append(f"  LLM: {m.llm.calls} call(s), {m.llm.cache_hits} cache hit(s), "
                 f"{m.llm.input_tokens} input / {m.llm.output_tokens} output tokens")
    lines.append(f"  ledger: {m.ledger.records_added} record(s) added "
                 f"({m.ledger.entered_added} entered, {m.ledger.held_added} held)")
    lines.append(f"run folder: {result.run_dir}")
    lines += [f"  {p.name}" for p in result.files]
    lines += [f"  {result.manifest_path.name}", f"  {result.execution_log.name}"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = _load(args, args.inbox)
        result = run_pipeline(config, args.inbox, ConfigFiles(Path(args.settings).resolve(),
                                                              Path(args.rules).resolve()),
                              label=args.label, offline=args.offline)
    except ConfigError as exc:
        return _config_error(exc)
    except RunStopped as exc:
        print(f"run stopped: {exc}", file=sys.stderr)
        if exc.run_dir is not None:
            print(f"run folder: {exc.run_dir}", file=sys.stderr)
        return EXIT_STOPPED
    print(_summary(result))
    return EXIT_OK


# ---------------------------------------------------------------------------
# ap-reset-state
# ---------------------------------------------------------------------------


def build_reset_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ap-reset-state",
        description="Start over with an empty ledger. The old ledger is renamed to a backup, "
                    "never deleted. The extraction cache, input files and past run folders "
                    "are not touched")
    parser.add_argument("--confirm", action="store_true", help="really reset the ledger")
    _config_args(parser)
    return parser


def reset_main(argv: Sequence[str] | None = None) -> int:
    args = build_reset_parser().parse_args(argv)
    try:
        config = _load(args)
    except ConfigError as exc:
        return _config_error(exc)
    settings = config.settings
    path = settings.ledger_path
    if not args.confirm:
        try:
            count = f"{len(load_ledger(path).records)} record(s)"
        except LedgerError as exc:
            count = f"unreadable: {exc}"
        print(f"not reset: pass --confirm to reset the ledger {path} ({count}).\n"
              f"The next run would then check duplicates against the bill history only, so "
              f"documents entered by earlier runs could be entered again. The ledger is "
              f"renamed to a backup in {path.parent}, never deleted; the extraction cache, "
              f"input files and past run folders are not touched.", file=sys.stderr)
        return EXIT_STOPPED
    try:
        backup = reset_ledger(path, settings.outputs)
    except (LedgerError, OSError) as exc:
        print(f"reset failed: {exc}", file=sys.stderr)
        return EXIT_STOPPED
    if backup is None:
        print(f"no ledger at {path}: nothing to reset")
    else:
        print(f"ledger reset: {path} moved to {backup}. To undo, rename it back.")
    return EXIT_OK


# ---------------------------------------------------------------------------
# ap-runs
# ---------------------------------------------------------------------------


def build_runs_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ap-runs", description="List past runs")
    _config_args(parser)
    return parser


def runs_main(argv: Sequence[str] | None = None) -> int:
    args = build_runs_parser().parse_args(argv)
    try:
        config = _load(args)
    except ConfigError as exc:
        return _config_error(exc)
    listings = list_runs(config)
    if not listings:
        print(f"no runs in {config.settings.outputs.runs_dir}")
        return EXIT_OK
    header = ("started (UTC)", "run id", "label", "status", "intacct", "entrata", "held",
              "dup", "inbox")
    rows = []
    for item in listings:
        m = item.manifest
        if m is None:
            rows.append(("?", item.run_dir.name, "?", f"unreadable manifest: {item.error}",
                         "", "", "", "", ""))
            continue
        c = m.counts
        started = m.started_at.astimezone(timezone.utc).strftime(
            config.settings.outputs.run_timestamp_format)
        rows.append((started, m.run_id, m.label, m.status, str(c.intacct_bills),
                     str(c.entrata_documents), str(c.held), str(c.duplicates), m.inbox))
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header) - 1)]
    for r in [header, *rows]:
        print("  ".join([*(v.ljust(w) for v, w in zip(r, widths)), r[-1]]))
    return EXIT_OK


# ---------------------------------------------------------------------------
# ap-extract
# ---------------------------------------------------------------------------


def build_extract_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ap-extract",
        description="Extract invoice PDFs with the LLM and write one JSON result per PDF",
    )
    parser.add_argument("--inbox", required=True, metavar="FOLDER", help="folder of invoice PDFs")
    _config_args(parser)
    return parser


def _describe(result: ExtractionResult) -> str:
    status = "no answer" if result.invoice is None else (
        f"{len(result.issues)} issue(s)" if result.issues else "ok"
    )
    source = "cached" if result.cache_hit else f"{result.attempts} attempt(s)"
    tokens = f"{result.usage.input_tokens} in / {result.usage.output_tokens} out"
    lines = [f"{result.source_file}: {status} ({source}, {tokens}, {result.duration_ms} ms)"]
    lines += [f"    - {issue.kind}: {issue.message}" for issue in result.issues]
    return "\n".join(lines)


def extract_main(argv: Sequence[str] | None = None) -> int:
    args = build_extract_parser().parse_args(argv)
    try:
        config = load_config(args.settings, args.rules, inbox_override=[args.inbox])
        client = make_client(config)
    except ConfigError as exc:
        return _config_error(exc)
    settings = config.settings
    folder = next(iter(settings.inputs.invoice_batches.values()))
    out_dir = settings.outputs.extract_dir / folder.name
    run_id = datetime.now(timezone.utc).strftime(settings.outputs.run_timestamp_format)
    logger = ExecutionLogger(out_dir / settings.logging.execution_log_file, run_id,
                             root=settings.project_root)
    try:
        run = extract_folder(folder, config, client, logger=logger,
                             on_result=lambda r: print(_describe(r), flush=True))
    except ExtractionError as exc:
        print(f"extraction error: {exc}", file=sys.stderr)
        return 2
    write_results(run.results, out_dir)
    with_issues = sum(1 for r in run.results if r.issues)
    tokens_in = sum(r.usage.input_tokens for r in run.results)
    tokens_out = sum(r.usage.output_tokens for r in run.results)
    print(f"{len(run.results)} document(s), {with_issues} with issues, "
          f"{tokens_in} input / {tokens_out} output tokens. Results in {out_dir}")
    if run.skipped:
        print(f"skipped (not invoices): {', '.join(run.skipped)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
