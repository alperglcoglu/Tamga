"""Architecture tests: import direction, single constants module, file docstrings."""

from __future__ import annotations

import ast
from pathlib import Path

import tamga

PKG_ROOT = Path(tamga.__file__).resolve().parent
REPO_ROOT = PKG_ROOT.parents[1]
CORE = PKG_ROOT / "core"
FORBIDDEN_FROM_CORE = (
    "tamga.sources",
    "tamga.search",
    "tamga.tools",
    "tamga.hooks",
    "tamga.skills",
    "tamga.cli",
    "tamga.platform",
    "platforms",
)
PRODUCT_LITERALS = {"Tamga", "tamga", "tamga.yaml"}


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def test_core_does_not_import_concrete_layers() -> None:
    offenders = [
        f"{p.name}: {name}"
        for p in CORE.rglob("*.py")
        for name in _imports(p)
        if any(name == f or name.startswith(f + ".") for f in FORBIDDEN_FROM_CORE)
    ]
    assert offenders == []


def test_core_has_no_fts5_specific_code() -> None:
    """Core names FTS5 only as a configurable provider id (``SearchProviderKind``), never as logic."""
    offenders = [
        f"{p.name}:{i}"
        for p in CORE.rglob("*.py")
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1)
        if "FTS5" in line.upper() and p.name != "config.py"
    ]
    assert offenders == []
    config_lines = [
        ln.strip() for ln in (CORE / "config.py").read_text(encoding="utf-8").splitlines() if "FTS5" in ln.upper()
    ]
    assert config_lines == [
        '"""Search providers that may be configured (only FTS5 in the current phases)."""',
        'FTS5 = "fts5"',
        "providers: list[SearchProviderKind] = Field(default_factory=lambda: [SearchProviderKind.FTS5], min_length=1)",
    ]
    for p in CORE.rglob("*.py"):
        assert "sqlite3" not in _imports(p), p.name


def test_core_mentions_no_concrete_device() -> None:
    for p in CORE.rglob("*.py"):
        text = p.read_text(encoding="utf-8").upper()
        for name in ("AD5941", "AD5940", "STM32", "TMS570"):
            assert name not in text, f"{p.name} mentions {name}"


def test_product_names_only_in_constants_module() -> None:
    offenders: list[str] = []
    for p in PKG_ROOT.rglob("*.py"):
        if p.name == "constants.py" and p.parent == PKG_ROOT:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        docstrings = {
            id(n.body[0].value)
            for n in ast.walk(tree)
            if isinstance(n, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and n.body
            and isinstance(n.body[0], ast.Expr)
            and isinstance(n.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)) or id(node) in docstrings:
                continue
            if node.value in PRODUCT_LITERALS or "tamga.yaml" in node.value:
                offenders.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} {node.value!r}")
    assert offenders == []


def test_every_python_file_has_a_module_docstring() -> None:
    missing = [
        str(p.relative_to(REPO_ROOT))
        for root in (PKG_ROOT, REPO_ROOT / "tests")
        for p in root.rglob("*.py")
        if ast.get_docstring(ast.parse(p.read_text(encoding="utf-8"))) is None
    ]
    assert missing == []


def test_required_folders_exist() -> None:
    for rel in (
        "src/tamga/core",
        "src/tamga/sources/registers",
        "src/tamga/sources/documents",
        "src/tamga/search",
        "src/tamga/tools",
        "src/tamga/hooks",
        "src/tamga/skills",
        "platforms/example_ic/docs",
        "platforms/example_ic/headers",
        "platforms/example_ic/svd",
        "platforms/example_ic/skills",
        "tests",
    ):
        assert (REPO_ROOT / rel).is_dir(), rel
    assert (REPO_ROOT / "README.md").is_file()


def test_core_hard_codes_no_vendor_prefix() -> None:
    """Vendor naming conventions come only from platform packages."""
    import re

    prefix_like = re.compile(r"^[A-Z][A-Z0-9]*_$")
    offenders: list[str] = []
    for p in CORE.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and prefix_like.match(node.value):
                offenders.append(f"{p.name}:{node.lineno} {node.value!r}")
    assert offenders == []
