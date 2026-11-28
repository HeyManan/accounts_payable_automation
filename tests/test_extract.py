"""Tests for LLM extraction (core/extract.py). No test calls the API: a fake client is injected."""

from __future__ import annotations

import base64
import json
import shutil
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from ap_automation import cli
from ap_automation.config import Config, load_config
from ap_automation.core import extract as ex
from ap_automation.core.extract import (
    ExtractionError,
    ExtractionResult,
    check_arithmetic,
    check_grounding,
    check_lien_waiver,
    check_pay_app,
    count_union_params,
    extract_folder,
    extract_invoice,
    llm_schema,
    load_prompt,
    printed_amounts,
    read_pdf_text,
    render_text,
)
from ap_automation.log import ExecutionLogger
from ap_automation.models import ExtractedInvoice
from tests import bad_inputs as bad

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "extracted"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def config() -> Config:
    return load_config(SETTINGS, RULES)


def with_llm(config: Config, **changes: Any) -> Config:
    llm = config.settings.llm.model_copy(update=changes)
    return config.model_copy(update={"settings": config.settings.model_copy(update={"llm": llm})})


def pdf(config: Config, name: str) -> Path:
    for folder in config.settings.inputs.invoice_batches.values():
        if (folder / name).is_file():
            return folder / name
    raise FileNotFoundError(name)


def fixture(name: str) -> ExtractionResult:
    return ExtractionResult.model_validate_json((FIXTURES / f"{name}.json").read_text())


def invoice(name: str) -> ExtractedInvoice:
    result = fixture(name)
    assert result.invoice is not None
    return result.invoice


def doc_text(config: Config, name: str) -> str:
    return render_text(read_pdf_text(pdf(config, f"{name}.pdf")))


