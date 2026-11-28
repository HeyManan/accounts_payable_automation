"""Unseen inbox files: a full pipeline run on a folder with real invoices and bad files.

The inbox holds four real invoices (their extractions are in the seeded cache, one named
in upper case `.PDF`), a scan of a fifth (no text layer), a text file, an empty PDF, a
damaged PDF, a password-protected PDF, a lock file, a hidden file and a subfolder. The run
must finish, enter the real invoices, hold every bad file OTHER with a clear reason, send
the scan to the model as a PDF (a fake client: no API call), and skip only the lock file,
the hidden file and the subfolder. Then the same inbox is run again offline.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ap_automation.config import load_config
from ap_automation.core import pipeline as pl
from ap_automation.core.ledger import load_ledger
from tests import bad_inputs as bad
from tests.test_extract import FakeClient, reply, wire_answer
from tests.test_pipeline import RULES, Run, ap_run, batch, make_sandbox

REAL = {"APINBOX_0002.pdf": "APINBOX_0002.pdf", "APINBOX_0003.pdf": "APINBOX_0003.pdf",
        "APINBOX_0008.pdf": "APINBOX_0008.pdf", "APINBOX_0010.pdf": "APINBOX_0010.PDF"}
SCAN = "APINBOX_0005_scan.pdf"
BAD = {
    "remittance_note.txt": "not a PDF: 'remittance_note.txt' is a .txt file",
    "empty.pdf": "empty file (0 bytes)",
    "damaged.pdf": "the PDF is damaged and cannot be read",
    "locked.pdf": "the PDF is password-protected",
}
SKIPPED = [".DS_Store", "archive/", "~$APINBOX_0002.pdf"]


def make_inbox(folder: Path, batch01: Path) -> Path:
    folder.mkdir()
    for source, name in REAL.items():
        shutil.copyfile(batch01 / source, folder / name)
    bad.make_scan(batch01 / "APINBOX_0005.pdf", folder / SCAN)
    bad.make_not_pdf(folder / "remittance_note.txt")
    bad.make_empty(folder / "empty.pdf")
    bad.make_damaged(folder / "damaged.pdf")
    bad.make_password_protected(folder / "locked.pdf")
    (folder / ".DS_Store").write_bytes(b"\x00")
    (folder / "~$APINBOX_0002.pdf").write_bytes(b"lock")
    (folder / "archive").mkdir()
    shutil.copyfile(batch01 / "APINBOX_0001.pdf", folder / "archive" / "APINBOX_0001.pdf")
    return folder


@pytest.fixture(scope="module")
def mixed(tmp_path_factory) -> dict[str, object]:
    root = tmp_path_factory.mktemp("mixed")
    settings = make_sandbox(root / "sandbox", no_env_file=True)
    config = load_config(settings, RULES)
    inbox = make_inbox(root / "inbox", batch(config, "batch_01"))
    client = FakeClient(reply(wire_answer("APINBOX_0005")))   # answers the scan only
    result = pl.run_pipeline(config, inbox, pl.ConfigFiles(settings, RULES), label="mixed",
                             client=client)
    run1 = Run(result.run_dir, result.manifest, load_ledger(config.settings.ledger_path).records,
               "", config)
    code, stdout, stderr = ap_run(settings, inbox, "mixed_rerun")   # --offline
    assert code == 0, stderr
    listing = pl.list_runs(config)[-1]
    run2 = Run(listing.run_dir, listing.manifest,
               load_ledger(config.settings.ledger_path).records, stdout, config)
    return {"client": client, "run1": run1, "run2": run2, "config": config}


def test_run_completes_and_skips_only_lock_hidden_and_folders(mixed) -> None:
    m = mixed["run1"].manifest
    assert m.status == pl.COMPLETED
    assert m.skipped_files == SKIPPED
    assert sorted(i.file for i in m.inputs) == sorted([*REAL.values(), SCAN, *BAD])
    assert m.counts.documents == len(REAL) + 1 + len(BAD)


@pytest.mark.snapshot
def test_real_invoices_are_entered(mixed) -> None:
    run = mixed["run1"]
    assert run.intacct_docs() == ["APINBOX_0002", "APINBOX_0003", "APINBOX_0010"]
    assert [r["SUPDOC_ID"] for r in run.entrata()] == ["APINBOX_0008"]
    assert run.manifest.counts.entered == len(REAL)


def test_every_bad_file_is_held_other_with_its_reason(mixed) -> None:
    run = mixed["run1"]
    cols = run.config.settings.reports.exception_log_columns
    other = run.config.rules.exception_codes.other.code
    rows = {r[cols["source_file"]]: r for r in run.exceptions().values()}
    for name, reason in BAD.items():
        row = rows[name]
        assert row[cols["status"]] == "HOLD" and row[cols["exception_codes"]] == other
        assert reason in row[cols["reasons"]]
        assert row[cols["confidence"]] == "low"
        assert row[cols["primary_route"]] == run.config.rules.exception_codes.other.route


def test_scan_is_sent_as_a_pdf_and_held_for_review(mixed) -> None:
    run, client = mixed["run1"], mixed["client"]
    (request,) = client.calls
    assert [b["type"] for b in request["messages"][0]["content"]] == ["document"]
    assert run.manifest.llm.calls == 1 and run.manifest.llm.scanned == 1
    assert run.manifest.llm.cache_hits == len(REAL)
    cols = run.config.settings.reports.exception_log_columns
    row = run.exceptions()[Path(SCAN).stem]
    assert row[cols["exception_codes"]] == run.config.rules.exception_codes.other.code
    assert "scanned PDF with no text layer" in row[cols["reasons"]]
    assert row[cols["invoice_no"]] == "CSS-88502"   # read from the image, shown for review


@pytest.mark.snapshot
def test_every_document_gets_a_ledger_record(mixed) -> None:
    run = mixed["run1"]
    assert len(run.ledger) == run.manifest.counts.documents
    assert run.manifest.ledger.held_added == len(BAD) + 1


@pytest.mark.snapshot
def test_rerun_offline_enters_nothing_and_holds_the_same_files(mixed) -> None:
    run = mixed["run2"]
    assert run.intacct() == [] and run.entrata() == []
    held = run.held()
    dup = run.config.rules.exception_codes.duplicate.code
    assert all(held[Path(name).stem] == [dup] for name in REAL.values())
    cols = run.config.settings.reports.exception_log_columns
    other = run.config.rules.exception_codes.other.code
    for name, reason in BAD.items():
        assert held[Path(name).stem] == [other]
        assert reason in run.exceptions()[Path(name).stem][cols["reasons"]]
    # The scan comes from the cache (stored under input mode pdf): no call, still held,
    # and noted as held before (it has an extraction to compare, the bad files do not).
    assert run.manifest.llm.calls == 0 and run.manifest.llm.scanned == 1
    assert held[Path(SCAN).stem] == [other]
    assert "scanned PDF" in run.reasons("0005_scan")
    assert "previously held in run" in run.reasons("0005_scan")
