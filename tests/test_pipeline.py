"""End-to-end tests of the pipeline and the CLI (core/pipeline.py, cli.py). No API calls.

Each test runs against a sandbox: a copy of settings.yaml whose state, runs, cache and
reference folders are temporary, with the cache seeded from tests/fixtures/extracted/. The
inbox is the real input batch folders. Every run is --offline, so a cache miss would be a
hold, never an API call.

The demo sequence: run 1 Batch 01, run 2 Batch 01 again, run 3 Batch 02.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from ap_automation import cli
from ap_automation.config import Config, ConfigError, load_config
from ap_automation.core import coding as cd
from ap_automation.core import outputs as out
from ap_automation.core import pipeline as pl
from ap_automation.core.extract import (
    ExtractionResult,
    cache_path,
    extract_invoice,
    llm_schema,
    load_prompt,
    schema_hash,
)
from ap_automation.core.ledger import load_ledger
from ap_automation.core.po_index import file_sha256
from ap_automation.models import LedgerRecord

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "extracted"
SANDBOX_DIRS = ("runs_dir", "state_dir", "cache_dir", "reference_dir", "extract_dir")


# ---------------------------------------------------------------------------
# Sandbox and helpers
# ---------------------------------------------------------------------------


def make_sandbox(root: Path, seed: bool = True, skip: Sequence[str] = (),
                 no_env_file: bool = False, **output_changes: str) -> Path:
    """A settings.yaml using the repo's inputs and temporary output folders. Returns its
    path. With `seed`, the cache holds every fixture under the current cache key, except
    the files named in `skip` (e.g. "APINBOX_0003"). With `no_env_file`, the .env file is
    one that does not exist, so no API key is loaded from it."""
    raw = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    raw["project_root"] = str(REPO_ROOT)
    if no_env_file:
        raw["env_file"] = str(root / "missing.env")
    for key in SANDBOX_DIRS:
        raw["outputs"][key] = str(root / key)
    raw["outputs"].update(output_changes)
    root.mkdir(parents=True, exist_ok=True)
    settings = root / "settings.yaml"
    settings.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    if seed:
        config = load_config(settings, RULES)
        llm = config.settings.llm
        prompt_hash, schema_sha = load_prompt(llm).sha256, schema_hash(llm_schema())
        for fixture in sorted(FIXTURES.glob("*.json")):
            if fixture.stem in skip:
                continue
            result = ExtractionResult.model_validate_json(fixture.read_text(encoding="utf-8"))
            target = cache_path(config.settings.outputs.cache_dir, result.source_sha256,
                                llm.model, prompt_hash, llm.input_mode, schema_sha)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
    return settings


def batch(config: Config, name: str) -> Path:
    return config.settings.inputs.invoice_batches[name]


def run_cli(main, *args: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(args))
    return code, stdout.getvalue(), stderr.getvalue()


def ap_run(settings: Path, inbox: Path, label: str, *extra: str) -> tuple[int, str, str]:
    return run_cli(cli.main, "--inbox", str(inbox), "--label", label, "--settings",
                   str(settings), "--rules", str(RULES), "--offline", *extra)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def header(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as fh:
        return next(csv.reader(fh))


def doc(name: str) -> str:
    return f"APINBOX_{name}"


@dataclass
class Run:
    run_dir: Path
    manifest: pl.Manifest
    ledger: list[LedgerRecord]   # the whole ledger after this run
    stdout: str
    config: Config

    def file(self, key: str) -> Path:
        return self.run_dir / getattr(self.config.settings.outputs.files, key)

    def intacct(self) -> list[dict[str, str]]:
        return read_csv(self.file("intacct_import"))

    def entrata(self) -> list[dict[str, str]]:
        return read_csv(self.file("entrata_handoff"))

    def exceptions(self) -> dict[str, dict[str, str]]:
        """File stem -> exception log row."""
        cols = self.config.settings.reports.exception_log_columns
        return {Path(r[cols["source_file"]]).stem: r
                for r in read_csv(self.file("exception_log"))}

    def held(self) -> dict[str, list[str]]:
        cols = self.config.settings.reports.exception_log_columns
        sep = self.config.settings.reports.list_separator
        return {k: r[cols["exception_codes"]].split(sep) for k, r in self.exceptions().items()
                if r[cols["status"]] == out.HOLD}

    def reasons(self, name: str) -> str:
        cols = self.config.settings.reports.exception_log_columns
        return self.exceptions()[doc(name)][cols["reasons"]]

    def intacct_docs(self) -> list[str]:
        return list(dict.fromkeys(r["SUPDOC_ID"] for r in self.intacct()))


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> dict[str, object]:
    root = tmp_path_factory.mktemp("demo")
    settings = make_sandbox(root)
    config = load_config(settings, RULES)
    runs: list[Run] = []
    for inbox, label in (("batch_01", "batch01"), ("batch_01", "batch01_rerun"),
                         ("batch_02_rerun", "batch02")):
        code, stdout, stderr = ap_run(settings, batch(config, inbox), label)
        assert code == 0, stderr
        listing = pl.list_runs(config)[-1]
        assert listing.manifest is not None and listing.manifest.label == label
        runs.append(Run(listing.run_dir, listing.manifest,
                        load_ledger(config.settings.ledger_path).records, stdout, config))
    return {"settings": settings, "config": config, "runs": runs}


@pytest.fixture(scope="module")
def run1(demo) -> Run:
    return demo["runs"][0]


@pytest.fixture(scope="module")
def run2(demo) -> Run:
    return demo["runs"][1]


@pytest.fixture(scope="module")
def run3(demo) -> Run:
    return demo["runs"][2]


B01 = [f"{n:04d}" for n in range(1, 16)]
B02 = [f"{n:04d}" for n in range(16, 21)]
RUN1_INTACCT = ["0002", "0003", "0005", "0010", "0011", "0014"]
RUN1_ENTERED = sorted(RUN1_INTACCT + ["0008"])
RUN1_HELD = {"0001": ["OVERPO"], "0004": ["NEWVEND", "OTHER"], "0006": ["BANKCHG"],
             "0007": ["DUP"], "0009": ["UNAPPCO", "LIEN"], "0012": ["NOPO"],
             "0013": ["LIEN", "COI"], "0015": ["DUP"]}
RUN2_DUP = ["0002", "0003", "0005", "0007", "0008", "0010", "0011", "0014", "0015"]
RUN2_STILL_HELD = {k: v for k, v in RUN1_HELD.items() if "DUP" not in v}


# ---------------------------------------------------------------------------
# Run 1: Batch 01
# ---------------------------------------------------------------------------


@pytest.mark.snapshot
def test_run1_intacct_bills(run1) -> None:
    assert run1.intacct_docs() == [doc(n) for n in RUN1_INTACCT]
    assert len(run1.intacct()) == 11


def test_run1_entrata(run1) -> None:
    assert [r["SUPDOC_ID"] for r in run1.entrata()] == [doc("0008")]


@pytest.mark.snapshot
def test_run1_holds(run1) -> None:
    assert run1.held() == {doc(k): v for k, v in RUN1_HELD.items()}


@pytest.mark.snapshot
def test_run1_reasons(run1) -> None:
    assert "over the PO by $3,552.07" in run1.reasons("0001")
    assert "PO241088-022" in run1.reasons("0012")
    assert "AP-260922" in run1.reasons("0007")      # in the bill history
    assert "AP-260917" in run1.reasons("0015")


def test_run1_info_0014_bill_to_correction(run1) -> None:
    cols = run1.config.settings.reports.exception_log_columns
    info = {k: r for k, r in run1.exceptions().items() if r[cols["status"]] == out.INFO}
    assert list(info) == [doc("0014")]
    assert "bill-to correction" in info[doc("0014")][cols["reasons"]]


@pytest.mark.snapshot
def test_run1_ledger(run1) -> None:
    assert [r.supdoc_id for r in run1.ledger] == [doc(n) for n in B01]
    entered = sorted(r.supdoc_id for r in run1.ledger if r.status == "ENTERED")
    assert entered == [doc(n) for n in RUN1_ENTERED]
    held = {r.supdoc_id: r.hold_codes for r in run1.ledger if r.status == "HELD"}
    assert held == {doc(k): v for k, v in RUN1_HELD.items()}
    assert {r.run_id for r in run1.ledger} == {run1.manifest.run_id}


def test_run1_entered_records_carry_what_they_billed(run1) -> None:
    by_doc = {r.supdoc_id: r for r in run1.ledger}
    pay_app = by_doc[doc("0003")]
    assert [(b.doc_no, str(b.amount)) for b in pay_app.billed_against] == [
        ("SC2410315-03", "133650.00")]
    assert (str(pay_app.gross_amount), str(pay_app.retainage)) == ("148500.00", "-14850.00")
    credit = by_doc[doc("0011")]
    assert credit.amount < 0 and credit.billed_against[0].amount == credit.amount


# ---------------------------------------------------------------------------
# Run 2: Batch 01 again
# ---------------------------------------------------------------------------


def test_run2_enters_nothing(run2, config_headers) -> None:
    intacct, entrata = run2.file("intacct_import"), run2.file("entrata_handoff")
    assert run2.intacct() == [] and run2.entrata() == []
    assert header(intacct) == config_headers["intacct"]
    assert header(entrata) == config_headers["entrata"]


@pytest.fixture(scope="module")
def config_headers(run1) -> dict[str, list[str]]:
    return {"intacct": header(run1.file("intacct_import")),
            "entrata": header(run1.file("entrata_handoff"))}


@pytest.mark.snapshot
def test_run2_duplicates(run2) -> None:
    held = run2.held()
    assert sorted(k for k, v in held.items() if "DUP" in v) == [doc(n) for n in RUN2_DUP]
    for n in ["0002", "0003", "0005", "0008", "0010", "0011", "0014"]:
        assert f"run {run2.ledger[0].run_id} from {doc(n)}" in run2.reasons(n), n


@pytest.mark.snapshot
def test_run2_still_held_with_previously_held_note(run2, run1) -> None:
    held = run2.held()
    for n, codes in RUN2_STILL_HELD.items():
        assert held[doc(n)] == codes, n
        assert f"previously held in run {run1.manifest.run_id}" in run2.reasons(n), n


@pytest.mark.snapshot
def test_run2_0001_counts_the_0011_credit(run2) -> None:
    assert "over the PO by $1,392.07" in run2.reasons("0001")


def test_run2_ledger(run2, run1) -> None:
    added = run2.ledger[len(run1.ledger):]
    assert [r.supdoc_id for r in added] == [doc(n) for n in B01]
    assert {r.status for r in added} == {"HELD"}
    assert {r.run_id for r in added} == {run2.manifest.run_id}
    assert run2.ledger[:len(run1.ledger)] == run1.ledger   # append-only


# ---------------------------------------------------------------------------
# Run 3: Batch 02
# ---------------------------------------------------------------------------


def test_run3_intacct(run3) -> None:
    assert run3.intacct_docs() == [doc("0016"), doc("0018")]
    assert run3.entrata() == []


@pytest.mark.snapshot
def test_run3_duplicates_of_run1(run3) -> None:
    assert run3.held() == {doc(n): ["DUP"] for n in ("0017", "0019", "0020")}
    for dup, original in (("0017", "0010"), ("0019", "0003"), ("0020", "0005")):
        assert f"from {doc(original)}" in run3.reasons(dup), dup


def test_run3_ledger(run3, run2) -> None:
    added = run3.ledger[len(run2.ledger):]
    assert [(r.supdoc_id, r.status) for r in added] == [
        (doc("0016"), "ENTERED"), (doc("0017"), "HELD"), (doc("0018"), "ENTERED"),
        (doc("0019"), "HELD"), (doc("0020"), "HELD")]


# ---------------------------------------------------------------------------
# Manifests, CLI summary, ap-runs
# ---------------------------------------------------------------------------


@pytest.mark.snapshot
@pytest.mark.parametrize("index, docs, intacct, lines, entrata, held, dup, added", [
    (0, B01, 6, 11, 1, 8, 2, 15),
    (1, B01, 0, 0, 0, 15, 9, 15),
    (2, B02, 2, 2, 0, 3, 3, 5),
])
def test_manifest_counts(demo, index, docs, intacct, lines, entrata, held, dup, added) -> None:
    m: pl.Manifest = demo["runs"][index].manifest
    assert m.status == pl.COMPLETED and m.error is None and m.offline
    c = m.counts
    assert (c.documents, c.intacct_bills, c.intacct_lines, c.entrata_documents, c.held,
            c.duplicates) == (len(docs), intacct, lines, entrata, held, dup)
    assert c.entered + c.held == c.documents
    assert m.ledger.records_added == added
    assert m.ledger.entered_added == c.entered and m.ledger.held_added == c.held
    assert (m.llm.calls, m.llm.cache_hits, m.llm.input_tokens) == (0, len(docs), 0)
    assert m.files == list(demo["config"].settings.outputs.files.model_dump().values())


@pytest.mark.snapshot
def test_manifest_held_by_code_and_info(run1, run2) -> None:
    assert run1.manifest.counts.held_by_code == {
        "NEWVEND": 1, "BANKCHG": 1, "DUP": 2, "NOPO": 1, "UNAPPCO": 1, "LIEN": 2, "COI": 1,
        "OVERPO": 1, "OTHER": 1}
    assert (run1.manifest.counts.info_notes, run1.manifest.counts.info_rows) == (1, 1)
    assert run2.manifest.counts.info_rows == 0


def test_manifest_hashes(demo, run1) -> None:
    m, config = run1.manifest, demo["config"]
    assert m.config.settings_sha256 == file_sha256(demo["settings"])
    assert m.config.rules_sha256 == file_sha256(RULES)
    assert m.config.prompt_hash == load_prompt(config.settings.llm).sha256
    assert m.model == config.settings.llm.model
    inbox = batch(config, "batch_01")
    # Relative to the project root, never an absolute machine path.
    assert m.inbox == inbox.relative_to(config.settings.project_root).as_posix()
    assert [(i.file, i.sha256) for i in m.inputs] == [
        (p.name, file_sha256(p)) for p in sorted(inbox.glob("*.pdf"))]
    assert m.code_version.package_version is not None


def test_manifest_file_is_in_the_run_folder(run1) -> None:
    path = run1.run_dir / run1.config.settings.outputs.manifest_file
    assert pl.Manifest.model_validate_json(path.read_text(encoding="utf-8")) == run1.manifest
    assert run1.run_dir.name == run1.manifest.run_id
    assert run1.manifest.run_id.endswith("_batch01")


@pytest.mark.snapshot
def test_cli_summary_lists_counts_folder_and_files(run1) -> None:
    text = run1.stdout
    assert f"run {run1.manifest.run_id} completed" in text
    assert "Sage Intacct: 6 bill(s), 11 line(s)" in text
    assert str(run1.run_dir) in text
    for name in run1.manifest.files:
        assert name in text


def test_execution_log_has_each_step(run1) -> None:
    log = run1.run_dir / run1.config.settings.logging.execution_log_file
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    steps = [e["step"] for e in events]
    for step in ("run", "reference_load", "po_index_sync", "setup", "extraction", "matching",
                 "rules", "dedupe", "coding", "decision", "outputs", "ledger"):
        assert step in steps, step
    decisions = [e for e in events if e["step"] == pl.STEP_DOCUMENT]
    assert len(decisions) == 15
    assert steps.index("outputs") < steps.index("ledger")
    assert {e["run_id"] for e in events} == {run1.manifest.run_id}


@pytest.mark.snapshot
def test_ap_runs_lists_the_three_runs(demo) -> None:
    code, stdout, _ = run_cli(cli.runs_main, "--settings", str(demo["settings"]),
                              "--rules", str(RULES))
    assert code == 0
    lines = stdout.splitlines()
    assert len(lines) == 4  # header + 3 runs
    for line, run in zip(lines[1:], demo["runs"]):
        assert run.manifest.run_id in line and run.manifest.inbox in line
    assert lines[2].split()[4:8] == ["0", "0", "15", "9"]   # rerun: intacct entrata held dup


# ---------------------------------------------------------------------------
# Failures and edge cases (each with its own sandbox)
# ---------------------------------------------------------------------------


@pytest.fixture
def sandbox(tmp_path) -> tuple[Path, Config]:
    settings = make_sandbox(tmp_path / "sbx")
    return settings, load_config(settings, RULES)


def test_output_validation_failure_writes_no_ledger_records(sandbox, monkeypatch) -> None:
    settings, config = sandbox
    monkeypatch.setattr(out, "validate_bill_lines",
                        lambda *a, **k: ["APINBOX_0002 line 1: planted failure"])
    code, _, stderr = ap_run(settings, batch(config, "batch_01"), "fails")
    assert code == 1
    assert "planted failure" in stderr and "no ledger records were added" in stderr
    assert not config.settings.ledger_path.exists()
    (listing,) = pl.list_runs(config)
    m = listing.manifest
    assert m is not None and m.status == pl.FAILED and "planted failure" in m.error
    assert m.ledger.records_added == 0 and m.files == []
    files = config.settings.outputs.files
    assert not (listing.run_dir / files.intacct_import).exists()


def test_output_failure_keeps_an_existing_ledger(sandbox, monkeypatch) -> None:
    settings, config = sandbox
    assert ap_run(settings, batch(config, "batch_02_rerun"), "first")[0] == 0
    before = config.settings.ledger_path.read_bytes()
    monkeypatch.setattr(out, "validate_bill_lines", lambda *a, **k: ["planted failure"])
    assert ap_run(settings, batch(config, "batch_01"), "second")[0] == 1
    assert config.settings.ledger_path.read_bytes() == before


@pytest.mark.snapshot
def test_unexpected_error_holds_one_document_and_the_rest_process(sandbox, monkeypatch) -> None:
    settings, config = sandbox
    real = pl.match_invoice

    def flaky(inv, *args, **kwargs):
        if inv.source_file == "APINBOX_0003.pdf":
            raise RuntimeError("planted error")
        return real(inv, *args, **kwargs)

    monkeypatch.setattr(pl, "match_invoice", flaky)
    code, _, stderr = ap_run(settings, batch(config, "batch_01"), "flaky")
    assert code == 0, stderr
    (listing,) = pl.list_runs(config)
    run = Run(listing.run_dir, listing.manifest, [], "", config)
    assert run.held()[doc("0003")] == ["OTHER"]
    assert "processing error: RuntimeError: planted error" in run.reasons("0003")
    cols = config.settings.reports.exception_log_columns
    assert run.exceptions()[doc("0003")][cols["confidence"]] == "low"
    assert run.intacct_docs() == [doc(n) for n in RUN1_INTACCT if n != "0003"]
    assert listing.manifest.counts.processing_errors == 1
    records = {r.supdoc_id: r for r in load_ledger(config.settings.ledger_path).records}
    assert len(records) == 15
    assert (records[doc("0003")].status, records[doc("0003")].hold_codes) == ("HELD", ["OTHER"])
    log = (listing.run_dir / config.settings.logging.execution_log_file).read_text()
    assert "Traceback" in log and "planted error" in log


def test_coding_error_becomes_an_other_hold(sandbox, monkeypatch) -> None:
    settings, config = sandbox
    real = cd.code_document

    def refuse(inv, *args, **kwargs):
        if inv.source_file == "APINBOX_0005.pdf":
            raise cd.CodingError("planted: no GL for this line")
        return real(inv, *args, **kwargs)

    monkeypatch.setattr(cd, "code_document", refuse)
    assert ap_run(settings, batch(config, "batch_01"), "coding")[0] == 0
    (listing,) = pl.list_runs(config)
    run = Run(listing.run_dir, listing.manifest, [], "", config)
    assert run.held()[doc("0005")] == ["OTHER"]
    assert "cannot be coded: planted: no GL for this line" in run.reasons("0005")
    assert doc("0005") not in run.intacct_docs()


def test_offline_without_cache_holds_other_and_calls_nothing(tmp_path) -> None:
    settings = make_sandbox(tmp_path / "empty", seed=False)
    config = load_config(settings, RULES)
    code, _, stderr = ap_run(settings, batch(config, "batch_02_rerun"), "nocache")
    assert code == 0, stderr
    (listing,) = pl.list_runs(config)
    run = Run(listing.run_dir, listing.manifest, [], "", config)
    assert run.held() == {doc(n): ["OTHER"] for n in B02}
    assert "not extracted: offline run" in run.reasons("0016")
    m = listing.manifest
    assert (m.llm.calls, m.llm.cache_hits, m.llm.not_extracted) == (0, 0, 5)
    assert {r.status for r in load_ledger(config.settings.ledger_path).records} == {"HELD"}


def test_offline_extraction_uses_the_cache_and_never_the_client(sandbox, tmp_path) -> None:
    _, config = sandbox
    pdf = batch(config, "batch_01") / "APINBOX_0002.pdf"
    hit = extract_invoice(pdf, config, None, offline=True)
    assert hit.cache_hit and hit.invoice is not None and hit.issues == []
    miss = extract_invoice(pdf, config, None, offline=True, cache_dir=tmp_path / "none")
    assert miss.invoice is None and [i.kind for i in miss.issues] == ["offline"]


# ---------------------------------------------------------------------------
# No API key: needed only at the first cache miss
# ---------------------------------------------------------------------------


def no_key_sandbox(root: Path, monkeypatch, skip: Sequence[str] = ()) -> tuple[Path, Config]:
    """A sandbox with no ANTHROPIC_API_KEY anywhere: no .env file, and the variable removed
    from the environment (an earlier load_config may have loaded the repo's .env)."""
    settings = make_sandbox(root, skip=skip, no_env_file=True)
    env = load_config(SETTINGS, RULES).settings.llm.api_key_env
    monkeypatch.delenv(env, raising=False)
    config = load_config(settings, RULES)
    assert config.api_key is None
    return settings, config


def no_api(*args, **kwargs):
    raise AssertionError("the API client must not be made or called")


@pytest.mark.snapshot
def test_fully_cached_run_needs_no_api_key(tmp_path, monkeypatch) -> None:
    settings, config = no_key_sandbox(tmp_path / "nokey", monkeypatch)
    monkeypatch.setattr(pl, "make_client", no_api)
    code, stdout, stderr = run_cli(cli.main, "--inbox", str(batch(config, "batch_01")),
                                   "--label", "nokey", "--settings", str(settings),
                                   "--rules", str(RULES))   # not --offline
    assert code == 0, stderr
    (listing,) = pl.list_runs(config)
    run = Run(listing.run_dir, listing.manifest, [], stdout, config)
    assert not run.manifest.offline
    assert run.intacct_docs() == [doc(n) for n in RUN1_INTACCT]
    assert run.held() == {doc(k): v for k, v in RUN1_HELD.items()}
    assert (run.manifest.llm.calls, run.manifest.llm.cache_hits) == (0, 15)


@pytest.mark.snapshot
def test_cache_miss_without_api_key_holds_only_that_document(tmp_path, monkeypatch) -> None:
    settings, config = no_key_sandbox(tmp_path / "nokey", monkeypatch, skip=[doc("0002")])
    # 0002, not 0003: 0019 has the same bytes as 0003, so its fixture seeds the same entry
    monkeypatch.setattr(pl, "make_client", no_api)
    code, _, stderr = run_cli(cli.main, "--inbox", str(batch(config, "batch_01")),
                              "--label", "nokeymiss", "--settings", str(settings),
                              "--rules", str(RULES))
    assert code == 0, stderr
    (listing,) = pl.list_runs(config)
    run = Run(listing.run_dir, listing.manifest, [], "", config)
    env = config.settings.llm.api_key_env
    assert run.held()[doc("0002")] == ["OTHER"]
    assert f"not extracted: {env} not set" in run.reasons("0002")
    cols = config.settings.reports.exception_log_columns
    assert run.exceptions()[doc("0002")][cols["confidence"]] == "low"
    # the run went on: every other document is decided as in run 1
    assert run.intacct_docs() == [doc(n) for n in RUN1_INTACCT if n != "0002"]
    assert {k: v for k, v in run.held().items() if k != doc("0002")} == {
        doc(k): v for k, v in RUN1_HELD.items()}
    m = run.manifest
    assert (m.llm.calls, m.llm.cache_hits, m.llm.not_extracted) == (0, 14, 1)
    record = {r.supdoc_id: r for r in load_ledger(config.settings.ledger_path).records}
    assert (record[doc("0002")].status, record[doc("0002")].hold_codes) == ("HELD", ["OTHER"])


def test_extraction_without_a_client_uses_the_cache(sandbox, tmp_path) -> None:
    _, config = sandbox
    pdf = batch(config, "batch_01") / "APINBOX_0002.pdf"
    hit = extract_invoice(pdf, config, None)
    assert hit.cache_hit and hit.invoice is not None and hit.issues == []
    miss = extract_invoice(pdf, config, None, cache_dir=tmp_path / "none")
    assert miss.invoice is None and miss.attempts == 0
    assert [i.kind for i in miss.issues] == ["no_api_key"]
    assert miss.issues[0].message.startswith(
        f"not extracted: {config.settings.llm.api_key_env} not set")


def test_run_folder_is_never_reused(sandbox) -> None:
    settings, config = sandbox
    fixed = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    files = pl.ConfigFiles(settings, RULES)
    inbox = batch(config, "batch_02_rerun")
    first = pl.run_pipeline(config, inbox, files, label="same", offline=True,
                            clock=lambda: fixed)
    assert first.run_id == "20261127T120000Z_same"
    before = sorted(p.name for p in first.run_dir.iterdir())
    records = len(load_ledger(config.settings.ledger_path).records)
    with pytest.raises(pl.RunStopped, match="already exists"):
        pl.run_pipeline(config, inbox, files, label="same", offline=True, clock=lambda: fixed)
    assert sorted(p.name for p in first.run_dir.iterdir()) == before
    assert len(load_ledger(config.settings.ledger_path).records) == records


def test_default_label_is_the_inbox_folder_name(sandbox) -> None:
    settings, config = sandbox
    inbox = batch(config, "batch_02_rerun")
    result = pl.run_pipeline(config, inbox, pl.ConfigFiles(settings, RULES), offline=True)
    assert result.manifest.label == inbox.name
    assert result.run_id.endswith(f"_{inbox.name}")


def test_bad_label_is_a_config_error(sandbox) -> None:
    settings, config = sandbox
    code, _, stderr = ap_run(settings, batch(config, "batch_01"), "../escape")
    assert code == 2 and "run label" in stderr
    assert not config.settings.outputs.runs_dir.exists()


def test_unreadable_ledger_stops_the_run(sandbox) -> None:
    settings, config = sandbox
    path = config.settings.ledger_path
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    code, _, stderr = ap_run(settings, batch(config, "batch_01"), "badledger")
    assert code == 1 and "cannot be read" in stderr
    assert path.read_text(encoding="utf-8") == "{not json"
    (listing,) = pl.list_runs(config)
    assert listing.manifest is not None and listing.manifest.status == pl.FAILED
    assert listing.manifest.counts.documents == 0


def test_run_id_format_must_have_both_placeholders(tmp_path) -> None:
    settings = make_sandbox(tmp_path / "cfg", seed=False, run_id_format="{timestamp}")
    with pytest.raises(ConfigError, match="run_id_format"):
        load_config(settings, RULES)


def test_manifest_file_must_not_be_an_output_name(tmp_path) -> None:
    raw = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    name = raw["outputs"]["files"]["approvals"]
    settings = make_sandbox(tmp_path / "cfg", seed=False, manifest_file=name)
    with pytest.raises(ConfigError, match="manifest_file"):
        load_config(settings, RULES)


# ---------------------------------------------------------------------------
# ap-reset-state
# ---------------------------------------------------------------------------


def test_reset_without_confirm_does_nothing(sandbox) -> None:
    settings, config = sandbox
    assert ap_run(settings, batch(config, "batch_02_rerun"), "keep")[0] == 0
    ledger = config.settings.ledger_path
    before = ledger.read_bytes()
    state_files = sorted(p.name for p in ledger.parent.iterdir())
    code, _, stderr = run_cli(cli.reset_main, "--settings", str(settings), "--rules", str(RULES))
    assert code == 1 and "--confirm" in stderr
    assert ledger.read_bytes() == before
    assert sorted(p.name for p in ledger.parent.iterdir()) == state_files


def test_reset_with_confirm_keeps_a_backup_and_nothing_else_changes(sandbox) -> None:
    settings, config = sandbox
    assert ap_run(settings, batch(config, "batch_02_rerun"), "before")[0] == 0
    outputs = config.settings.outputs
    ledger = config.settings.ledger_path
    before = ledger.read_bytes()
    cache = sorted(p.name for p in outputs.cache_dir.iterdir())
    runs = sorted(p.name for p in outputs.runs_dir.iterdir())
    code, stdout, _ = run_cli(cli.reset_main, "--confirm", "--settings", str(settings),
                              "--rules", str(RULES))
    assert code == 0 and "ledger reset" in stdout
    assert not ledger.exists()
    (backup,) = [p for p in ledger.parent.iterdir() if p != ledger]
    assert backup.read_bytes() == before
    assert sorted(p.name for p in outputs.cache_dir.iterdir()) == cache
    assert sorted(p.name for p in outputs.runs_dir.iterdir()) == runs
    # after the reset, Batch 02 is entered again from the bill history only
    assert ap_run(settings, batch(config, "batch_02_rerun"), "after")[0] == 0
    entered = [r.supdoc_id for r in load_ledger(ledger).records if r.status == "ENTERED"]
    assert entered


def test_ap_runs_with_no_runs(sandbox) -> None:
    settings, _ = sandbox
    code, stdout, _ = run_cli(cli.runs_main, "--settings", str(settings), "--rules", str(RULES))
    assert code == 0 and "no runs" in stdout