def to_wire(value: Any, key: str | None = None) -> Any:
    """An answer as the API returns it: "" for not shown, booleans as "true"/"false"."""
    if isinstance(value, dict):
        return {k: to_wire(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [to_wire(v) for v in value]
    if value is None:
        return None if key == "pay_app" else ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def wire_answer(name: str, **overrides: Any) -> str:
    data = invoice(name).model_dump(mode="json", exclude={"source_file", "source_sha256"})
    data.update(overrides)
    return json.dumps(to_wire(data))


@dataclass
class FakeBlock:
    type: str
    text: str = ""


@dataclass
class FakeUsage:
    input_tokens: int = 1000
    output_tokens: int = 200
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass
class FakeResponse:
    content: list[FakeBlock]
    stop_reason: str = "end_turn"
    model: str = "fake-served-model"
    usage: FakeUsage = field(default_factory=FakeUsage)


def reply(text: str, **kw: Any) -> FakeResponse:
    return FakeResponse(content=[FakeBlock("thinking"), FakeBlock("text", text)], **kw)


class FakeClient:
    """Stands in for anthropic.Anthropic: client.beta.messages.create(**request)."""

    def __init__(self, *replies: FakeResponse | Exception) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request: Any) -> FakeResponse:
        self.calls.append(request)
        if not self.replies:
            raise AssertionError("the API was called but no reply was expected")
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def user_text(request: dict[str, Any]) -> str:
    content = request["messages"][0]["content"]
    return "\n".join(block.get("text", "") for block in content)


def run(config: Config, name: str, client: FakeClient, tmp_path: Path, **kw: Any) -> ExtractionResult:
    return extract_invoice(pdf(config, name), config, client, cache_dir=tmp_path / "c", **kw)


# ---------------------------------------------------------------------------
# schema sent to the API
# ---------------------------------------------------------------------------


def test_llm_schema_is_small_enough_for_strict_outputs() -> None:
    """Every nullable field multiplies the compiled grammar; the API rejected even 4."""
    schema = llm_schema()
    assert count_union_params(schema) == 1            # only pay_app
    assert "source_file" not in schema["properties"]
    assert "source_sha256" not in schema["properties"]
    for obj in [schema, *schema["$defs"].values()]:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


def test_llm_schema_follows_the_model_schema() -> None:
    """Derived from ExtractedInvoice: same fields; "" stands for null on the wire."""
    model = ExtractedInvoice.model_json_schema()
    wire = llm_schema()
    assert set(wire["properties"]) == set(model["required"])
    assert wire["properties"]["reference_raw"]["type"] == "string"
    assert '""' in wire["properties"]["reference_raw"]["description"]
    assert wire["properties"]["lien_waiver_attached"]["enum"] == ["true", "false", ""]
    assert "YYYY-MM-DD" in wire["properties"]["invoice_date"]["description"]
    assert "anyOf" in wire["properties"]["pay_app"]


def test_wire_answer_validates_to_the_same_invoice() -> None:
    expected = invoice("APINBOX_0003")
    parsed, errors = ex.validate_answer(wire_answer("APINBOX_0003"), expected.source_file,
                                        expected.source_sha256)
    assert errors == []
    assert parsed == expected


# ---------------------------------------------------------------------------
# extract_invoice with a fake client
# ---------------------------------------------------------------------------


def test_valid_answer_gives_an_invoice(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply(wire_answer("APINBOX_0001")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice == invoice("APINBOX_0001")
    assert result.issues == [] and result.ok
    assert result.attempts == 1 and not result.cache_hit
    assert result.usage.input_tokens == 1000 and result.usage.output_tokens == 200
    assert result.served_model == "fake-served-model"
    assert result.model == config.settings.llm.model
    assert result.prompt_hash == load_prompt(config.settings.llm).sha256

    request = client.calls[0]
    llm = config.settings.llm
    assert request["model"] == llm.model and request["max_tokens"] == llm.max_tokens
    assert request["system"] == llm.prompt_file.read_text(encoding="utf-8")
    assert request["output_config"] == {
        "format": {"type": "json_schema", "schema": llm_schema()}, "effort": llm.effort,
    }
    assert "temperature" not in request
    assert "PBS-604418" in user_text(request)              # text mode sends the PDF text


def test_source_fields_are_set_in_code(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply(wire_answer("APINBOX_0001")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice is not None
    assert result.invoice.source_file == "APINBOX_0001.pdf"
    assert result.invoice.source_sha256 == ex.file_sha256(pdf(config, "APINBOX_0001.pdf"))


def test_invalid_answer_is_retried_with_the_error(config: Config, tmp_path: Path) -> None:
    bad = json.loads(wire_answer("APINBOX_0001"))
    bad["lines"][0]["amount"] = "9756.001"                 # fraction of a cent
    client = FakeClient(reply(json.dumps(bad)), reply(wire_answer("APINBOX_0001")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice == invoice("APINBOX_0001")
    assert result.attempts == 2 and result.issues == []
    assert result.usage.input_tokens == 2000               # both requests counted
    retry = user_text(client.calls[1])
    assert "lines.0.amount" in retry and "9756.001" in retry   # error and previous answer
    assert "PBS-604418" in retry                           # the document is sent again


def test_not_json_is_retried(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply("{not json"), reply(wire_answer("APINBOX_0001")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.ok and result.attempts == 2
    assert "not valid JSON" in user_text(client.calls[1])


def test_cut_off_answer_is_retried(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply('{"doc_type": "inv', stop_reason="max_tokens"),
                        reply(wire_answer("APINBOX_0001")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.ok and result.attempts == 2
    assert "max_tokens" in user_text(client.calls[1])


def test_invalid_twice_gives_no_invoice(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply("{not json"), reply('{"doc_type": "receipt"}'))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice is None and not result.ok
    assert result.attempts == 2
    assert [i.kind for i in result.issues] == ["invalid_answer"]
    assert "doc_type" in result.issues[0].message
    assert not (tmp_path / "c").exists()                   # failures are not cached


def test_schema_retries_come_from_config(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply("{not json"))
    result = run(with_llm(config, schema_retries=0), "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice is None and result.attempts == 1


def test_api_error_gives_no_invoice(config: Config, tmp_path: Path) -> None:
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.invalid"))
    client = FakeClient(error)
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice is None and result.attempts == 1
    assert [i.kind for i in result.issues] == ["llm_error"]
    assert "APIConnectionError" in result.issues[0].message


def test_refusal_is_not_retried(config: Config, tmp_path: Path) -> None:
    client = FakeClient(FakeResponse(content=[], stop_reason="refusal"))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice is None and result.attempts == 1
    assert [i.kind for i in result.issues] == ["llm_error"]


def test_pdf_mode_sends_the_pdf(config: Config, tmp_path: Path) -> None:
    client = FakeClient(reply(wire_answer("APINBOX_0001")))
    result = run(with_llm(config, input_mode="pdf"), "APINBOX_0001.pdf", client, tmp_path)
    assert result.ok and result.input_mode == "pdf"
    (block,) = client.calls[0]["messages"][0]["content"]
    assert block["type"] == "document"
    assert block["source"]["media_type"] == "application/pdf"
    assert base64.b64decode(block["source"]["data"]) == pdf(config, "APINBOX_0001.pdf").read_bytes()


def test_refusal_fallback_is_off_by_default(config: Config) -> None:
    assert config.settings.llm.fallbacks is None
    prompt = load_prompt(config.settings.llm)
    off = ex.build_request(config.settings.llm, prompt, {}, [])
    assert "betas" not in off and "fallbacks" not in off


def test_refusal_fallback_when_enabled(config: Config) -> None:
    prompt = load_prompt(config.settings.llm)
    on = ex.build_request(with_llm(config, fallbacks="default").settings.llm, prompt, {}, [])
    assert on["betas"] == [config.settings.llm.fallback_beta]
    assert on["fallbacks"] == "default"


def test_unreadable_pdf_is_reported_without_calling_the_api(
    config: Config, tmp_path: Path
) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"this is not a PDF")
    result = extract_invoice(broken, config, FakeClient(), cache_dir=tmp_path / "c")
    assert result.invoice is None and result.attempts == 0
    assert [i.kind for i in result.issues] == ["unreadable"]


BAD_FILES = {
    "notes.txt": (bad.make_not_pdf, "not a PDF: 'notes.txt' is a .txt file"),
    "INVOICE": (bad.make_not_pdf, "is a file with no extension"),
    "empty.pdf": (bad.make_empty, "empty file (0 bytes)"),
    "renamed.pdf": (bad.make_not_pdf, "named like a PDF but its content is not one"),
    "damaged.pdf": (bad.make_damaged, "the PDF is damaged and cannot be read"),
    "locked.pdf": (lambda p: bad.make_password_protected(p), "password-protected"),
}


@pytest.mark.parametrize("name", sorted(BAD_FILES))
def test_bad_file_is_held_with_a_clear_reason(config: Config, tmp_path: Path, name: str) -> None:
    make, expected = BAD_FILES[name]
    path = make(tmp_path / name)
    client = FakeClient()   # any call would fail the test
    result = extract_invoice(path, config, client, cache_dir=tmp_path / "c")
    assert result.invoice is None and result.attempts == 0 and client.calls == []
    assert [i.kind for i in result.issues] == ["unreadable"]
    assert expected in result.issues[0].message
    assert "AP to" in result.issues[0].message   # says what to do next


def test_pdf_named_in_upper_case_is_read(config: Config, tmp_path: Path) -> None:
    upper = tmp_path / "APINBOX_0001.PDF"
    shutil.copyfile(pdf(config, "APINBOX_0001.pdf"), upper)
    result = extract_invoice(upper, config, FakeClient(reply(wire_answer("APINBOX_0001"))),
                             cache_dir=tmp_path / "c")
    assert result.ok and result.input_mode == "text"


def test_scanned_pdf_is_sent_as_a_pdf(config: Config, tmp_path: Path) -> None:
    """No text layer: the document goes as a PDF block (not empty text), the result says so,
    and the one issue is `scanned`: the values cannot be grounded in document text."""
    assert config.settings.llm.input_mode == "text"
    scan = bad.make_scan(pdf(config, "APINBOX_0008.pdf"), tmp_path / "scan_0008.pdf")
    assert not ex.has_text_layer(read_pdf_text(scan))
    client = FakeClient(reply(wire_answer("APINBOX_0008")))
    log = ExecutionLogger(tmp_path / "log.jsonl", "R1")
    result = extract_invoice(scan, config, client, cache_dir=tmp_path / "c", logger=log)
    (block,) = client.calls[0]["messages"][0]["content"]
    assert block["type"] == "document"
    assert base64.b64decode(block["source"]["data"]) == scan.read_bytes()
    assert result.invoice is not None and result.scanned and result.input_mode == "pdf"
    assert [i.kind for i in result.issues] == ["scanned"]
    assert "compare the extracted values with the PDF" in result.issues[0].message
    (event,) = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert event["result"] == "WARN"
    assert event["details"]["scanned"] is True and event["details"]["input_mode"] == "pdf"
    # Cached under the pdf mode: a second read makes no call and gives the same issue.
    again = extract_invoice(scan, config, FakeClient(), cache_dir=tmp_path / "c")
    assert again.cache_hit and again.scanned and [i.kind for i in again.issues] == ["scanned"]


def test_scanned_pdf_still_gets_the_arithmetic_checks(config: Config, tmp_path: Path) -> None:
    scan = bad.make_scan(pdf(config, "APINBOX_0008.pdf"), tmp_path / "scan.pdf")
    client = FakeClient(reply(wire_answer("APINBOX_0008", total="9999.00")))
    result = extract_invoice(scan, config, client, cache_dir=tmp_path / "c")
    assert sorted({i.kind for i in result.issues}) == ["arithmetic", "scanned"]


def test_scanned_pdf_offline_without_cache_is_not_sent(config: Config, tmp_path: Path) -> None:
    scan = bad.make_scan(pdf(config, "APINBOX_0008.pdf"), tmp_path / "scan.pdf")
    result = extract_invoice(scan, config, None, cache_dir=tmp_path / "c", offline=True)
    assert result.invoice is None and result.scanned and [i.kind for i in result.issues] == \
        ["offline"]


def test_checks_run_on_the_answer(config: Config, tmp_path: Path) -> None:
    """A schema-valid answer whose total is not on the document gets an issue, not a drop."""
    client = FakeClient(reply(wire_answer("APINBOX_0001", total="15102.70")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path)
    assert result.invoice is not None and not result.ok
    assert {i.kind for i in result.issues} == {"arithmetic", "grounding"}


# ---------------------------------------------------------------------------
# PDF text
# ---------------------------------------------------------------------------


def test_rotated_stamp_is_separated_from_the_body(config: Config) -> None:
    pages = read_pdf_text(pdf(config, "APINBOX_0017.pdf"))
    assert pages[0].rotated == ("REPRINT",)
    assert "Subtotal" in pages[0].body and "SubtotTal" not in pages[0].body
    assert "REPRINT" not in pages[0].body
    text = render_text(pages)
    assert ex.ROTATED_HEADER.format(page=1) in text


def test_multi_word_stamp(config: Config) -> None:
    assert read_pdf_text(pdf(config, "APINBOX_0020.pdf"))[0].rotated == ("PAST DUE",)


def test_every_page_is_read(config: Config) -> None:
    text = doc_text(config, "APINBOX_0003")
    assert ex.PAGE_HEADER.format(page=1, pages=2) in text
    assert ex.PAGE_HEADER.format(page=2, pages=2) in text
    assert "Through date: 09/30/2026" in text              # the lien waiver page


def test_layout_text_has_no_trailing_space_padding(config: Config) -> None:
    text = doc_text(config, "APINBOX_0001")
    assert all(line == line.rstrip() for line in text.splitlines())
    assert "\n\n\n" not in text


# ---------------------------------------------------------------------------
# checks
# ---------------------------------------------------------------------------


def test_arithmetic_passes() -> None:
    for name in ("APINBOX_0001", "APINBOX_0010", "APINBOX_0011"):
        assert check_arithmetic(invoice(name)) == []


def test_arithmetic_fails_when_lines_do_not_sum_to_subtotal() -> None:
    inv = invoice("APINBOX_0001")
    bad = inv.model_copy(update={"subtotal": Decimal("13983.41")})
    messages = [i.message for i in check_arithmetic(bad)]
    assert any("line amounts sum to 13983.40" in m for m in messages)


def test_arithmetic_fails_when_subtotal_plus_tax_is_not_total() -> None:
    inv = invoice("APINBOX_0010")
    bad = inv.model_copy(update={"tax_amount": Decimal("532.60")})
    (issue,) = check_arithmetic(bad)
    assert issue.kind == "arithmetic" and "7077.60" in issue.message


def test_arithmetic_without_subtotal_uses_line_total() -> None:
    inv = invoice("APINBOX_0005").model_copy(update={"subtotal": None})
    assert check_arithmetic(inv) == []
    bad = inv.model_copy(update={"total": Decimal("1250.00")})
    (issue,) = check_arithmetic(bad)
    assert "line total 1240.00" in issue.message


def test_pay_app_passes() -> None:
    for name in ("APINBOX_0003", "APINBOX_0009", "APINBOX_0013"):
        assert check_pay_app(invoice(name)) == []


def test_pay_app_fails_when_payment_due_is_wrong() -> None:
    inv = invoice("APINBOX_0009")
    assert inv.pay_app is not None
    bad_app = inv.pay_app.model_copy(update={"current_payment_due": Decimal("103410.00")})
    bad = inv.model_copy(update={"pay_app": bad_app})
    messages = [i.message for i in check_pay_app(bad)]
    assert any("current payment due is 103410.00" in m for m in messages)
    assert any("bill total 103140.00 differs" in m for m in messages)


def test_pay_app_fails_when_lines_do_not_sum() -> None:
    inv = invoice("APINBOX_0003")
    assert inv.pay_app is not None
    lines = [inv.pay_app.lines[0],
             inv.pay_app.lines[1].model_copy(update={"retainage": Decimal("7245.00")})]
    bad = inv.model_copy(update={"pay_app": inv.pay_app.model_copy(update={"lines": lines})})
    (issue,) = check_pay_app(bad)
    assert issue.kind == "pay_app" and "total retainage this period" in issue.message


def test_pay_app_fails_when_retainage_is_wrong() -> None:
    inv = invoice("APINBOX_0013")
    assert inv.pay_app is not None
    bad_app = inv.pay_app.model_copy(update={"retainage_to_date": Decimal("10050.00")})
    messages = [i.message for i in check_pay_app(inv.model_copy(update={"pay_app": bad_app}))]
    assert any("total earned less retainage is 94500.00" in m for m in messages)


def test_pay_app_missing_value_is_an_issue() -> None:
    inv = invoice("APINBOX_0003")
    assert inv.pay_app is not None
    bad_app = inv.pay_app.model_copy(update={"previous_certificates": None})
    (issue,) = check_pay_app(inv.model_copy(update={"pay_app": bad_app}))
    assert "previous certificates not read" in issue.message
    assert check_pay_app(inv.model_copy(update={"pay_app": None}))[0].kind == "pay_app"


def test_lien_waiver_passes() -> None:
    assert check_lien_waiver(invoice("APINBOX_0003")) == []
    assert check_lien_waiver(invoice("APINBOX_0013")) == []    # not attached: nothing to check


def test_lien_waiver_amount_must_equal_payment_due() -> None:
    inv = invoice("APINBOX_0003")
    (issue,) = check_lien_waiver(inv.model_copy(update={"lien_waiver_amount": Decimal("148500.00")}))
    assert issue.kind == "lien_waiver" and "133650.00" in issue.message
    (issue,) = check_lien_waiver(inv.model_copy(update={"lien_waiver_amount": None}))
    assert "amount was not read" in issue.message


def test_grounding_passes(config: Config) -> None:
    for name in ("APINBOX_0011", "APINBOX_0015", "APINBOX_0003"):
        assert check_grounding(invoice(name), doc_text(config, name)) == []


def test_grounding_fails_for_values_not_in_the_text(config: Config) -> None:
    inv = invoice("APINBOX_0015")
    text = doc_text(config, "APINBOX_0015")
    (issue,) = check_grounding(inv.model_copy(update={"invoice_no": "INV-20471"}), text)
    assert issue.kind == "grounding" and "'INV-20471' does not appear" in issue.message
    (issue,) = check_grounding(inv.model_copy(update={"reference_raw": "PO2410315-041"}), text)
    assert "customer reference" in issue.message
    (issue,) = check_grounding(inv.model_copy(update={"total": Decimal("3420.00")}), text)
    assert "total 3420.00 does not appear" in issue.message


def test_grounding_checks_the_sign_of_the_total(config: Config) -> None:
    inv = invoice("APINBOX_0011")
    (issue,) = check_grounding(inv.model_copy(update={"total": Decimal("2160.00")}),
                               doc_text(config, "APINBOX_0011"))
    assert "total 2160.00" in issue.message


def test_grounding_ignores_layout_spaces(config: Config) -> None:
    inv = invoice("APINBOX_0002")
    assert inv.reference_raw == "Order Form OF-2024-0332"
    spaced = doc_text(config, "APINBOX_0002").replace("Order Form", "Order    Form")
    assert check_grounding(inv, spaced) == []


def test_printed_amounts() -> None:
    text = "Return 100 EA ($20.00) ($2,000.00)\nTOTAL $1,240.00 PBS-604418 10/01/2026 -5.10 412.5"
    amounts = printed_amounts(text)
    assert {Decimal("-20.00"), Decimal("-2000.00"), Decimal("1240.00"), Decimal("-5.10"),
            Decimal("412.5")} <= amounts
    assert Decimal("604418") not in amounts and Decimal("-604418") not in amounts
    assert Decimal("100") not in amounts                       # no "$" and no decimals


def test_required_values() -> None:
    inv = invoice("APINBOX_0001")
    kinds = [i.message for i in ex.check_required(inv.model_copy(update={
        "invoice_no": None, "total": None, "lines": []}))]
    assert len(kinds) == 3
    assert ex.check_required(invoice("APINBOX_0003")) == []     # pay app: no line table


# ---------------------------------------------------------------------------
# cache
# ---------------------------------------------------------------------------


def test_cache_hit_skips_the_client(config: Config, tmp_path: Path) -> None:
    first = run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))),
                tmp_path)
    second = run(config, "APINBOX_0001.pdf", FakeClient(), tmp_path)   # would fail if called
    assert second.cache_hit and second.attempts == 0
    assert second.usage.input_tokens == 0
    assert second.invoice == first.invoice and second.issues == []


def test_changed_prompt_misses_the_cache(config: Config, tmp_path: Path) -> None:
    run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))), tmp_path)
    llm = config.settings.llm
    changed = tmp_path / "prompt.md"
    changed.write_text(llm.prompt_file.read_text(encoding="utf-8") + "\nOne more rule.\n")
    prompt = load_prompt(llm.model_copy(update={"prompt_file": changed}))
    assert prompt.sha256 != load_prompt(llm).sha256
    client = FakeClient(reply(wire_answer("APINBOX_0001")))
    result = run(config, "APINBOX_0001.pdf", client, tmp_path, prompt=prompt)
    assert not result.cache_hit and len(client.calls) == 1
    assert result.prompt_hash == prompt.sha256


def test_changed_model_and_mode_miss_the_cache(config: Config, tmp_path: Path) -> None:
    run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))), tmp_path)
    for changed in (with_llm(config, model="another-model"), with_llm(config, input_mode="pdf")):
        client = FakeClient(reply(wire_answer("APINBOX_0001")))
        assert not run(changed, "APINBOX_0001.pdf", client, tmp_path).cache_hit


