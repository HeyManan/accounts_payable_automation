"""The committed extraction fixtures (tests/fixtures/extracted/): one live ap-extract result per
invoice in Batch 01 and Batch 02. Later tasks test end to end from these without the API.

These tests check that the fixtures exist, match the PDFs and the current prompt and checks,
and hold the values verified by eye in Task 5.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from ap_automation.config import Config, load_config
from ap_automation.core.extract import (
    ExtractionResult,
    check_invoice,
    file_sha256,
    load_prompt,
    read_pdf_text,
    render_text,
)
from ap_automation.models import ExtractedInvoice

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "extracted"


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(REPO_ROOT / "config" / "settings.yaml", REPO_ROOT / "config" / "rules.yaml")


def _pdfs(config: Config) -> list[Path]:
    inputs = config.settings.inputs
    return sorted(
        p for folder in inputs.invoice_batches.values() for p in folder.glob(inputs.invoice_glob)
        if not p.name.startswith(tuple(inputs.ignore_file_prefixes))
    )


def _load(name: str) -> ExtractionResult:
    return ExtractionResult.model_validate_json((FIXTURES / f"{name}.json").read_text())


def inv(name: str) -> ExtractedInvoice:
    result = _load(f"APINBOX_{name}")
    assert result.invoice is not None
    return result.invoice


def test_one_fixture_per_invoice(config: Config) -> None:
    pdfs = _pdfs(config)
    assert len(pdfs) == 20
    assert sorted(p.stem for p in pdfs) == sorted(p.stem for p in FIXTURES.glob("*.json"))


def test_fixtures_match_the_pdfs_and_pass_the_checks(config: Config) -> None:
    prompt_hash = load_prompt(config.settings.llm).sha256
    for path in _pdfs(config):
        result = _load(path.stem)
        assert result.invoice is not None, path.name
        assert result.source_file == result.invoice.source_file == path.name
        assert result.source_sha256 == result.invoice.source_sha256 == file_sha256(path)
        assert result.model == config.settings.llm.model
        # Answered by the configured model itself, never by a refusal fallback, so the
        # fixtures stay valid with llm.fallbacks off (it is not part of the cache key).
        assert result.served_model == config.settings.llm.model, path.name
        # Regenerate the fixtures (ap-extract) when the prompt changes.
        assert result.prompt_hash == prompt_hash, f"{path.name} was made with another prompt"
        assert result.issues == []
        assert check_invoice(result.invoice, render_text(read_pdf_text(path))) == [], path.name


def test_0003_conditional_waiver_attached() -> None:
    i = inv("0003")
    assert i.doc_type == "pay_application"
    assert i.lien_waiver_attached is True
    assert i.lien_waiver_type is not None and "conditional" in i.lien_waiver_type.casefold()
    assert i.lien_waiver_amount == Decimal("133650.00")
    assert str(i.lien_waiver_through_date) == "2026-09-30"


def test_0004_and_0012_have_no_reference() -> None:
    assert inv("0004").reference_raw is None
    assert inv("0012").reference_raw is None


def test_0006_payment_instruction_change() -> None:
    i = inv("0006")
    assert i.payment_instruction_change is True
    assert i.vendor.bank_account_last4 == "9930"
    assert i.payment_instruction_text is not None and "9930" in i.payment_instruction_text
    assert i.vendor.remit_to is not None and "9 Commerce Ct" in i.vendor.remit_to


def test_0008_wrapped_description_is_one_line() -> None:
    (line,) = inv("0008").lines
    assert line.description is not None and line.description.endswith("chemicals")


def test_0009_change_order_line_and_no_waiver() -> None:
    i = inv("0009")
    assert i.pay_app is not None
    assert [ln.change_order_ref for ln in i.pay_app.lines if ln.change_order_ref] == ["Change Order 2"]
    assert i.lien_waiver_attached is False


def test_0010_four_lines_and_tax() -> None:
    i = inv("0010")
    assert len(i.lines) == 4
    assert i.tax_amount == Decimal("523.60")


def test_0011_credit_memo() -> None:
    i = inv("0011")
    assert i.doc_type == "credit_memo"
    assert i.total == Decimal("-2160.00")
    assert i.original_invoice_ref == "PBS-603977"


def test_0013_waiver_to_follow_is_not_attached() -> None:
    i = inv("0013")
    assert i.lien_waiver_attached is False
    assert i.lien_waiver_amount is None


def test_0014_bill_to() -> None:
    assert inv("0014").bill_to_name == "Hillpointe, LLC"


def test_0015_invoice_number_as_printed() -> None:
    assert inv("0015").invoice_no == "INV-20417"


def test_0017_and_0020_stamps() -> None:
    assert inv("0017").stamps == ["REPRINT"]
    assert inv("0020").stamps == ["PAST DUE"]
    assert inv("0017").revised is False


def test_0018_revised_invoice() -> None:
    i = inv("0018")
    assert i.revised is True
    assert i.replaces_invoice_no == "HPA-31877"
    assert i.reference_raw == "PO241088-022"


def test_0019_is_a_byte_identical_resend_of_0003() -> None:
    first, again = _load("APINBOX_0003"), _load("APINBOX_0019")
    assert first.source_sha256 == again.source_sha256
    assert again.cache_hit and again.attempts == 0
    assert first.invoice is not None and again.invoice is not None
    assert again.invoice.model_dump(exclude={"source_file"}) == \
        first.invoice.model_dump(exclude={"source_file"})
