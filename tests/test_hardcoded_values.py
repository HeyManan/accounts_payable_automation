"""No hardcoded values in src/ (CLAUDE.md rule 1).

The scanner reads every string and number literal in src/ (docstrings and `__all__` lists
excluded) and flags only the values that matter, taken from the real config and master data:

| Kind | Where the watched values come from | A literal is flagged when |
|---|---|---|
| folder and file paths | settings.yaml path, folder and file name keys | a path component equals one, or contains a distinctive one (with `_ . -`) |
| sheet names | settings.yaml `inputs.*.sheets` | as for paths |
| dollar thresholds | rules.yaml keys named `*threshold*` / `*tolerance*` (non-zero) | it is, or prints, that amount: `500`, `"500.00"`, `"$100,000"` |
| dates and periods | any | it prints a date (`10/01/2026`, `2026-10-01`), a period (`October 2026`), or calls `date(2026, 10, 1)` |
| exception codes | rules.yaml `exception_codes.*.code` | the whole literal is a code (`"NOPO"`) |
| GL accounts, entity and vendor IDs | rules.yaml and the master data workbook | it contains one as a separate token (`"20500"`, `"HCM"`, `"V1002"`) |

Generic strings are allowed: encodings, separators, date format strings, column headers,
common words, run id templates. Exception codes are matched as whole literals only, because
several are also plain words in reasons ("COI expired", "other").
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from ap_automation.config import load_config
from ap_automation.core.reference import load_reference

REPO_ROOT = Path(__file__).resolve().parents[1]
SETTINGS = REPO_ROOT / "config" / "settings.yaml"
RULES = REPO_ROOT / "config" / "rules.yaml"
SRC = REPO_ROOT / "src"


# ---------------------------------------------------------------------------
# Watched values
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Watched:
    paths: frozenset[str]       # folder and file names, and sheet names
    amounts: frozenset[Decimal]
    codes: frozenset[str]
    ids: frozenset[str]         # GL accounts, entity IDs, vendor IDs


def _raw(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _walk(node: Any, dotted: str = ""):
    """(dotted key, value) for every scalar in a YAML tree."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk(v, f"{dotted}.{k}" if dotted else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{dotted}[{i}]")
    else:
        yield dotted, node


# settings.yaml keys whose values are paths, folder names or file names. (Column mappings
# such as `columns.vendors.w9_on_file: W9 on File` are headers, not file names.)
_OUTPUT_KEY_ENDINGS = ("_dir", "_file", "_prefix", "_name")
_INPUT_PATH_KEYS = ("path", "brief", "policy", "contracts_dir")
_PROMPT_KEYS = ("llm.prompt_file", "llm.retry_prompt_file")   # only the file name is watched


def _is_path_key(dotted: str) -> bool:
    section, _, rest = dotted.partition(".")
    last = dotted.rsplit(".", 1)[-1]
    if section in ("outputs", "logging"):
        return rest.startswith("files.") or last.endswith(_OUTPUT_KEY_ENDINGS)
    if section == "inputs":
        return (".columns." not in dotted
                and (last in _INPUT_PATH_KEYS or rest.startswith("invoice_batches.")))
    return dotted == "env_file"


def _path_parts(value: str) -> set[str]:
    return {p for p in value.replace("\\", "/").split("/") if p not in ("", ".", "..")}


def _split_range(acct: str) -> set[str]:
    return set(acct.split("-")) if re.fullmatch(r"\d+-\d+", acct) else {acct}