def test_cache_hit_for_identical_bytes_names_the_new_file(config: Config, tmp_path: Path) -> None:
    run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))), tmp_path)
    copy = tmp_path / "APINBOX_9001.pdf"
    shutil.copyfile(pdf(config, "APINBOX_0001.pdf"), copy)
    result = extract_invoice(copy, config, FakeClient(), cache_dir=tmp_path / "c")
    assert result.cache_hit
    assert result.source_file == "APINBOX_9001.pdf"
    assert result.invoice is not None and result.invoice.source_file == "APINBOX_9001.pdf"


def test_unreadable_cache_entry_is_a_miss(config: Config, tmp_path: Path) -> None:
    run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))), tmp_path)
    (entry,) = (tmp_path / "c").iterdir()
    entry.write_text("{corrupt")
    client = FakeClient(reply(wire_answer("APINBOX_0001")))
    assert not run(config, "APINBOX_0001.pdf", client, tmp_path).cache_hit


def test_cache_hit_reruns_the_checks(config: Config, tmp_path: Path) -> None:
    """Checks are code, so a cached answer is checked again with the current checks."""
    run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))), tmp_path)
    (entry,) = (tmp_path / "c").iterdir()
    saved = json.loads(entry.read_text())
    saved["invoice"]["total"] = "15102.70"
    entry.write_text(json.dumps(saved))
    result = run(config, "APINBOX_0001.pdf", FakeClient(), tmp_path)
    assert result.cache_hit and {i.kind for i in result.issues} == {"arithmetic", "grounding"}


