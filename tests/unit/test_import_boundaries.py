"""Static Python 3.8 syntax and import-boundary guardrail tests."""

import ast
import sys
from pathlib import Path
from typing import FrozenSet, List, Set, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugin"
CORE_DIR = PLUGIN_DIR / "core"
ST4_DIR = PLUGIN_DIR / "st4"
SCRIPTS_DIR = ROOT / "scripts"
HARNESS_DIR = ROOT / "tests" / "st4_harness"

# Modules added to the Python standard library in 3.9+ that must not be imported
# by code targeting Sublime Text 4's embedded Python 3.8 runtime.
STDLIB_ADDED_AFTER_38: FrozenSet[str] = frozenset(
    {
        "_aix_support",
        "_bootsubprocess",
        "_colorize",
        "_ios_support",
        "_opcode_metadata",
        "_pyrepl",
        "annotationlib",
        "compression",
        "graphlib",
        "idlelib",
        "tomllib",
        "zoneinfo",
    }
)


def _python38_stdlib_modules() -> FrozenSet[str]:
    if hasattr(sys, "stdlib_module_names"):
        return frozenset(sys.stdlib_module_names) - STDLIB_ADDED_AFTER_38
    # Fallback for running under Python 3.8 directly where every stdlib module is 3.8.
    return frozenset(sys.builtin_module_names) | frozenset(
        {
            "abc",
            "argparse",
            "ast",
            "asyncio",
            "base64",
            "bisect",
            "collections",
            "concurrent",
            "contextlib",
            "copy",
            "dataclasses",
            "datetime",
            "difflib",
            "enum",
            "errno",
            "fnmatch",
            "functools",
            "gc",
            "glob",
            "gzip",
            "hashlib",
            "heapq",
            "html",
            "importlib",
            "inspect",
            "io",
            "itertools",
            "json",
            "linecache",
            "logging",
            "math",
            "mmap",
            "operator",
            "os",
            "pathlib",
            "platform",
            "pprint",
            "queue",
            "random",
            "re",
            "shutil",
            "signal",
            "stat",
            "string",
            "struct",
            "subprocess",
            "sys",
            "tempfile",
            "textwrap",
            "threading",
            "time",
            "traceback",
            "types",
            "typing",
            "unicodedata",
            "unittest",
            "urllib",
            "uuid",
            "warnings",
            "weakref",
            "xml",
            "zipfile",
            "zipimport",
            "zlib",
        }
    )


PY38_STDLIB: FrozenSet[str] = _python38_stdlib_modules()


def _parse_py38(path: Path) -> ast.Module:
    source = path.read_text(encoding="utf-8")
    return ast.parse(source, filename=str(path), feature_version=(3, 8))


def _collect_imports(tree: ast.Module) -> List[Tuple[int, str, int]]:
    """Return list of (lineno, module_name, relative_level) for all import statements."""
    found: List[Tuple[int, str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name, 0))
        elif isinstance(node, ast.ImportFrom):
            found.append((node.lineno, node.module or "", node.level))
    return found


def _top_level_pkg(name: str) -> str:
    return name.split(".", 1)[0]


def _all_py_files(directory: Path) -> List[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


@pytest.mark.unit
def test_all_plugin_scripts_and_harness_parse_as_python_38() -> None:
    targets: List[Path] = []
    targets.extend(_all_py_files(PLUGIN_DIR))
    targets.extend(_all_py_files(SCRIPTS_DIR))
    if HARNESS_DIR.is_dir():
        targets.extend(_all_py_files(HARNESS_DIR))

    assert targets, "expected Python files under plugin/ and scripts/"
    for path in targets:
        _parse_py38(path)


@pytest.mark.unit
def test_core_imports_only_python_38_stdlib_and_core() -> None:
    core_files = _all_py_files(CORE_DIR)
    assert core_files, "expected Python files under plugin/core/"

    allowed: Set[str] = set(PY38_STDLIB)
    forbidden = {"sublime", "sublime_plugin", "st4", "core"}
    violations: List[str] = []

    for path in core_files:
        tree = _parse_py38(path)
        rel = path.relative_to(ROOT).as_posix()
        pkg_depth = len(path.relative_to(CORE_DIR).parts) - 1
        for lineno, module, level in _collect_imports(tree):
            if level > 0:
                if level > pkg_depth + 1:
                    violations.append(
                        f"{rel}:{lineno}: relative import escapes core/ (level={level})"
                    )
                continue
            top = _top_level_pkg(module)
            if top == "core":
                violations.append(
                    f"{rel}:{lineno}: absolute import '{module}' disallowed in core/ "
                    "(use explicit relative imports for ST4 package-namespace loading)"
                )
            elif top in forbidden:
                violations.append(f"{rel}:{lineno}: forbidden import '{module}' in core/")
            elif top not in allowed:
                violations.append(f"{rel}:{lineno}: disallowed import '{module}' in core/")

    assert violations == [], "\n".join(violations)


@pytest.mark.unit
def test_st4_and_entrypoint_import_boundaries() -> None:
    targets = _all_py_files(ST4_DIR)
    entrypoint = PLUGIN_DIR / "sublime_diff_editor.py"
    if entrypoint.is_file():
        targets.append(entrypoint)
    assert targets, "expected Python files under plugin/st4/"

    allowed: Set[str] = set(PY38_STDLIB) | {"sublime", "sublime_plugin"}
    violations: List[str] = []

    for path in targets:
        tree = _parse_py38(path)
        rel = path.relative_to(ROOT).as_posix()
        for lineno, module, level in _collect_imports(tree):
            if level > 0:
                if path == entrypoint:
                    if level != 1:
                        violations.append(
                            f"{rel}:{lineno}: entrypoint relative import must use level=1 "
                            f"(got level={level})"
                        )
                elif level > 2:
                    violations.append(
                        f"{rel}:{lineno}: relative import escapes plugin/ (level={level})"
                    )
                continue
            top = _top_level_pkg(module)
            if top in {"core", "st4"}:
                violations.append(
                    f"{rel}:{lineno}: absolute import '{module}' disallowed "
                    "(use explicit relative imports for ST4 package-namespace loading)"
                )
            elif top not in allowed:
                violations.append(f"{rel}:{lineno}: disallowed import '{module}'")

    assert violations == [], "\n".join(violations)


@pytest.mark.unit
def test_st4_has_no_dunder_file_relative_asset_reads() -> None:
    st4_files = _all_py_files(ST4_DIR)
    assert st4_files, "expected Python files under plugin/st4/"

    violations: List[str] = []
    for path in st4_files:
        tree = _parse_py38(path)
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "__file__":
                violations.append(
                    f"{rel}:{node.lineno}: __file__ reference disallowed in st4/ "
                    "(use ST4 resource APIs for packaged assets)"
                )

    assert violations == [], "\n".join(violations)