@lru_cache(maxsize=1)
def watched() -> Watched:
    settings, rules = _raw(SETTINGS), _raw(RULES)

    paths: set[str] = set()
    for dotted, value in _walk(settings):
        if not isinstance(value, str):
            continue
        if dotted in _PROMPT_KEYS:
            paths.add(Path(value).name)
        elif _is_path_key(dotted) or ".sheets." in dotted:
            paths |= _path_parts(value)

    amounts = {Decimal(str(v)) for k, v in _walk(rules)
               if re.search(r"threshold|tolerance", k.rsplit(".", 1)[-1]) and v is not None}
    amounts.discard(Decimal(0))

    codes = {c["code"] for c in rules["exception_codes"].values()}

    ids: set[str] = set()
    gl = rules["gl"]
    ids |= {gl["retainage_account"], gl["one_time_services_account"]}
    ids |= {e[k] for e in gl["forbidden_accounts"] for k in ("from", "to")}
    ids |= {e["gl"] for e in rules["coding"]["entrata_gl_keywords"]}
    ids |= {c["entity"] for c in rules["categories"].values() if c["entity"]}
    ids |= {c["department"] for c in rules["categories"].values() if c["department"]}
    ids |= {gl["one_time_services_entity"], rules["rounding"]["allocation_difference_to_entity"]}
    ids |= set(rules["vendors"]["merged_into"]) | set(rules["vendors"]["merged_into"].values())
    ref = load_reference(load_config(SETTINGS, RULES)).data
    for acct in ref.gl_intacct:
        ids |= _split_range(acct)
    ids |= set(ref.gl_entrata) | set(ref.entities) | set(ref.vendors)
    return Watched(frozenset(paths), frozenset(amounts), frozenset(codes), frozenset(ids))


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------

_MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|"
           "December")
_DATE_RE = re.compile(rf"\b\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b"
                      rf"|\b(?:{_MONTHS})\s+\d{{4}}\b")
# An amount printed in text: "$500", "100,000", "500.00" (a bare integer only as the whole literal).
_AMOUNT_RE = re.compile(r"\$?\d{1,3}(?:,\d{3})+(?:\.\d+)?|\$\d+(?:\.\d+)?|\d+\.\d+")


def _skipped_ids(tree: ast.AST) -> set[int]:
    """Docstrings and the string constants of `__all__ = [...]`."""
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            ids |= {id(c) for c in ast.walk(node.value) if isinstance(c, ast.Constant)}
    return ids


def _decimal(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace("$", "").replace(",", ""))
    except InvalidOperation:
        return None


def _id_in(token: str, literal: str) -> bool:
    return re.search(rf"(?<![\w$.,-]){re.escape(token)}(?![\w-]|[.,]\d)", literal) is not None


def string_hits(literal: str, w: Watched) -> list[str]:
    """Why a string literal is a hardcoded value (empty: it is fine)."""
    hits = []
    parts = _path_parts(literal)
    for token in sorted(w.paths):
        distinctive = any(c in token for c in "_.-")
        if token in parts or (distinctive and token in literal):
            hits.append(f"path or sheet {token!r}")
    amounts = [m.group() for m in _AMOUNT_RE.finditer(literal)]
    if literal.strip().isdigit():
        amounts.append(literal.strip())
    hits += [f"threshold {a}" for a in amounts if _decimal(a) in w.amounts]
    hits += [f"date or period {m.group()!r}" for m in _DATE_RE.finditer(literal)]
    if literal.strip() in w.codes:
        hits.append(f"exception code {literal.strip()!r}")
    hits += [f"ID {t!r}" for t in sorted(w.ids) if _id_in(t, literal)]
    return hits


def _is_date_call(node: ast.Call) -> bool:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    ints = [a for a in node.args if isinstance(a, ast.Constant) and type(a.value) is int]
    return name in ("date", "datetime") and len(ints) >= 3


