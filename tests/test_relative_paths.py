"""No absolute machine path in what a run writes: manifests, execution logs and reports.

Checked on the committed evidence, and on runs made in a temporary copy of the project
(config, inputs, prompts, cache): a normal run, a mixed inbox of unreadable files and a
scan, and a run that stops on a corrupt ledger (its error message is in the manifest).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from ap_automation import cli
from ap_automation.log import relative_path, relativize
from tests import bad_inputs as bad
from tests.test_pipeline import REPO_ROOT, run_cli

EVIDENCE = REPO_ROOT / "evidence"
# An absolute path: starts with "/" or a drive letter, or a typical absolute folder inside text.
_ABSOLUTE = re.compile(r"^(?:/|[A-Za-z]:[\\/])|(?<![\w.~])/(?:Users|home|private|var|tmp|opt|"
                       r"Volumes|root|mnt)/|[A-Za-z]:\\")


def absolute_paths(value: Any, where: str = "") -> list[str]:
    """`where: value` for every string in a JSON value that is or contains an absolute path."""
    if isinstance(value, dict):
        return [h for k, v in value.items() for h in absolute_paths(v, f"{where}.{k}")]
    if isinstance(value, list):
        return [h for i, v in enumerate(value) for h in absolute_paths(v, f"{where}[{i}]")]
    if isinstance(value, str) and (_ABSOLUTE.search(value) or str(REPO_ROOT) in value):
        return [f"{where}: {value[:120]}"]
    return []


def run_outputs(run_dir: Path) -> list[str]:
    """Absolute paths in a run folder's manifest, execution log and CSV reports."""
    hits = []
    for path in sorted(run_dir.iterdir()):
        if path.suffix == ".json":
            hits += absolute_paths(json.loads(path.read_text(encoding="utf-8")), path.name)
        elif path.suffix == ".jsonl":
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                hits += absolute_paths(json.loads(line), f"{path.name}:{n}")
        elif path.suffix == ".csv":
            hits += absolute_paths(path.read_text(encoding="utf-8").splitlines(), path.name)
    return hits


def test_the_check_catches_an_absolute_path() -> None:
    assert absolute_paths({"inbox": "/Users/someone/project/input_batches"})
    assert absolute_paths(["run stopped: cannot read /private/var/x/ledger.json"])
    assert absolute_paths({"a": {"b": "C:\\Users\\x\\ledger.json"}})
    assert absolute_paths({"error": f"file not found: {REPO_ROOT / 'state'}"})
    assert not absolute_paths({"inbox": "input_batches/Invoice_Batch_01",
                               "route": "Project Manager; return to subcontractor",
                               "code": "03300 / S", "bill_to": "x c/o Hillpointe", "up": "../x"})


def test_relative_path_and_relativize(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    assert relative_path(root / "state" / "ledger.json", root) == "state/ledger.json"
    assert relative_path(root, root) == "."
    assert relative_path("runs/x", root) == "runs/x"
    assert relative_path(tmp_path / "elsewhere" / "inbox", root) == "../elsewhere/inbox"
    assert relativize({"p": root / "a", "msg": f"cannot read {root}/state/ledger.json",
                       "n": 3}, root) == {"p": "a", "msg": "cannot read state/ledger.json", "n": 3}


@pytest.mark.parametrize("run_dir", sorted(p for p in EVIDENCE.iterdir() if p.is_dir()
                                           and (p / "manifest.json").is_file()),
                         ids=lambda p: p.name)
def test_evidence_has_no_absolute_path(run_dir: Path) -> None:
    assert run_outputs(run_dir) == []


def test_evidence_ledgers_have_no_absolute_path() -> None:
    for path in sorted((EVIDENCE / "ledger").glob("*.json")):
        assert absolute_paths(json.loads(path.read_text(encoding="utf-8")), path.name) == []


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    """A copy of the project with the committed settings (project_root `..`)."""
    root = tmp_path_factory.mktemp("copy") / "project"
    for part in ("config", "ground_truth", "input_batches", "cache", "src/ap_automation/prompts"):
        shutil.copytree(REPO_ROOT / part, root / part)
    (root / ".env").write_text("", encoding="utf-8")   # no key from the developer's .env
    return root


def ap_run(project: Path, inbox: Path, label: str) -> tuple[int, str]:
    code, _, stderr = run_cli(cli.main, "--inbox", str(inbox), "--label", label, "--offline",
                              "--settings", str(project / "config" / "settings.yaml"),
                              "--rules", str(project / "config" / "rules.yaml"))
    return code, stderr


def only_run(project: Path, label: str) -> Path:
    (run_dir,) = (project / "runs").glob(f"*_{label}")
    return run_dir


def test_a_run_writes_no_absolute_path(project: Path) -> None:
    code, stderr = ap_run(project, project / "input_batches" / "Invoice_Batch_01", "b01")
    assert code == 0, stderr
    run_dir = only_run(project, "b01")
    assert run_outputs(run_dir) == []
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["inbox"] == "input_batches/Invoice_Batch_01"
    assert manifest["ledger"]["path"] == "state/ledger.json"
    assert manifest["config"]["settings_file"] == "config/settings.yaml"


def test_unreadable_files_write_no_absolute_path(project: Path) -> None:
    inbox = project / "inbox_mixed"
    inbox.mkdir()
    source = project / "input_batches" / "Invoice_Batch_01"
    shutil.copyfile(source / "APINBOX_0002.pdf", inbox / "APINBOX_0002.pdf")
    bad.make_scan(source / "APINBOX_0005.pdf", inbox / "scan.pdf")
    bad.make_not_pdf(inbox / "note.txt")
    bad.make_empty(inbox / "empty.pdf")
    bad.make_damaged(inbox / "damaged.pdf")
    bad.make_password_protected(inbox / "locked.pdf")
    code, stderr = ap_run(project, inbox, "mixed")
    assert code == 0, stderr
    assert run_outputs(only_run(project, "mixed")) == []


def test_a_stopped_run_writes_no_absolute_path(project: Path) -> None:
    ledger = project / "state" / "ledger.json"
    saved = ledger.read_bytes() if ledger.exists() else None
    ledger.parent.mkdir(exist_ok=True)
    ledger.write_text("{ not a ledger", encoding="utf-8")
    try:
        code, _ = ap_run(project, project / "input_batches" / "Invoice_Batch_02_Rerun", "stop")
    finally:
        if saved is None:
            ledger.unlink()
        else:
            ledger.write_bytes(saved)
    assert code == 1
    run_dir = only_run(project, "stop")
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "failed" and "state/ledger.json" in manifest["error"]
    assert run_outputs(run_dir) == []
