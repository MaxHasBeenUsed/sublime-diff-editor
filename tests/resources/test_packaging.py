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
def test_packaged_core_and_pipeline_import_via_zipimport(tmp_path: Path) -> None:
    builder = _load_build_module()
    archive = tmp_path / "SublimeDiffEditor.sublime-package"
    builder.build_package(ROOT, archive)

    script = (
        "import json, sys, zipimport; "
        "sys.path.insert(0, sys.argv[1]); "
        "import core; "
        "from core.diff_engine.pipeline import compute_diff; "
        "assert isinstance(core.__loader__, zipimport.zipimporter); "
        "res = compute_diff('alpha\\nbeta\\n', 'alpha\\ngamma\\n'); "
        "print(json.dumps({'hunks': len(res.hunks), 'left': res.left_line_count}))"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script, str(archive.resolve())],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"zipimport subprocess failed:\n{proc.stderr}\n{proc.stdout}"
    payload = json.loads(proc.stdout.strip())
    assert payload == {"hunks": 1, "left": 2}