def find_hardcoded(source: str, w: Watched) -> list[str]:
    """`line N: <literal> (<why>)` for every literal in the source that is a watched value."""
    tree = ast.parse(source)
    skip = _skipped_ids(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_date_call(node):
            found.append(f"line {node.lineno}: {ast.unparse(node)} (date)")
        if not isinstance(node, ast.Constant) or id(node) in skip:
            continue
        value = node.value
        if isinstance(value, str):
            why = string_hits(value, w)
        elif type(value) in (int, float):
            number = Decimal(str(value))
            why = ([f"threshold {value}"] if number in w.amounts else []) + \
                  ([f"ID {value}"] if str(value) in w.ids else [])
        else:
            continue
        if why:
            found.append(f"line {node.lineno}: {value!r} ({'; '.join(why)})")
    return found


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_watched_values_cover_the_real_config() -> None:
    w = watched()
    settings = _raw(SETTINGS)
    assert settings["outputs"]["runs_dir"] in w.paths
    assert settings["outputs"]["files"]["intacct_import"] in w.paths
    assert Path(settings["inputs"]["master_data"]["path"]).name in w.paths
    assert settings["inputs"]["master_data"]["sheets"]["vendors"] in w.paths
    for folder in settings["inputs"]["invoice_batches"].values():
        assert Path(folder).name in w.paths
    rules = _raw(RULES)
    assert Decimal(rules["po_matching"]["over_po_tolerance"]) in w.amounts
    assert Decimal(rules["approvals"]["construction"]["additional"][0]["threshold"]) in w.amounts
    assert {c["code"] for c in rules["exception_codes"].values()} == w.codes
    assert {rules["gl"]["retainage_account"], "HCM", "HPC", "V1002", "V1092"} <= w.ids
    # Generic values are not watched.
    for generic in ("utf-8", "; ", settings["outputs"]["run_timestamp_format"],
                    settings["outputs"]["run_id_format"],
                    settings["inputs"]["contract_layout"]["subcontract"]["retainage_keyword"]):
        assert generic not in w.paths and generic not in w.codes and generic not in w.ids


def _first_batch() -> str:
    return Path(next(iter(_raw(SETTINGS)["inputs"]["invoice_batches"].values()))).name


def _code(purpose: str) -> str:
    return _raw(RULES)["exception_codes"][purpose]["code"]


def _tolerance() -> Decimal:
    """The over-PO tolerance as configured (500.00 as committed)."""
    return Decimal(_raw(RULES)["po_matching"]["over_po_tolerance"])


def _vp_threshold() -> Decimal:
    """The VP Construction threshold as configured (100000.00 as committed)."""
    return Decimal(_raw(RULES)["approvals"]["construction"]["additional"][0]["threshold"])


PLANTED = {
    "path": lambda: f'X = "data/{_first_batch()}"',
    "file name": lambda: f'X = "{_raw(SETTINGS)["outputs"]["ledger_file"]}"',
    "sheet": lambda: f'X = "{_raw(SETTINGS)["inputs"]["master_data"]["sheets"]["vendors"]}"',
    "threshold string": lambda: f'X = Decimal("{_tolerance():.2f}")',
    "threshold number": lambda: f"if over > {int(_tolerance())}:\n    pass",
    "threshold in a message": lambda: f'X = f"{{title}} needed above ${_vp_threshold():,.2f}"',
    "exception code": lambda: f'KEY = "{_code("bank_change")}"',
    "GL account": lambda: 'ACCT = "20500"',
    "entity ID": lambda: 'ENTITY = "HCM"',
    "vendor ID": lambda: 'if vendor_id == "V1002":\n    pass',
    "date": lambda: 'X = "10/01/2026"',
    "period": lambda: 'X = "October 2026"',
    "date call": lambda: "X = date(2026, 10, 1)",
}


@pytest.mark.parametrize("kind", sorted(PLANTED))
def test_scanner_catches_a_planted_value(kind: str) -> None:
    source = (f'"""Docstrings may mention {_first_batch()}, ${_tolerance()}, NOPO, HCM."""\n'
              + PLANTED[kind]())
    hits = find_hardcoded(source, watched())
    assert len(hits) == 1 and hits[0].startswith("line 2"), hits


ALLOWED = [
    'ENCODING = "utf-8"',
    'SEP = "; "',
    'FMT = "%m/%d/%Y"',
    'STAMP = "%Y%m%dT%H%M%SZ"',
    'RUN_ID = "{timestamp}_{label}"',
    'KEYWORD = "retainage"',
    'WORDS = ["Total", "Status", "and", "per", "Description"]',
    'MSG = f"COI expired {day}; the other check"',
    'KEY = "other"',
    'N = 1000',
    'CENT = Decimal("0.01")',
    'X = re.compile(r"\\d{4}-\\d{2}-\\d{2}")',
    '__all__ = ["NOPO", "Vendors"]',
]


@pytest.mark.parametrize("source", ALLOWED)
def test_scanner_allows_generic_strings(source: str) -> None:
    assert find_hardcoded(source, watched()) == []


def test_src_has_no_hardcoded_values() -> None:
    w = watched()
    hits = []
    for py in sorted(SRC.rglob("*.py")):
        for hit in find_hardcoded(py.read_text(encoding="utf-8"), w):
            hits.append(f"{py.relative_to(REPO_ROOT)} {hit}")
    assert hits == [], "hardcoded values found; read them from config instead:\n" + "\n".join(hits)
