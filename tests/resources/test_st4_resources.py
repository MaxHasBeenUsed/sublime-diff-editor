"""Layer 4 static validation for shipped plugin/*.sublime-* resources and version metadata."""

import ast
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest

from plugin.core.session_state import DEFAULT_SETTINGS_DICT
from plugin.core.version import __version__

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugin"
KEYMAP_FILES = [
    "Default (Windows).sublime-keymap",
    "Default (Linux).sublime-keymap",
    "Default (OSX).sublime-keymap",
]
MENU_FILES = [
    "Main.sublime-menu",
    "Side Bar.sublime-menu",
    "Tab Context.sublime-menu",
    "Context.sublime-menu",
]
COMMAND_FILES = ["Default.sublime-commands"]


def strip_jsonc(text: str) -> str:
    """Strip // line comments, /* */ block comments, and trailing commas outside strings."""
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

        if ch == ",":
            # Drop trailing comma if only whitespace and comments precede } or ].
            j = i + 1
            while j < length:
                c = text[j]
                if c in " \t\r\n":
                    j += 1
                    continue
                if c == "/" and j + 1 < length and text[j + 1] == "/":
                    j += 2
                    while j < length and text[j] != "\n":
                        j += 1
                    continue
                if c == "/" and j + 1 < length and text[j + 1] == "*":
                    j += 2
                    while j + 1 < length and not (text[j] == "*" and text[j + 1] == "/"):
                        j += 1
                    j += 2
                    continue
                break
            if j < length and text[j] in "}]":
                i += 1
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def parse_jsonc(text: str) -> Any:
    """Parse JSONC content using standard json.loads after comment/trailing-comma removal."""
    return json.loads(strip_jsonc(text))


