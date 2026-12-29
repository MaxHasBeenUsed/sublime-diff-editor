#!/usr/bin/env python3
"""Deterministic builder and verifier for SublimeDiffEditor.sublime-package.

Uses only the Python 3.8+ standard library.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

FIXED_ZIP_DATE_TIME: Tuple[int, int, int, int, int, int] = (1980, 1, 1, 0, 0, 0)
FILE_MODE_UNIX: int = 0o100644 << 16
UNIX_CREATE_SYSTEM: int = 3

EXCLUDED_NAMES: Set[str] = {".DS_Store", "Thumbs.db"}
EXCLUDED_SUFFIXES: Set[str] = {".pyc", ".pyo"}
EXCLUDED_DIRS: Set[str] = {"__pycache__"}

TEXT_EXACT_NAMES: Set[str] = {".python-version", "LICENSE"}
TEXT_SUFFIXES: Set[str] = {
    ".py",
    ".sublime-settings",
    ".sublime-keymap",
    ".sublime-commands",
    ".sublime-menu",
}

ALLOWED_ROOT_FILES: Set[str] = {
    ".python-version",
    "sublime_diff_editor.py",
    "LICENSE",
}

REQUIRED_ARCHIVE_FILES: Set[str] = {
    ".python-version",
    "sublime_diff_editor.py",
    "LICENSE",
}

EXPECTED_PYTHON_VERSION: bytes = b"3.8\n"

DEFAULT_OUTPUT = Path("dist") / "SublimeDiffEditor.sublime-package"


def _is_excluded_path(rel_parts: Sequence[str]) -> bool:
    for part in rel_parts[:-1]:
        if part in EXCLUDED_DIRS:
            return True
    name = rel_parts[-1]
    if name in EXCLUDED_NAMES:
        return True
    for suffix in EXCLUDED_SUFFIXES:
        if name.endswith(suffix):
            return True
    return False


def _is_allowed_plugin_relpath(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if _is_excluded_path(parts):
        return False
    if len(parts) == 1:
        name = parts[0]
        if name in {".python-version", "sublime_diff_editor.py"}:
            return True
        if name.endswith(
            (
                ".sublime-settings",
                ".sublime-keymap",
                ".sublime-commands",
                ".sublime-menu",
            )
        ):
            return True
        return False
    top = parts[0]
    if top in {"core", "st4"}:
        return parts[-1].endswith(".py")
    if top == "icons":
        return True
    return False


def is_allowed_archive_member(member: str) -> bool:
    """Return True if a POSIX archive member path satisfies the Spec §13.3 allowlist."""
    if not member or member.startswith("/") or "\\" in member:
        return False
    parts = member.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if member == "LICENSE":
        return True
    return _is_allowed_plugin_relpath(member)


def _needs_lf_normalization(member: str) -> bool:
    if member in TEXT_EXACT_NAMES:
        return True
    for suffix in TEXT_SUFFIXES:
        if member.endswith(suffix):
            return True
    return False


def _normalize_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def strip_jsonc(text: str) -> str:
    """Strip // comments, /* */ comments, and trailing commas outside JSON strings."""
    out: List[str] = []
    i = 0
    length = len(text)
    in_string = False
    escaped = False

    while i < length:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < length:
            nxt = text[i + 1]
            if nxt == "/":
                i += 2
                while i < length and text[i] != "\n":
                    i += 1
                continue
            if nxt == "*":
                i += 2
                while i + 1 < length and not (text[i] == "*" and text[i + 1] == "/"):
                    i += 1
                i += 2
                continue

        out.append(ch)
        i += 1

    stripped = "".join(out)
    # Remove trailing commas before } or ] outside strings.
    return re.sub(r",(\s*[}\]])", r"\1", stripped)


def parse_jsonc(text: str) -> object:
    """Parse a JSON or commented ST4 JSON resource."""
    return json.loads(strip_jsonc(text))


