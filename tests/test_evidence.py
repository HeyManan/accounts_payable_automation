"""The committed evidence (evidence/) is reproducible from the committed cache (cache/).

Replays the evidence sequence in a sandbox (temporary state, runs and reference folders),
with a copy of the repo's committed extraction cache, offline and with no API key, and
compares the four CSVs of each run with evidence/, run ids blanked (they hold the start
time). If this fails after an intended change, regenerate the evidence (README).
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from ap_automation.config import load_config
from ap_automation.core import pipeline as pl
from ap_automation.core.ledger import load_ledger
from tests.test_pipeline import REPO_ROOT, RULES, SETTINGS, ap_run, batch, make_sandbox

EVIDENCE = REPO_ROOT / "evidence"
SEQUENCE = (("batch_01", "batch01"), ("batch_01", "batch01_rerun"), ("batch_02_rerun", "batch02"))
RUN_ID = re.compile(r"\d{8}T\d{6}Z_[A-Za-z0-9_-]+")


def evidence_runs() -> list[Path]:
    runs = sorted(p for p in EVIDENCE.iterdir() if p.is_dir() and RUN_ID.fullmatch(p.name))
    assert [p.name.split("_", 1)[1] for p in runs] == [label for _, label in SEQUENCE]
    return runs


def blank(text: str) -> str:
    return RUN_ID.sub("<run>", text)


@pytest.fixture(scope="module")
def replay(tmp_path_factory) -> list[Path]:
    root = tmp_path_factory.mktemp("evidence")
    settings = make_sandbox(root, seed=False, no_env_file=True)
    config = load_config(settings, RULES)
    shutil.copytree(load_config(SETTINGS, RULES).settings.outputs.cache_dir,
                    config.settings.outputs.cache_dir)
    dirs = []
    for inbox, label in SEQUENCE:
        code, _, stderr = ap_run(settings, batch(config, inbox), label)
        assert code == 0, stderr
        dirs.append(pl.list_runs(config)[-1].run_dir)
    assert len(load_ledger(config.settings.ledger_path).records) == 35
    return dirs


@pytest.mark.snapshot
@pytest.mark.parametrize("n", range(len(SEQUENCE)))
def test_csvs_match_the_committed_evidence(replay, n: int) -> None:
    config = load_config(SETTINGS, RULES)
    expected, actual = evidence_runs()[n], replay[n]
    files = config.settings.outputs.files
    for name in (files.intacct_import, files.entrata_handoff, files.exception_log,
                 files.approvals):
        assert blank((actual / name).read_text(encoding="utf-8")) == \
            blank((expected / name).read_text(encoding="utf-8")), f"{expected.name}/{name}"


def test_evidence_manifests_say_offline_clean_and_no_llm_calls() -> None:
    for run in evidence_runs():
        manifest = pl.Manifest.model_validate_json((run / "manifest.json").read_text())
        assert manifest.status == pl.COMPLETED and manifest.offline
        assert manifest.llm.calls == 0 and manifest.code_version.git_dirty is False


def test_committed_cache_covers_every_batch_invoice(replay) -> None:
    """Every document of the three runs came from the committed cache: no misses."""
    config = load_config(SETTINGS, RULES)
    for run in replay:
        manifest = pl.Manifest.model_validate_json((run / config.settings.outputs.manifest_file)
                                                   .read_text())
        assert manifest.llm.not_extracted == 0
        assert manifest.llm.cache_hits == manifest.counts.documents