def _class_name_to_command_id(class_name: str) -> str:
    base = class_name[:-7] if class_name.endswith("Command") else class_name
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", base)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _collect_commands_from_obj(obj: Any, out: Set[str]) -> None:
    if isinstance(obj, dict):
        cmd = obj.get("command")
        if isinstance(cmd, str) and cmd.startswith("sublime_diff_editor_"):
            out.add(cmd)
        children = obj.get("children")
        if isinstance(children, list):
            for child in children:
                _collect_commands_from_obj(child, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_commands_from_obj(item, out)


def _read_pyproject_version() -> str:
    pyproject_path = ROOT / "pyproject.toml"
    raw = pyproject_path.read_text(encoding="utf-8")
    try:
        import tomllib  # type: ignore[import-not-found]

        data = tomllib.loads(raw)
        return str(data["project"]["version"])
    except ImportError:
        match = re.search(
            r'(?ms)^\[project\]\s*.*?^version\s*=\s*"([^"]+)"',
            raw,
        )
        assert match is not None, "could not locate [project].version in pyproject.toml"
        return match.group(1)


def _defined_command_classes_via_ast(commands_py: Path) -> Dict[str, str]:
    """Return mapping of command_id -> ClassName parsed via AST (never importing sublime)."""
    tree = ast.parse(commands_py.read_text(encoding="utf-8"), feature_version=(3, 8))
    mapping: Dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name.endswith("Command"):
            mapping[_class_name_to_command_id(node.name)] = node.name
    return mapping


def _reexported_names_via_ast(entrypoint_py: Path) -> Set[str]:
    """Return names imported from st4.commands (or __all__) in plugin/sublime_diff_editor.py."""
    tree = ast.parse(entrypoint_py.read_text(encoding="utf-8"), feature_version=(3, 8))
    imported: Set[str] = set()
    has_star = False
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module == "st4.commands":
            for alias in node.names:
                if alias.name == "*":
                    has_star = True
                else:
                    imported.add(alias.asname or alias.name)
    if has_star:
        return {"*"}
    return imported


@pytest.mark.unit
def test_jsonc_parser_preserves_string_literals_and_strips_comments_and_trailing_commas() -> None:
    sample = """
    {
        // line comment
        "url": "https://example.com/*not-a-comment*/",
        "pattern": "a,}", /* block
        comment */
        "items": [1, 2, /* trailing */ ],
    }
    """
    parsed = parse_jsonc(sample)
    assert parsed == {
        "url": "https://example.com/*not-a-comment*/",
        "pattern": "a,}",
        "items": [1, 2],
    }


@pytest.mark.unit
def test_all_shipped_sublime_resources_parse_cleanly() -> None:
    resources = sorted(PLUGIN_DIR.glob("*.sublime-*"))
    assert resources, "expected plugin/*.sublime-* resources"
    for path in resources:
        parsed = parse_jsonc(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, (dict, list)), f"{path.name} did not parse to dict or list"


@pytest.mark.unit
def test_settings_resource_matches_default_settings_dict_exactly() -> None:
    settings_path = PLUGIN_DIR / "SublimeDiffEditor.sublime-settings"
    parsed = parse_jsonc(settings_path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    assert len(DEFAULT_SETTINGS_DICT) == 33
    assert set(parsed.keys()) == set(DEFAULT_SETTINGS_DICT.keys())
    assert parsed == DEFAULT_SETTINGS_DICT


@pytest.mark.unit
def test_keymaps_have_exact_10_bindings_and_no_global_bindings() -> None:
    allowed_context_keys = {"diff_session_active", "diff_proxy_view"}
    for filename in KEYMAP_FILES:
        path = PLUGIN_DIR / filename
        entries = parse_jsonc(path.read_text(encoding="utf-8"))
        assert isinstance(entries, list), f"{filename} must be a JSON array"
        assert len(entries) == 10, f"{filename} must contain exactly 10 bindings"
        for idx, entry in enumerate(entries):
            assert isinstance(entry, dict)
            cmd = entry.get("command")
            assert isinstance(cmd, str) and cmd.startswith("sublime_diff_editor_")
            keys = entry.get("keys")
            assert isinstance(keys, list) and len(keys) >= 1
            context = entry.get("context")
            assert isinstance(context, list) and len(context) >= 1, (
                f"{filename}[{idx}] ({cmd}) is missing a context guard (global binding forbidden)"
            )
            assert any(
                isinstance(clause, dict) and clause.get("key") in allowed_context_keys
                for clause in context
            ), f"{filename}[{idx}] ({cmd}) must gate on diff_session_active or diff_proxy_view"


@pytest.mark.unit
def test_main_menu_modifies_only_preferences() -> None:
    menu_path = PLUGIN_DIR / "Main.sublime-menu"
    entries = parse_jsonc(menu_path.read_text(encoding="utf-8"))
    assert isinstance(entries, list)
    assert len(entries) == 1, "Main.sublime-menu must modify only the Preferences menu"
    top = entries[0]
    assert isinstance(top, dict)
    assert top.get("id") == "preferences" or top.get("caption") == "Preferences"


@pytest.mark.unit
def test_version_matches_pyproject_toml() -> None:
    assert __version__ == _read_pyproject_version()


@pytest.mark.unit
def test_all_referenced_command_ids_exist_and_are_reexported() -> None:
    referenced: Set[str] = set()
    for filename in KEYMAP_FILES + MENU_FILES + COMMAND_FILES:
        data = parse_jsonc((PLUGIN_DIR / filename).read_text(encoding="utf-8"))
        _collect_commands_from_obj(data, referenced)

    assert referenced, "expected sublime_diff_editor_* command references in ST4 resources"

    commands_py = PLUGIN_DIR / "st4" / "commands.py"
    entrypoint_py = PLUGIN_DIR / "sublime_diff_editor.py"
    assert commands_py.is_file(), f"missing {commands_py}"
    assert entrypoint_py.is_file(), f"missing {entrypoint_py}"

    defined = _defined_command_classes_via_ast(commands_py)
    reexported = _reexported_names_via_ast(entrypoint_py)

    missing_defs = sorted(cmd for cmd in referenced if cmd not in defined)
    assert missing_defs == [], f"commands missing in st4/commands.py: {missing_defs}"

    if "*" not in reexported:
        missing_exports = sorted(
            f"{cmd} ({defined[cmd]})" for cmd in referenced if defined[cmd] not in reexported
        )
        assert missing_exports == [], (
            f"commands not re-exported in sublime_diff_editor.py: {missing_exports}"
        )


@pytest.mark.unit
def test_package_control_repository_json_is_valid_and_in_sync() -> None:
    repo_path = ROOT / "repository.json"
    assert repo_path.is_file(), "missing repository.json at repository root"

    data = json.loads(repo_path.read_text(encoding="utf-8"))
    assert data.get("schema_version") == "3.0.0"

    packages = data.get("packages")
    assert isinstance(packages, list) and len(packages) == 1

    pkg = packages[0]
    assert pkg.get("name") == "SublimeDiffEditor"

    releases = pkg.get("releases")
    assert isinstance(releases, list) and len(releases) >= 1

    latest = releases[0]
    assert latest.get("sublime_text") == ">=4000"
    assert latest.get("version") == __version__
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", latest.get("date", ""))
    expected_suffix = f"/v{__version__}/SublimeDiffEditor.sublime-package"
    assert latest.get("url", "").endswith(expected_suffix)
