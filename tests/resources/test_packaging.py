"""Layer 4 deterministic packaging and zipimport verification tests."""

import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Set

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugin"
BUILD_SCRIPT = ROOT / "scripts" / "build_package.py"


def _load_build_module() -> Any:
    spec = importlib.util.spec_from_file_location("build_package", str(BUILD_SCRIPT))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _expected_archive_members() -> Set[str]:
    members: Set[str] = {"LICENSE", ".python-version", "sublime_diff_editor.py"}
    for path in PLUGIN_DIR.glob("*.sublime-*"):
        if path.is_file():
            members.add(path.name)
    for icon in (PLUGIN_DIR / "icons").iterdir():
        if icon.is_file() and icon.name not in {".DS_Store", "Thumbs.db"}:
            members.add(f"icons/{icon.name}")
    for pkg in ("core", "st4"):
        for py in (PLUGIN_DIR / pkg).rglob("*.py"):
            if "__pycache__" not in py.parts:
                members.add(py.relative_to(PLUGIN_DIR).as_posix())
    return members


@pytest.mark.unit
def test_deterministic_builds_have_identical_sha256_and_exact_allowlist(tmp_path: Path) -> None:
    builder = _load_build_module()
    out_a = tmp_path / "build_a.sublime-package"
    out_b = tmp_path / "build_b.sublime-package"

    digest_a = builder.build_package(ROOT, out_a)
    digest_b = builder.build_package(ROOT, out_b)

    assert digest_a == digest_b
    assert out_a.read_bytes() == out_b.read_bytes()

    expected = _expected_archive_members()
    with zipfile.ZipFile(str(out_a), mode="r") as zf:
        names = zf.namelist()
        assert names == sorted(names)
        assert len(names) == len(set(names))
        assert set(names) == expected

        for bad_prefix in ("tests/", "docs/", "scripts/", "typings/", "temp/"):
            assert not any(n.startswith(bad_prefix) for n in names), f"leaked {bad_prefix}"
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)

        assert zf.read(".python-version") == b"3.8\n"

        for name in names:
            if name.endswith(
                (
                    ".sublime-settings",
                    ".sublime-keymap",
                    ".sublime-commands",
                    ".sublime-menu",
                )
            ):
                raw = zf.read(name).decode("utf-8")
                parsed = builder.parse_jsonc(raw)
                assert isinstance(parsed, (dict, list)), f"failed JSONC parse for {name}"

    errors = builder.verify_package(out_a, expected_entries=expected)
    assert errors == [], f"verify_package errors: {errors}"


@pytest.mark.unit
def test_packaged_plugin_loads_under_st4_package_namespace(tmp_path: Path) -> None:
    builder = _load_build_module()
    archive = tmp_path / "SublimeDiffEditor.sublime-package"
    builder.build_package(ROOT, archive)

    script = r"""
import importlib
import importlib.abc
import importlib.machinery
import json
import sys
import types
import zipfile

pkg_name = "SublimeDiffEditor"
archive = sys.argv[1]
zf = zipfile.ZipFile(archive, "r")
members = set(zf.namelist())

# Confirm archive root is NOT on sys.path (bare `import core` must fail).
try:
    import core  # noqa: F401
except ModuleNotFoundError:
    core_blocked = True
else:
    core_blocked = False
assert core_blocked, "top-level core should not be importable without archive on sys.path"

class _ST4ZipLoader(importlib.abc.Loader):
    def __init__(self, fullname, member, is_pkg):
        self._fullname = fullname
        self._member = member
        self._is_pkg = is_pkg

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = archive + "/" + self._member
        if self._is_pkg:
            module.__path__ = [archive + "/" + self._member.rsplit("/", 1)[0]]
        if self._member is not None:
            source = zf.read(self._member)
            code = compile(source, module.__file__, "exec")
            exec(code, module.__dict__)

class _ST4ZipFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == pkg_name:
            spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
            spec.submodule_search_locations = [archive]
            return spec
        prefix = pkg_name + "."
        if not fullname.startswith(prefix):
            return None
        rel = fullname[len(prefix):].replace(".", "/")
        pkg_init = rel + "/__init__.py"
        mod_file = rel + ".py"
        if pkg_init in members:
            return importlib.machinery.ModuleSpec(
                fullname,
                _ST4ZipLoader(fullname, pkg_init, True),
                is_package=True,
            )
        if mod_file in members:
            return importlib.machinery.ModuleSpec(
                fullname,
                _ST4ZipLoader(fullname, mod_file, False),
                is_package=False,
            )
        return None

sys.meta_path.insert(0, _ST4ZipFinder())

sublime = types.ModuleType("sublime")
for cls_name in ("View", "Window", "Edit", "Region", "Phantom", "PhantomSet", "Settings", "Sheet"):
    setattr(sublime, cls_name, type(cls_name, (), {}))
sublime.OP_EQUAL = 0
sublime.OP_NOT_EQUAL = 1
sublime.LAYOUT_BLOCK = 2
sublime.RegionFlags = type("RegionFlags", (), {})
sublime.NewFileFlags = type("NewFileFlags", (), {})
sys.modules["sublime"] = sublime

sublime_plugin = types.ModuleType("sublime_plugin")
for cls_name in ("ApplicationCommand", "WindowCommand", "TextCommand", "EventListener"):
    setattr(sublime_plugin, cls_name, type(cls_name, (), {}))
sys.modules["sublime_plugin"] = sublime_plugin

mod = importlib.import_module(pkg_name + ".sublime_diff_editor")
for name in mod.__all__:
    assert hasattr(mod, name), f"missing exported symbol {name}"
assert hasattr(mod, "SublimeDiffEditorEventListener")

pipeline = importlib.import_module(pkg_name + ".core.diff_engine.pipeline")
res = pipeline.compute_diff("alpha\nbeta\n", "alpha\ngamma\n")
reloaded = importlib.reload(mod)
for name in reloaded.__all__:
    assert hasattr(reloaded, name), f"missing exported symbol after reload: {name}"
assert "core" not in sys.modules
assert "st4" not in sys.modules
zf.close()
print(
    json.dumps(
        {
            "hunks": len(res.hunks),
            "left": res.left_line_count,
            "core_blocked": core_blocked,
        }
    )
)
"""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script, str(archive.resolve())],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"ST4 zip load subprocess failed:\n{proc.stderr}\n{proc.stdout}"
    payload = json.loads(proc.stdout.strip())
    assert payload == {"hunks": 1, "left": 2, "core_blocked": True}