# ---------------------------------------------------------------------------
# prompt, logging, folder, CLI
# ---------------------------------------------------------------------------


def test_prompt_hash_covers_both_files(config: Config, tmp_path: Path) -> None:
    llm = config.settings.llm
    retry = tmp_path / "retry.md"
    retry.write_text(llm.retry_prompt_file.read_text(encoding="utf-8") + "\nAgain.\n")
    assert load_prompt(llm.model_copy(update={"retry_prompt_file": retry})).sha256 != \
        load_prompt(llm).sha256


def test_retry_prompt_needs_its_placeholders(config: Config, tmp_path: Path) -> None:
    retry = tmp_path / "retry.md"
    retry.write_text("Try again.\n")
    with pytest.raises(ExtractionError, match="placeholder"):
        load_prompt(config.settings.llm.model_copy(update={"retry_prompt_file": retry}))


def test_one_log_event_per_document(config: Config, tmp_path: Path) -> None:
    logger = ExecutionLogger(tmp_path / "log.jsonl", "run-1")
    run(config, "APINBOX_0001.pdf", FakeClient(reply(wire_answer("APINBOX_0001"))), tmp_path,
        logger=logger)
    run(config, "APINBOX_0001.pdf", FakeClient(), tmp_path, logger=logger)
    events = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert [e["step"] for e in events] == [ex.LOG_STEP, ex.LOG_STEP]
    first, second = (e["details"] for e in events)
    for key in ("file", "model", "prompt_hash", "cache_hit", "attempts", "input_tokens",
                "output_tokens", "duration_ms", "issues"):
        assert key in first
    assert events[0]["doc_id"] == "APINBOX_0001.pdf" and events[0]["result"] == "OK"
    assert first["cache_hit"] is False and first["input_tokens"] == 1000
    assert second["cache_hit"] is True and second["attempts"] == 0


