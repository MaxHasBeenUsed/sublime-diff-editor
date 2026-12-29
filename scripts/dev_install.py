#!/usr/bin/env python3
"""Local Sublime Text 4 dev-link and QA package install helper.

Uses only the Python 3.8+ standard library.
"""

import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

PACKAGE_NAME = "SublimeDiffEditor"
HARNESS_NAME = "SublimeDiffEditorHarness"
PACKAGE_ARCHIVE_NAME = "SublimeDiffEditor.sublime-package"


def detect_st_data_dir() -> Path:
    """Auto-detect the Sublime Text 4 Data directory for the current platform."""
    if os.name == "nt" or sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise RuntimeError("APPDATA environment variable is not set; pass --st-data-dir.")
        return Path(appdata) / "Sublime Text"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Sublime Text"
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "sublime-text"


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name == "nt" or sys.platform == "win32":
        try:
            st = os.lstat(str(path))
        except OSError:
            return False
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & reparse_flag)
    return False


def _remove_path(path: Path, force: bool, label: str) -> bool:
    """Remove a symlink, junction, file, or (only with force=True) a real directory."""
    if not path.exists() and not _is_link_or_junction(path):
        return False

    if _is_link_or_junction(path):
        if os.name == "nt" or sys.platform == "win32":
            os.rmdir(str(path))
        else:
            path.unlink()
        print(f"Removed {label} link: {path}")
        return True

    if path.is_file():
        path.unlink()
        print(f"Removed {label} file: {path}")
        return True

    if path.is_dir():
        if not force:
            raise RuntimeError(
                f"Refusing to delete non-link directory {path}. "
                "Re-run with --force if you intend to remove it."
            )
        shutil.rmtree(str(path))
        print(f"Removed {label} directory: {path}")
        return True

    return False


def _create_dir_link(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt" or sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dest), str(source)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"Failed to create junction {dest} -> {source}: {detail}")
    else:
        os.symlink(str(source), str(dest), target_is_directory=True)
    print(f"Linked {dest} -> {source}")


def cmd_link(
    repo_root: Path,
    st_data_dir: Path,
    with_harness: bool,
    force: bool,
) -> int:
    """Link plugin/ (and optionally tests/st4_harness/) into ST4 Packages/."""
    plugin_src = repo_root / "plugin"
    if not plugin_src.is_dir():
        raise RuntimeError(f"Plugin directory not found: {plugin_src}")

    packages_dir = st_data_dir / "Packages"
    installed_pkg = st_data_dir / "Installed Packages" / PACKAGE_ARCHIVE_NAME
    if installed_pkg.exists() or installed_pkg.is_symlink():
        print(f"Warning: removing conflicting installed package: {installed_pkg}")
        installed_pkg.unlink()

    plugin_dest = packages_dir / PACKAGE_NAME
    _remove_path(plugin_dest, force=force, label=PACKAGE_NAME)
    _create_dir_link(plugin_src.resolve(), plugin_dest)

    if with_harness:
        harness_src = repo_root / "tests" / "st4_harness"
        if not harness_src.is_dir():
            raise RuntimeError(f"Harness directory not found: {harness_src}")
        harness_dest = packages_dir / HARNESS_NAME
        _remove_path(harness_dest, force=force, label=HARNESS_NAME)
        _create_dir_link(harness_src.resolve(), harness_dest)

    return 0


def cmd_install_pkg(repo_root: Path, st_data_dir: Path, force: bool) -> int:
    """Build SublimeDiffEditor.sublime-package and install it into ST4 Installed Packages/."""
    builder = repo_root / "scripts" / "build_package.py"
    archive_path = repo_root / "dist" / PACKAGE_ARCHIVE_NAME
    subprocess.run(
        [sys.executable, str(builder), "--output", str(archive_path)],
        check=True,
        cwd=str(repo_root),
    )

    plugin_link = st_data_dir / "Packages" / PACKAGE_NAME
    _remove_path(plugin_link, force=force, label=PACKAGE_NAME)

    installed_dir = st_data_dir / "Installed Packages"
    installed_dir.mkdir(parents=True, exist_ok=True)
    dest = installed_dir / PACKAGE_ARCHIVE_NAME
    shutil.copy2(str(archive_path), str(dest))
    print(f"Installed package: {dest}")
    return 0


def cmd_uninstall(st_data_dir: Path, force: bool) -> int:
    """Remove dev links and installed package from ST4 Data directory."""
    packages_dir = st_data_dir / "Packages"
    _remove_path(packages_dir / PACKAGE_NAME, force=force, label=PACKAGE_NAME)
    _remove_path(packages_dir / HARNESS_NAME, force=force, label=HARNESS_NAME)
    installed_pkg = st_data_dir / "Installed Packages" / PACKAGE_ARCHIVE_NAME
    _remove_path(installed_pkg, force=force, label=PACKAGE_ARCHIVE_NAME)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install or link SublimeDiffEditor into a local Sublime Text 4 Data directory."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    link_parser = subparsers.add_parser(
        "link",
        help="Link plugin/ into <ST Data>/Packages/SublimeDiffEditor.",
    )
    link_parser.add_argument(
        "--with-harness",
        action="store_true",
        help="Also link tests/st4_harness/ into <ST Data>/Packages/SublimeDiffEditorHarness.",
    )
    link_parser.add_argument(
        "--st-data-dir",
        type=Path,
        default=None,
        help="Override auto-detected Sublime Text 4 Data directory.",
    )
    link_parser.add_argument(
        "--force",
        action="store_true",
        help="Allow replacing an existing non-link directory.",
    )

    install_parser = subparsers.add_parser(
        "install-pkg",
        help="Build and copy dist/SublimeDiffEditor.sublime-package to Installed Packages/.",
    )
    install_parser.add_argument(
        "--st-data-dir",
        type=Path,
        default=None,
        help="Override auto-detected Sublime Text 4 Data directory.",
    )
    install_parser.add_argument(
        "--force",
        action="store_true",
        help="Allow removing an existing non-link Packages/SublimeDiffEditor directory.",
    )

    uninstall_parser = subparsers.add_parser(
        "uninstall",
        help="Remove SublimeDiffEditor links, harness link, and installed .sublime-package.",
    )
    uninstall_parser.add_argument(
        "--st-data-dir",
        type=Path,
        default=None,
        help="Override auto-detected Sublime Text 4 Data directory.",
    )
    uninstall_parser.add_argument(
        "--force",
        action="store_true",
        help="Allow deleting unrelated non-link directories.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for local ST4 dev/QA installation."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parent.parent

    try:
        st_data_dir = args.st_data_dir.resolve() if args.st_data_dir else detect_st_data_dir()
        if args.command == "link":
            return cmd_link(
                repo_root=repo_root,
                st_data_dir=st_data_dir,
                with_harness=args.with_harness,
                force=args.force,
            )
        if args.command == "install-pkg":
            return cmd_install_pkg(
                repo_root=repo_root,
                st_data_dir=st_data_dir,
                force=args.force,
            )
        if args.command == "uninstall":
            return cmd_uninstall(st_data_dir=st_data_dir, force=args.force)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