def collect_entries(repo_root: Path) -> List[Tuple[str, Path]]:
    """Collect (archive_member_posix, source_path) entries in sorted order."""
    plugin_dir = repo_root / "plugin"
    if not plugin_dir.is_dir():
        raise FileNotFoundError(f"Plugin directory not found: {plugin_dir}")

    entries: Dict[str, Path] = {}
    for path in sorted(plugin_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(plugin_dir)
        rel_posix = "/".join(rel.parts)
        if _is_allowed_plugin_relpath(rel_posix):
            entries[rel_posix] = path

    license_path = repo_root / "LICENSE"
    if license_path.is_file():
        entries["LICENSE"] = license_path

    missing = sorted(REQUIRED_ARCHIVE_FILES - set(entries.keys()))
    if missing:
        raise FileNotFoundError("Missing required package files: " + ", ".join(missing))

    return sorted(entries.items(), key=lambda item: item[0])


def build_package(repo_root: Path, output_path: Path) -> str:
    """Build a deterministic .sublime-package archive and return its SHA-256 hex digest."""
    entries = collect_entries(repo_root)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(str(output_path), mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for member, source_path in entries:
            data = source_path.read_bytes()
            if _needs_lf_normalization(member):
                data = _normalize_lf(data)

            info = zipfile.ZipInfo(filename=member, date_time=FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = UNIX_CREATE_SYSTEM
            info.external_attr = FILE_MODE_UNIX
            zf.writestr(info, data)

    return sha256_file(output_path)


def sha256_file(path: Path) -> str:
    """Return the lowercase SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_package(archive_path: Path, expected_entries: Optional[Set[str]] = None) -> List[str]:
    """Verify archive contents, metadata, JSONC syntax, and zipimport of core."""
    errors: List[str] = []
    if not archive_path.is_file():
        return [f"Archive not found: {archive_path}"]

    with zipfile.ZipFile(str(archive_path), mode="r") as zf:
        names = zf.namelist()
        if names != sorted(names):
            errors.append("Archive entries are not lexicographically sorted.")
        if len(names) != len(set(names)):
            errors.append("Archive contains duplicate entries.")

        name_set = set(names)
        for member in names:
            if not is_allowed_archive_member(member):
                errors.append(f"Disallowed archive member: {member}")

        missing = sorted(REQUIRED_ARCHIVE_FILES - name_set)
        if missing:
            errors.append("Missing required archive members: " + ", ".join(missing))

        if expected_entries is not None:
            extra = sorted(name_set - expected_entries)
            absent = sorted(expected_entries - name_set)
            if extra:
                errors.append("Unexpected archive members: " + ", ".join(extra))
            if absent:
                errors.append("Missing expected archive members: " + ", ".join(absent))

        for info in zf.infolist():
            if info.date_time != FIXED_ZIP_DATE_TIME:
                errors.append(f"Non-deterministic timestamp on {info.filename}: {info.date_time}")
            if info.external_attr != FILE_MODE_UNIX:
                errors.append(
                    f"Unexpected file mode on {info.filename}: {oct(info.external_attr >> 16)}"
                )

        if ".python-version" in name_set:
            py_ver = zf.read(".python-version")
            if py_ver != EXPECTED_PYTHON_VERSION:
                errors.append(
                    f".python-version must be {EXPECTED_PYTHON_VERSION!r}, got {py_ver!r}"
                )

        for member in names:
            if member.endswith(
                (
                    ".sublime-settings",
                    ".sublime-keymap",
                    ".sublime-commands",
                    ".sublime-menu",
                )
            ):
                raw = zf.read(member).decode("utf-8")
                try:
                    parse_jsonc(raw)
                except ValueError as exc:
                    errors.append(f"Failed to parse {member}: {exc}")

        if "sublime_diff_editor.py" in name_set and "core/__init__.py" in name_set:
            check_code = r"""
import importlib
import importlib.abc
import importlib.machinery
import sys
import types
import zipfile

pkg_name = "SublimeDiffEditor"
archive = sys.argv[1]
zf = zipfile.ZipFile(archive, "r")
members = set(zf.namelist())

# Mirror ST4's sublime_plugin.ZipLoader: mount archive under package namespace
# WITHOUT adding archive root to sys.path.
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
ver_mod = importlib.import_module(pkg_name + ".core.version")
assert ver_mod.__version__, "empty version"
assert hasattr(mod, "SublimeDiffEditorCompareActiveWithCommand"), "missing command"
assert hasattr(mod, "SublimeDiffEditorEventListener"), "missing listener"
assert "core" not in sys.modules, "unexpected top-level core module"
assert "st4" not in sys.modules, "unexpected top-level st4 module"
reloaded = importlib.reload(mod)
assert hasattr(
    reloaded, "SublimeDiffEditorCompareActiveWithCommand"
), "missing command after reload"
assert "core" not in sys.modules and "st4" not in sys.modules
zf.close()
"""
            proc = subprocess.run(
                [sys.executable, "-I", "-c", check_code, str(archive_path.resolve())],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                stderr = (proc.stderr or proc.stdout).strip()
                errors.append(f"ST4 package-namespace load check failed: {stderr}")

    return errors


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build and optionally verify SublimeDiffEditor.sublime-package."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output .sublime-package path (default: dist/SublimeDiffEditor.sublime-package).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify archive allowlist, metadata, JSONC resources, and core zipimport.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify an existing archive at --output without rebuilding it.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to parent of scripts/).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for building and verifying SublimeDiffEditor.sublime-package."""
    args = _parse_args(argv)
    repo_root = args.repo_root.resolve()
    output_path = args.output
    if not output_path.is_absolute():
        output_path = Path.cwd() / output_path

    if args.verify_only:
        errors = verify_package(output_path)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        digest = sha256_file(output_path)
        print(f"SHA256 {digest}  {output_path}")
        return 0

    try:
        entries = collect_entries(repo_root)
        digest = build_package(repo_root, output_path)
    except (FileNotFoundError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.verify:
        expected_set = {member for member, _ in entries}
        errors = verify_package(output_path, expected_entries=expected_set)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1

    print(f"SHA256 {digest}  {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