def test_log_result_status(config: Config, tmp_path: Path) -> None:
    logger = ExecutionLogger(tmp_path / "log.jsonl", "run-1")
    run(config, "APINBOX_0001.pdf", FakeClient(reply("{x"), reply("{x")), tmp_path, logger=logger)
    run(config, "APINBOX_0005.pdf",
        FakeClient(reply(wire_answer("APINBOX_0005", total="1250.00"))), tmp_path, logger=logger)
    events = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert [e["result"] for e in events] == ["ERROR", "WARN"]
    assert events[1]["details"]["issues"][0]["kind"] in ("arithmetic", "grounding")


def test_extract_folder_skips_non_invoices(config: Config, tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copyfile(pdf(config, "APINBOX_0001.pdf"), inbox / "APINBOX_0001.pdf")
    (inbox / "~$APINBOX_0001.pdf").write_bytes(b"lock")
    (inbox / ".DS_Store").write_bytes(b"x")
    (inbox / "notes.txt").write_text("x")
    seen = []
    result = extract_folder(inbox, config, FakeClient(reply(wire_answer("APINBOX_0001"))),
                            cache_dir=tmp_path / "c", on_result=seen.append)
    assert [r.source_file for r in result.results] == ["APINBOX_0001.pdf"] == \
        [r.source_file for r in seen]
    assert result.skipped == [".DS_Store", "notes.txt", "~$APINBOX_0001.pdf"]


def _settings_copy(tmp_path: Path, **llm: Any) -> Path:
    import yaml

    data = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    data["project_root"] = str(REPO_ROOT)
    data["outputs"]["extract_dir"] = str(tmp_path / "extracted")
    data["outputs"]["cache_dir"] = str(tmp_path / "c")
    data["llm"].update(llm)
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_ap_extract_writes_one_json_per_pdf(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    inbox = tmp_path / "Inbox_X"
    inbox.mkdir()
    shutil.copyfile(pdf(config, "APINBOX_0001.pdf"), inbox / "APINBOX_0001.pdf")
    client = FakeClient(reply(wire_answer("APINBOX_0001")))
    monkeypatch.setattr(cli, "make_client", lambda cfg: client)
    code = cli.extract_main(["--inbox", str(inbox), "--settings",
                             str(_settings_copy(tmp_path)), "--rules", str(RULES)])
    assert code == 0
    out = tmp_path / "extracted" / "Inbox_X"
    saved = ExtractionResult.model_validate_json((out / "APINBOX_0001.json").read_text())
    assert saved.invoice == invoice("APINBOX_0001")
    assert (out / config.settings.logging.execution_log_file).is_file()
    assert "1 document(s), 0 with issues" in capsys.readouterr().out


def test_ap_extract_needs_the_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    env_var = "AP_AUTOMATION_TEST_KEY_ABSENT"
    monkeypatch.delenv(env_var, raising=False)
    settings = _settings_copy(tmp_path, api_key_env=env_var)
    import yaml

    data = yaml.safe_load(settings.read_text())
    data["env_file"] = str(tmp_path / "missing.env")
    settings.write_text(yaml.safe_dump(data))
    code = cli.extract_main(["--inbox", str(tmp_path), "--settings", str(settings),
                             "--rules", str(RULES)])
    assert code == 2
    assert env_var in capsys.readouterr().err
