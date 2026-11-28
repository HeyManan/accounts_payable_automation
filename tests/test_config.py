"""Tests for config loading and validation."""

from __future__ import annotations

import ast
import copy
import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from ap_automation.config import Config, ConfigError, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"
SRC = REPO_ROOT / "src"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _raw(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _delete(data: dict[str, Any], dotted: str) -> None:
    *parents, last = dotted.split(".")
    for part in parents:
        data = data[part]
    del data[last]


def _set(data: dict[str, Any], dotted: str, value: Any) -> None:
    *parents, last = dotted.split(".")
    for part in parents:
        data = data[part]
    data[last] = value


def _write_settings(tmp_path: Path, data: dict[str, Any]) -> Path:
    data = copy.deepcopy(data)
    data["project_root"] = str(REPO_ROOT)  # the tmp copy is not inside config/
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _write_rules(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "rules.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.fixture()
def config() -> Config:
    return load_config(SETTINGS, RULES)


# ---------------------------------------------------------------------------
# real config
# ---------------------------------------------------------------------------


def test_real_config_loads(config: Config) -> None:
    assert config.settings.project_root == REPO_ROOT
    assert config.settings.inputs.invoice_batches
    assert config.rules.exception_codes.duplicate.code


def test_exception_codes_match_policy(config: Config) -> None:
    """Policy §12: nine codes, each with a meaning and a route, keyed by purpose."""
    codes = config.rules.exception_codes
    by_purpose = {purpose: getattr(codes, purpose) for purpose in type(codes).model_fields}
    assert {p: e.code for p, e in by_purpose.items()} == {
        "duplicate": "DUP",
        "no_po": "NOPO",
        "over_po": "OVERPO",
        "unapproved_change_order": "UNAPPCO",
        "lien_waiver_missing": "LIEN",
        "coi_expired": "COI",
        "new_vendor": "NEWVEND",
        "bank_change": "BANKCHG",
        "other": "OTHER",
    }
    assert codes.bank_change.route == "Treasury"
    for entry in by_purpose.values():
        assert entry.meaning and entry.route


def test_money_values_are_decimal(config: Config) -> None:
    tolerance = config.rules.po_matching.over_po_tolerance
    assert isinstance(tolerance, Decimal)
    assert tolerance == Decimal("500.00")
    for rule in config.rules.approvals.model_dump().values():
        for extra in rule["additional"]:
            assert isinstance(extra["threshold"], Decimal)


def _paths_in(value: Any) -> list[Path]:
    if isinstance(value, Path):
        return [value]
    if isinstance(value, dict):
        return [p for v in value.values() for p in _paths_in(v)]
    return []


def test_every_configured_input_path_exists(config: Config) -> None:
    paths = _paths_in(config.settings.inputs.model_dump())
    assert len(paths) >= 7
    missing = [str(p) for p in paths if not p.exists()]
    assert missing == []
    for p in paths:
        assert p.is_absolute()


def test_every_invoice_batch_has_invoices(config: Config) -> None:
    glob = config.settings.inputs.invoice_glob
    for name, folder in config.settings.inputs.invoice_batches.items():
        assert list(folder.glob(glob)), f"batch {name} has no files matching {glob}"


def test_contracts_folder_has_documents(config: Config) -> None:
    inputs = config.settings.inputs
    assert list(inputs.contracts_dir.glob(inputs.contract_glob))


def test_output_paths_resolve_under_project_root(config: Config) -> None:
    out = config.settings.outputs
    for p in (out.runs_dir, out.state_dir, out.reference_dir, out.cache_dir):
        assert p.is_relative_to(REPO_ROOT)
    assert config.settings.ledger_path.parent == out.state_dir


def test_load_config_has_no_side_effects_on_outputs(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["outputs"]["runs_dir"] = str(tmp_path / "runs_should_not_exist")
    load_config(_write_settings(tmp_path, data), RULES)
    assert not (tmp_path / "runs_should_not_exist").exists()


# ---------------------------------------------------------------------------
# missing / invalid keys fail loudly, naming the key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "project_root",
        "env_file",
        "llm.model",
        "llm.temperature",
        "llm.input_mode",
        "llm.timeout_seconds",
        "llm.api_max_retries",
        "llm.schema_retries",
        "llm.fallbacks",
        "llm.prompt_file",
        "llm.retry_prompt_file",
        "outputs.extract_dir",
        "inputs.master_data.sheets.vendors",
        "inputs.master_data.columns.vendors.phone",
        "inputs.history.columns.bill_history.bill_total",
        "inputs.workbook_format.date_formats",
        "inputs.history.path",
        "inputs.invoice_batches",
        "outputs.ledger_file",
        "logging.level",
    ],
)
def test_missing_settings_key_names_the_key(tmp_path: Path, key: str) -> None:
    data = _raw(SETTINGS)
    data["project_root"] = str(REPO_ROOT)
    _delete(data, key)
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(path, RULES)
    assert key in str(exc.value)
    assert "missing required key" in str(exc.value)


@pytest.mark.parametrize(
    "key",
    [
        "categories.construction.entity",
        "gl.retainage_account",
        "gl.forbidden_accounts",
        "po_matching.over_po_tolerance",
        "approvals.corporate.additional",
        "exception_codes",
        "exception_codes.over_po",
        "exception_codes.duplicate.code",
        "exception_codes.bank_change.route",
        "rounding.allocation_difference_to_entity",
        "rounding.mode",
        "gl.forbidden_note_marker",
        "vendors.active_status",
        "periods.open_status",
        "periods.future_status",
        "periods.future_dated_action",
    ],
)
def test_missing_rules_key_names_the_key(tmp_path: Path, key: str) -> None:
    data = _raw(RULES)
    _delete(data, key)
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert key in str(exc.value)


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["po_matching"]["over_po_tolerence"] = "500.00"  # typo
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "po_matching.over_po_tolerence" in str(exc.value)
    assert "unknown key" in str(exc.value)


def test_float_money_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["po_matching"]["over_po_tolerance"] = 500.0
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "po_matching.over_po_tolerance" in str(exc.value)


def test_unquoted_gl_account_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["gl"]["retainage_account"] = 20500
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "gl.retainage_account" in str(exc.value)


def test_reversed_gl_range_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["gl"]["forbidden_accounts"][0] = {"from": "25120", "to": "25000", "reason": "x"}
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "gl.forbidden_accounts.0" in str(exc.value)


def test_header_mapped_twice_is_rejected(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    cols = data["inputs"]["master_data"]["columns"]["vendors"]
    cols["phone"] = cols["name"].upper()  # same header, different case
    with pytest.raises(ConfigError) as exc:
        load_config(_write_settings(tmp_path, data), RULES)
    assert "inputs.master_data.columns.vendors" in str(exc.value)
    assert "name and phone" in str(exc.value)


def test_unknown_column_field_is_rejected(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["inputs"]["master_data"]["columns"]["vendors"]["fax"] = "Fax"
    with pytest.raises(ConfigError) as exc:
        load_config(_write_settings(tmp_path, data), RULES)
    assert "inputs.master_data.columns.vendors.fax" in str(exc.value)


def test_unknown_rounding_mode_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["rounding"]["mode"] = "ROUND_NEAREST"
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "rounding.mode" in str(exc.value)


def test_future_dated_action_default_and_values(config: Config, tmp_path: Path) -> None:
    assert config.rules.periods.future_dated_action == "hold"
    data = _raw(RULES)
    data["periods"]["future_dated_action"] = "post_to_open"
    cfg = load_config(SETTINGS, _write_rules(tmp_path, data))
    assert cfg.rules.periods.future_dated_action == "post_to_open"


def test_unknown_future_dated_action_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["periods"]["future_dated_action"] = "post_to_future"
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "periods.future_dated_action" in str(exc.value)


def test_duplicate_exception_code_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["exception_codes"]["no_po"]["code"] = data["exception_codes"]["duplicate"]["code"]
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "exception_codes" in str(exc.value)
    assert "duplicate and no_po" in str(exc.value)


def test_unknown_exception_purpose_is_rejected(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["exception_codes"]["late_fee"] = {"code": "LATE", "meaning": "x", "route": "y"}
    with pytest.raises(ConfigError) as exc:
        load_config(SETTINGS, _write_rules(tmp_path, data))
    assert "exception_codes.late_fee" in str(exc.value)


def test_exception_code_and_route_change_is_picked_up(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["exception_codes"]["bank_change"] = {
        "code": "PAYCHG",
        "meaning": "Payment details changed",
        "route": "Treasury and Controller",
    }
    cfg = load_config(SETTINGS, _write_rules(tmp_path, data))
    assert cfg.rules.exception_codes.bank_change.code == "PAYCHG"
    assert cfg.rules.exception_codes.bank_change.route == "Treasury and Controller"


def test_rule_change_is_picked_up(tmp_path: Path) -> None:
    data = _raw(RULES)
    data["po_matching"]["over_po_tolerance"] = "1000.00"
    cfg = load_config(SETTINGS, _write_rules(tmp_path, data))
    assert cfg.rules.po_matching.over_po_tolerance == Decimal("1000.00")


def test_invalid_input_mode_is_rejected(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["llm"]["input_mode"] = "image"
    with pytest.raises(ConfigError) as exc:
        load_config(_write_settings(tmp_path, data), RULES)
    assert "llm.input_mode" in str(exc.value)


def test_fallbacks_need_the_beta(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["llm"]["fallbacks"] = "default"
    data["llm"]["fallback_beta"] = None
    with pytest.raises(ConfigError, match="fallback_beta is required"):
        load_config(_write_settings(tmp_path, data), RULES)
    data["llm"]["fallbacks"] = None
    assert load_config(_write_settings(tmp_path, data), RULES).settings.llm.fallbacks is None


def test_missing_prompt_file_names_the_key(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["llm"]["prompt_file"] = "src/ap_automation/prompts/missing.md"
    with pytest.raises(ConfigError) as exc:
        load_config(_write_settings(tmp_path, data), RULES)
    assert "llm.prompt_file" in str(exc.value) and "not found" in str(exc.value)


def test_missing_input_file_names_the_key(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    data["inputs"]["policy"] = "ground_truth/does_not_exist.docx"
    with pytest.raises(ConfigError) as exc:
        load_config(_write_settings(tmp_path, data), RULES)
    assert "inputs.policy" in str(exc.value)
    assert "not found" in str(exc.value)


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml", RULES)


def test_invalid_yaml_raises(tmp_path: Path) -> None:
    path = tmp_path / "rules.yaml"
    path.write_text("po_matching: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config(SETTINGS, path)


# ---------------------------------------------------------------------------
# inbox override
# ---------------------------------------------------------------------------


def test_inbox_override_replaces_batches(tmp_path: Path) -> None:
    inbox = tmp_path / "New_Batch"
    inbox.mkdir()
    cfg = load_config(SETTINGS, RULES, inbox_override=[inbox])
    assert cfg.settings.inputs.invoice_batches == {"New_Batch": inbox.resolve()}


def test_inbox_override_missing_folder_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(SETTINGS, RULES, inbox_override=[tmp_path / "missing"])


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------


def test_api_key_missing_fails_only_when_required(tmp_path: Path, monkeypatch) -> None:
    data = _raw(SETTINGS)
    env_var = "AP_AUTOMATION_TEST_KEY_ABSENT"
    data["llm"]["api_key_env"] = env_var
    data["env_file"] = str(tmp_path / "missing.env")
    monkeypatch.delenv(env_var, raising=False)
    cfg = load_config(_write_settings(tmp_path, data), RULES)
    with pytest.raises(ConfigError, match=env_var):
        cfg.require_api_key()


def test_api_key_loaded_from_env_file(tmp_path: Path) -> None:
    env_var = "AP_AUTOMATION_TEST_KEY_FROM_FILE"
    env_file = tmp_path / "test.env"
    env_file.write_text(f"{env_var}=sk-test-123\n", encoding="utf-8")
    data = _raw(SETTINGS)
    data["llm"]["api_key_env"] = env_var
    data["env_file"] = str(env_file)
    try:
        cfg = load_config(_write_settings(tmp_path, data), RULES)
        assert cfg.require_api_key() == "sk-test-123"
        assert "sk-test-123" not in repr(cfg)
    finally:
        os.environ.pop(env_var, None)


# ---------------------------------------------------------------------------
# no hardcoded names from settings.yaml in src/
# ---------------------------------------------------------------------------


def _setting_tokens() -> set[str]:
    """Folder, file, sheet and column names, value formats and the model name in settings.yaml."""
    raw = _raw(SETTINGS)
    values: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            values.append(node)

    walk(raw["inputs"])
    walk(raw["outputs"])
    values += [raw["env_file"], raw["logging"]["execution_log_file"], raw["llm"]["model"]]
    values += [Path(raw["llm"][key]).name for key in ("prompt_file", "retry_prompt_file")]

    tokens: set[str] = set()
    for value in values:
        if "*" in value:  # glob patterns
            continue
        for part in value.replace("\\", "/").split("/"):
            if part not in ("", ".", ".."):
                tokens.add(part)
    return tokens


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _export_list_ids(tree: ast.AST) -> set[int]:
    """String constants in `__all__ = [...]`: exported identifiers, not values."""
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            ids |= {id(c) for c in ast.walk(node.value) if isinstance(c, ast.Constant)}
    return ids


def find_hardcoded(source: str, tokens: set[str]) -> list[str]:
    """String literals (docstrings and __all__ excluded) that contain a configured name."""
    tree = ast.parse(source)
    skip = _docstring_ids(tree) | _export_list_ids(tree)
    hits = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in skip:
            continue
        literal = node.value
        parts = set(literal.replace("\\", "/").split("/"))
        for token in tokens:
            distinctive = "_" in token or "." in token or "-" in token
            if token in parts or (distinctive and token in literal):
                hits.append(f"line {node.lineno}: {literal!r} contains {token!r}")
    return hits


def test_setting_tokens_cover_real_names() -> None:
    tokens = _setting_tokens()
    raw = _raw(SETTINGS)
    assert raw["outputs"]["runs_dir"] in tokens
    assert raw["inputs"]["master_data"]["sheets"]["vendors"] in tokens
    assert Path(raw["inputs"]["master_data"]["path"]).name in tokens
    for batch in raw["inputs"]["invoice_batches"].values():
        assert Path(batch).name in tokens


def test_scanner_detects_a_planted_literal() -> None:
    tokens = _setting_tokens()
    folder = Path(next(iter(_raw(SETTINGS)["inputs"]["invoice_batches"].values()))).name
    planted = f'"""Docstring mentioning {folder} is fine."""\nX = "data/{folder}"\n'
    hits = find_hardcoded(planted, tokens)
    assert len(hits) == 1 and "line 2" in hits[0]


def test_scanner_detects_a_planted_column_header() -> None:
    tokens = _setting_tokens()
    header = _raw(SETTINGS)["inputs"]["master_data"]["columns"]["vendors"]["bank_last4"]
    planted = f'__all__ = ["Vendor"]\nCOL = "{header}"\n'
    hits = find_hardcoded(planted, tokens)
    assert len(hits) == 1 and "line 2" in hits[0]


def test_src_has_no_hardcoded_names_from_settings() -> None:
    tokens = _setting_tokens()
    hits = []
    for py in sorted(SRC.rglob("*.py")):
        for hit in find_hardcoded(py.read_text(encoding="utf-8"), tokens):
            hits.append(f"{py.relative_to(REPO_ROOT)} {hit}")
    assert hits == [], "hardcoded values found; read them from config instead:\n" + "\n".join(hits)


# ---------------------------------------------------------------------------
# Task 6: matching settings and category flags
# ---------------------------------------------------------------------------


def test_matching_settings_load() -> None:
    config = load_config(SETTINGS, RULES)
    m = config.settings.matching
    assert m.reference.purchase_doc_patterns and m.vendor_name.threshold > 0
    cats = config.rules.categories
    assert (cats.construction.requires_purchase_doc, cats.corporate.requires_purchase_doc) == (
        True, False)
    assert cats.corporate.vendor_fields == ["owner_dept", "default_gl"]


@pytest.mark.parametrize("key, value, message", [
    ("matching.reference.purchase_doc_patterns", [r"PO\d+"], "named group (?P<doc_no>"),
    ("matching.reference.number_pattern", "([", "invalid regular expression"),
    ("matching.change_order_pattern", r"CO\d+", "named group (?P<number>"),
    ("matching.vendor_name.threshold", 101, "less than or equal to 100"),
    ("matching.invoice_lines.stopwords", None, "valid list"),
])
def test_bad_matching_settings_are_rejected(
    tmp_path: Path, key: str, value: Any, message: str
) -> None:
    data = _raw(SETTINGS)
    _set(data, key, value)
    with pytest.raises(ConfigError) as exc:
        load_config(_write_settings(tmp_path, data), RULES)
    assert key in str(exc.value) and message in str(exc.value)


@pytest.mark.parametrize("key, value, message", [
    ("categories.corporate.vendor_fields", ["owner_department"], "not vendor fields"),
    ("categories.corporate.vendor_fields", None, "corporate.vendor_fields is required"),
    ("categories.corporate.vendor_fields", [], "at least 1 item"),
    ("categories.construction.vendor_fields", ["owner_dept"], "construction.vendor_fields must be null"),
])
def test_bad_category_vendor_fields_are_rejected(
    tmp_path: Path, key: str, value: Any, message: str
) -> None:
    data = _raw(RULES)
    _set(data, key, value)
    with pytest.raises(ConfigError, match=re.escape(message)):
        load_config(SETTINGS, _write_rules(tmp_path, data))


def test_requires_purchase_doc_is_required(tmp_path: Path) -> None:
    data = _raw(RULES)
    _delete(data, "categories.stabilized.requires_purchase_doc")
    with pytest.raises(ConfigError, match="categories.stabilized.requires_purchase_doc"):
        load_config(SETTINGS, _write_rules(tmp_path, data))


# ---------------------------------------------------------------------------
# Task 7: rule check settings
# ---------------------------------------------------------------------------


def test_rule_check_settings_load() -> None:
    config = load_config(SETTINGS, RULES)
    r = config.rules
    assert r.match_issue_exceptions.exception_for("vendor_not_found", None) == "new_vendor"
    assert r.match_issue_exceptions.exception_for("no_reference", "construction") == "no_po"
    assert r.match_issue_exceptions.exception_for("no_reference", "stabilized") == "other"
    assert r.match_issue_exceptions.exception_for("no_reference", None) == "other"
    assert r.route_priority[0] == "new_vendor" and r.coi.applies_to == "all"
    assert "email" not in r.bank_change.compare and r.vendors.coding_fields == ["terms"]
    assert config.settings.payment_details.address_abbreviations["street"] == "st"


@pytest.mark.parametrize("key, value, message", [
    ("match_issue_exceptions.default.line_unmapped", "nope", "not exception_codes keys"),
    ("match_issue_exceptions.default.not_a_kind", "other", "not matching issue kinds"),
    ("match_issue_exceptions.by_category.campus", {}, "not categories"),
    ("route_priority", ["new_vendor", "other"], "every exception_codes key exactly once"),
    ("bank_change.compare", ["email"], "bank_change.compare.0"),
    ("coi.applies_to", "some", "coi.applies_to"),
    ("lien_waiver.required_type_words", [], "at least 1 item"),
    ("vendors.coding_fields", ["payment_terms"], "not vendor fields"),
])
def test_bad_rule_check_settings_are_rejected(
    tmp_path: Path, key: str, value: Any, message: str
) -> None:
    data = _raw(RULES)
    _set(data, key, value)
    with pytest.raises(ConfigError, match=re.escape(message)):
        load_config(SETTINGS, _write_rules(tmp_path, data))


def test_every_issue_kind_must_be_mapped(tmp_path: Path) -> None:
    data = _raw(RULES)
    del data["match_issue_exceptions"]["default"]["line_unmapped"]
    with pytest.raises(ConfigError, match=r"missing \['line_unmapped'\]"):
        load_config(SETTINGS, _write_rules(tmp_path, data))


def test_bad_phone_country_code_is_rejected(tmp_path: Path) -> None:
    data = _raw(SETTINGS)
    _set(data, "payment_details.phone_country_code", "+1")
    with pytest.raises(ConfigError, match="digits only"):
        load_config(_write_settings(tmp_path, data), RULES)


# ---------------------------------------------------------------------------
# approval basis text (Task 10)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key, value, error", [
    ("coding.approval_basis_format", "{title} {gross}", "unknown placeholders ['gross']"),
    ("coding.approval_basis_labels", {"gross_work": "gross work"}, "needs exactly the keys"),
])
def test_approval_basis_settings_are_validated(tmp_path: Path, key: str, value: Any,
                                               error: str) -> None:
    data = _raw(SETTINGS)
    _set(data, key, value)
    with pytest.raises(ConfigError, match=re.escape(error)):
        load_config(_write_settings(tmp_path, data), RULES)


# ---------------------------------------------------------------------------
# output files and report settings (Task 10)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key, value, error", [
    ("outputs.files.approvals", "exception_log.csv", "output file names must be different"),
    ("outputs.files.intacct_import", "sub/intacct.csv", "plain file name"),
    ("reports.csv_encoding", "utf-99", "unknown text encoding"),
    ("reports.hold_reason_format", "{code} {why}", "unknown placeholders ['why']"),
    ("reports.doc_type_labels", {"invoice": "Invoice"}, "needs exactly the keys"),
    ("reports.exception_log_columns", {"status": "Status"}, "columns must be exactly"),
    ("reports.approvals_columns.approvers", "Amount", "headers must be filled and different"),
    ("inputs.import_template.field_guide.required_values", [], "at least 1"),
])
def test_output_settings_are_validated(tmp_path: Path, key: str, value: Any, error: str) -> None:
    data = _raw(SETTINGS)
    _set(data, key, value)
    with pytest.raises(ConfigError, match=re.escape(error)):
        load_config(_write_settings(tmp_path, data), RULES)


def test_list_separator_keeps_its_space(config: Config) -> None:
    assert config.settings.reports.list_separator == "; "
