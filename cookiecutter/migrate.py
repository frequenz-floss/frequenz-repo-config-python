#!/usr/bin/env python3
# License: MIT
# Copyright © 2024 Frequenz Energy-as-a-Service GmbH

"""Script to migrate existing projects to new versions of the cookiecutter template.

This script migrates existing projects to new versions of the cookiecutter
template, removing the need to completely regenerate the project from
scratch.

To run it, the simplest way is to fetch it from GitHub and run it directly:

    curl -sSLf https://raw.githubusercontent.com/frequenz-floss/frequenz-repo-config-python/<tag>/cookiecutter/migrate.py | python3

Make sure to replace the `<tag>` to the version you want to migrate to in the URL.

For jumping multiple versions you should run the script multiple times, once
for each version.

And remember to follow any manual instructions for each run.
"""  # noqa: E501

# R0801 is similarity detection, as the template is always similar to the current script
# pylint: disable=too-many-lines, too-many-locals, too-many-branches, too-many-statements, R0801

import ast
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, SupportsIndex

_manual_steps: list[str] = []  # pylint: disable=invalid-name


def main() -> None:
    """Run the migration steps."""
    # Add a separation line like this one after each migration step.
    print("=" * 72)
    print("Fixing the location of the mkdocstrings `paths` key in mkdocs.yml...")
    migrate_mkdocstrings_paths()
    print("=" * 72)
    print("Configuring mypy to check paths instead of packages...")
    migrate_mypy_files()
    print("=" * 72)
    print("Enabling mkdocstrings relative cross-references in mkdocs.yml...")
    enable_mkdocstrings_relative_crossrefs()
    print("=" * 72)
    print("Adding the griffe-frequenz-core dependency...")
    migrate_griffe_frequenz_core_dependency()
    print("=" * 72)
    print("Enabling the griffe-frequenz-core extension in mkdocs.yml...")
    migrate_griffe_frequenz_core_extension()
    print("=" * 72)
    print("Adding the `Deprecated` admonition style to mkdocstrings.css...")
    migrate_deprecated_admonition_css()
    print("=" * 72)
    print("Converting deprecation admonitions and finding the undocumented ones...")
    migrate_deprecation_admonitions()
    print("=" * 72)
    print("Making the use of our own deprecated symbols an error in pytest...")
    migrate_own_deprecations_are_errors()
    print("=" * 72)
    print("Only creating the repo-config migration app token for Dependabot...")
    migrate_repo_config_migration_workflow()
    print("=" * 72)
    print("Removing `license-files` from pyproject.toml if there is no LICENSE...")
    migrate_license_files()
    print("=" * 72)
    print("Checking that the `pull_request_target` workflows are not blocked...")
    check_pull_request_target_policy()
    print("=" * 72)
    print()

    if _manual_steps:
        print(
            "\033[5;33m⚠️⚠️⚠️\033[0;33m Remember to check the manual steps: \033[5;33m⚠️⚠️⚠️\033[0m"
        )
        for n, step in enumerate(_manual_steps, start=1):
            print(f"\033[5;33m⚠️⚠️⚠️   \033[0;33m{n}. {step}\033[0m")
        print()

        print(
            "\033[5;31m❌\033[0;31m Migration script finished but requires manual "
            "intervention \033[5;31m❌\033[0m"
        )
        print()

        sys.exit(len(_manual_steps))

    print("\033[0;32m       ✅ Migration script finished successfully ✅\033[0m")
    print()


def apply_patch(patch_content: str) -> None:
    """Apply a patch using the patch utility."""
    subprocess.run(["patch", "-p1"], input=patch_content.encode(), check=True)


def replace_file_atomically(  # noqa; DOC501, DOC503
    filepath: str | Path, new_content: str
) -> None:
    """Replace a file atomically with the given content.

    The replacement is done atomically by writing to a temporary file in the
    same directory and then moving it to the target location.

    Args:
        filepath: The path to the file to replace.
        new_content: The content to write to the file.
    """
    if isinstance(filepath, str):
        filepath = Path(filepath)

    tmp_dir = filepath.parent
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # pylint: disable-next=consider-using-with
    tmp = tempfile.NamedTemporaryFile(mode="w", dir=tmp_dir, delete=False)

    try:
        st = None
        try:
            st = os.stat(filepath)
        except FileNotFoundError:
            st = None

        tmp.write(new_content)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()

        if st is not None:
            os.chmod(tmp.name, st.st_mode)

        os.replace(tmp.name, filepath)

    except BaseException:
        tmp.close()
        os.unlink(tmp.name)
        raise


def replace_file_contents_atomically(  # noqa; DOC501
    filepath: str | Path,
    old: str,
    new: str,
    count: SupportsIndex = -1,
    *,
    content: str | None = None,
) -> None:
    """Replace a file atomically with new content.

    The replacement is done atomically by writing to a temporary file and
    then moving it to the target location.

    Args:
        filepath: The path to the file to replace.
        old: The string to replace.
        new: The string to replace it with.
        count: The maximum number of occurrences to replace. If negative, all occurrences are
            replaced.
        content: The content to replace. If not provided, the file is read from disk.
    """
    if isinstance(filepath, str):
        filepath = Path(filepath)

    if content is None:
        content = filepath.read_text(encoding="utf-8")

    replace_file_atomically(filepath, content.replace(old, new, count))


def calculate_file_sha256_skip_lines(filepath: Path, skip_lines: int) -> str | None:
    """Calculate SHA256 of file contents excluding the first N lines.

    Args:
        filepath: Path to the file to hash
        skip_lines: Number of lines to skip at the beginning

    Returns:
        The SHA256 hex digest, or None if the file doesn't exist
    """
    if not filepath.exists():
        return None

    # Read file and normalize line endings to LF
    content = filepath.read_text(encoding="utf-8").replace("\r\n", "\n")
    # Skip first N lines and ensure there's a trailing newline
    remaining_content = "\n".join(content.splitlines()[skip_lines:]) + "\n"
    return hashlib.sha256(remaining_content.encode()).hexdigest()


def find_ruleset(name: str) -> dict[str, Any] | None:
    """Find a repository ruleset by name using the GitHub API.

    Args:
        name: The name of the ruleset to search for.

    Returns:
        The ruleset summary dict (id, name, …) if found, or ``None`` if not
        found or if the API call failed (a diagnostic is printed in the latter
        case).
    """
    try:
        stdout = subprocess.check_output(
            ["gh", "api", "repos/:owner/:repo/rulesets"],
            text=True,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        print("  gh CLI not found; cannot query rulesets via the GitHub API.")
        return None
    except subprocess.CalledProcessError as exc:
        print(f"  Failed to list rulesets: {exc.stderr.strip()}")
        return None

    rulesets: list[dict[str, Any]] = json.loads(stdout)
    return next((r for r in rulesets if r.get("name") == name), None)


def get_ruleset(ruleset: str | int) -> dict[str, Any] | None:
    """Fetch the full details of a repository ruleset by name or ID.

    Args:
        ruleset: The ruleset name (``str``) or numeric ruleset ID (``int``).

    Returns:
        The full ruleset dict, or ``None`` if the ruleset could not be found
        or the API call failed (a diagnostic is printed).
    """
    ruleset_id = ruleset
    if isinstance(ruleset, str):
        entry = find_ruleset(ruleset)
        if entry is None:
            return None
        ruleset_id = entry["id"]

    try:
        stdout = subprocess.check_output(
            ["gh", "api", f"repos/:owner/:repo/rulesets/{ruleset_id}"],
            text=True,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        print(f"  Failed to fetch ruleset {ruleset_id}: {exc.stderr.strip()}")
        return None

    return json.loads(stdout)  # type: ignore[no-any-return]


def update_ruleset(ruleset_id: int, config: dict[str, Any]) -> bool:
    """Update a repository ruleset via the GitHub API.

    Only ``name``, ``target``, ``enforcement``, ``conditions``, ``rules``,
    and ``bypass_actors`` are sent (explicit allowlist to avoid sending
    read-only fields back to the API).

    Args:
        ruleset_id: The numeric ruleset ID to update.
        config: The full ruleset dict (as returned by :func:`get_ruleset`)
            with the desired changes already applied in-memory.

    Returns:
        ``True`` on success, ``False`` if the API call failed (a diagnostic
        is printed).
    """
    payload: dict[str, Any] = {
        "name": config["name"],
        "target": config["target"],
        "enforcement": config["enforcement"],
        "conditions": config["conditions"],
        "rules": config["rules"],
    }
    if "bypass_actors" in config:
        payload["bypass_actors"] = config["bypass_actors"]

    try:
        subprocess.check_output(
            [
                "gh",
                "api",
                "-X",
                "PUT",
                f"repos/:owner/:repo/rulesets/{ruleset_id}",
                "--input",
                "-",
            ],
            input=json.dumps(payload),
            text=True,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        print(f"  Failed to update ruleset {ruleset_id}: {exc.stderr.strip()}")
        return False

    return True


def get_ruleset_settings_url() -> str | None:
    """Return the URL to the repository's ruleset settings page.

    Returns:
        The URL as a string, or ``None`` if it could not be determined.
    """
    try:
        stdout = subprocess.check_output(
            ["gh", "repo", "view", "--json", "owner,name"],
            text=True,
            stderr=subprocess.PIPE,
        )
        info: dict[str, Any] = json.loads(stdout)
        org = info["owner"]["login"]
        repo = info["name"]
        return f"https://github.com/{org}/{repo}/settings/rules"
    except (subprocess.CalledProcessError, KeyError, json.JSONDecodeError):
        return None


def read_cookiecutter_str_var(name: str) -> str | None:
    """Read a cookiecutter variable from the replay file."""
    replay_path = Path(".cookiecutter-replay.json")
    if not replay_path.exists():
        return None

    try:
        data = json.loads(replay_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    cookiecutter_data = data.get("cookiecutter")
    if not isinstance(cookiecutter_data, dict):
        return None

    value = cookiecutter_data.get(name)
    if not isinstance(value, str):
        return None

    return value


def migrate_mkdocstrings_paths() -> None:
    """Move the mkdocstrings `paths` key under the `python` handler.

    The key belongs to `plugins.mkdocstrings.handlers.python.paths`, but two
    older versions of the template put it elsewhere:

    * Inside `handlers.python.options`, where mkdocstrings ignores it, so the
      source tree is never added to `sys.path`.
    * Directly under `handlers`, where mkdocstrings reads it as a handler name
      and aborts the build with `ModuleNotFoundError: No module named
      'mkdocstrings_handlers.paths'`.

    Both are rewritten to the correct location, and a file that already has it
    there is left untouched. A missing `mkdocs.yml` or a missing `handlers`
    block is reported as a manual step, since every project is expected to have
    both.
    """
    mkdocs_yml = Path("mkdocs.yml")
    handlers_key = "      handlers:"
    python_key = "        python:"
    # Under `handlers` and inside `handlers.python.options`, respectively.
    bad_paths_keys = ("        paths:", "            paths:")

    if not mkdocs_yml.exists():
        manual_step(
            f"{mkdocs_yml} does not exist. Every project should have one; "
            "please check why it is missing and make sure the mkdocstrings "
            "`paths` key sits under `handlers.python`."
        )
        return

    try:
        lines = mkdocs_yml.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError as exc:
        manual_step(
            f"Failed to read {mkdocs_yml}: {exc}. Please make sure the "
            "mkdocstrings `paths` key sits under `handlers.python` manually."
        )
        return

    handlers_index = next(
        (i for i, line in enumerate(lines) if line.startswith(handlers_key)), None
    )
    if handlers_index is None:
        manual_step(
            f"{mkdocs_yml} has no mkdocstrings `handlers` configuration. Every "
            "project should have one; please check why it is missing and make "
            "sure the `paths` key sits under `handlers.python`."
        )
        return

    # The handlers block ends at the first non-blank line indented at most as
    # much as the `handlers:` key itself.
    block_end = len(lines)
    for index in range(handlers_index + 1, len(lines)):
        line = lines[index]
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            block_end = index
            break
    block = range(handlers_index + 1, block_end)

    bad_index = next(
        (i for i in block if lines[i].startswith(bad_paths_keys)),
        None,
    )
    if bad_index is None:
        print(f"  Skipped {mkdocs_yml}: `paths` key already in the right place")
        return

    python_index = next((i for i in block if lines[i].startswith(python_key)), None)
    if python_index is None:
        manual_step(
            f"{mkdocs_yml} has a misplaced `paths` key but no `python` handler; "
            "please move the key manually."
        )
        return

    paths_value = lines[bad_index].split(":", 1)[1].strip()
    if not paths_value:
        manual_step(
            f"The `paths` key in {mkdocs_yml} spans several lines; please move "
            "it under the `python` handler manually."
        )
        return

    del lines[bad_index]
    if bad_index < python_index:
        python_index -= 1
    lines.insert(python_index + 1, f"          paths: {paths_value}\n")

    try:
        replace_file_atomically(mkdocs_yml, "".join(lines))
        print(f"  Updated {mkdocs_yml}: moved `paths` under the `python` handler")
    except OSError as exc:
        manual_step(
            f"Failed to update {mkdocs_yml}: {exc}. Please move the "
            "mkdocstrings `paths` key under `handlers.python` manually."
        )


def migrate_mypy_files() -> None:
    """Replace the mypy `packages` option with `mypy_path` and `files`.

    With `packages`, a plain `mypy` run only checks the listed packages, so any
    other package in the source directory is never checked, and the nox session
    had to run `mypy` a second time to check tests, docs, etc. Now `mypy` gets
    every path to check from `files`, and the nox session just runs `mypy`.

    The source directory is taken from an existing `mypy_path`, or else it is
    whichever of `src` or `py` contains the configured packages. Other than
    that, only well-known locations are added to `files`, and only if they have
    Python files, as `mypy` fails if a configured path doesn't exist or has no
    Python files. Python files anywhere else are reported as a manual step, as
    only a human can tell whether they should be checked.

    Anything that doesn't fit what the template generates is reported as a
    manual step too.
    """
    pyproject_toml = Path("pyproject.toml")
    if not pyproject_toml.exists():
        manual_step(
            f"{pyproject_toml} does not exist. Every project should have one; "
            "please check why it is missing and configure mypy with `mypy_path` "
            "and `files` instead of `packages` manually."
        )
        return

    try:
        content = pyproject_toml.read_text(encoding="utf-8")
        pyproject = tomllib.loads(content)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        manual_step(
            f"Failed to read {pyproject_toml}: {exc}. Please configure mypy with "
            "`mypy_path` and `files` instead of `packages` manually."
        )
        return

    mypy_config = pyproject.get("tool", {}).get("mypy")
    if mypy_config is None:
        manual_step(
            f"{pyproject_toml} has no `[tool.mypy]` section. Every project should "
            "have one; please check why it is missing and configure mypy with "
            "`mypy_path` and `files`."
        )
        return

    packages = mypy_config.get("packages")
    if "files" in mypy_config:
        if packages is None:
            print(f"  Skipped {pyproject_toml}: mypy already configured with `files`")
            _report_mypy_unchecked_files(mypy_config, _list_python_files())
        else:
            manual_step(
                f"{pyproject_toml} sets both `packages` and `files` for mypy, "
                "which mypy refuses to run with. Please remove `packages` and make "
                "sure `files` lists every path to check."
            )
        return

    if not isinstance(packages, list) or not packages:
        manual_step(
            f"{pyproject_toml} sets neither `packages` nor `files` for mypy. Please "
            "configure `mypy_path` and `files` manually, otherwise `mypy` has "
            "nothing to check."
        )
        return

    mypy_path = mypy_config.get("mypy_path")
    source_dir: str | None = None
    if isinstance(mypy_path, str) and not any(sep in mypy_path for sep in ",:"):
        source_dir = mypy_path
    elif mypy_path is None:
        source_dir = next(
            (
                path
                for path in ("src", "py")
                if all(Path(path, *str(pkg).split(".")).is_dir() for pkg in packages)
            ),
            None,
        )
    if source_dir is None or not all(
        Path(source_dir, *str(pkg).split(".")).is_dir() for pkg in packages
    ):
        manual_step(
            "Couldn't find the source directory containing the mypy packages "
            f"{packages}. Please replace `packages` in {pyproject_toml} with "
            "`mypy_path` (the source directory) and `files` (the source directory "
            "plus tests, docs, noxfile.py, etc.) manually."
        )
        return

    lines = content.splitlines(keepends=True)
    packages_index: int | None = None
    section: str | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
        elif section == "[tool.mypy]" and stripped.startswith("packages"):
            packages_index = index
            break
    if packages_index is None or not lines[packages_index].rstrip().endswith("]"):
        manual_step(
            f"The mypy `packages` option in {pyproject_toml} is not in a single "
            "line; please replace it with `mypy_path` and `files` manually."
        )
        return

    python_files = _list_python_files()
    exclude = _parse_mypy_exclude(mypy_config)
    well_known = ("tests", "pytests", "examples", "benchmarks", "docs", "noxfile.py")
    files = [
        source_dir,
        *(p for p in well_known if _has_mypy_sources(p, python_files, exclude)),
    ]

    new_lines = [
        "# Paths checked when running `mypy` without arguments. They must all exist"
        " and\n",
        "# contain Python files. The nox `mypy` session warns about (and in CI fails"
        " on)\n",
        "# Python files not covered here; use `exclude` for any that shouldn't be"
        " checked.\n",
    ]
    if mypy_path is None:
        new_lines.append(f'mypy_path = "{source_dir}"\n')
    files_toml = ", ".join(f'"{path}"' for path in files)
    new_lines.append(f"files = [{files_toml}]\n")
    lines[packages_index : packages_index + 1] = new_lines

    try:
        replace_file_atomically(pyproject_toml, "".join(lines))
        print(f"  Updated {pyproject_toml}: mypy now checks {files}")
    except OSError as exc:
        manual_step(
            f"Failed to update {pyproject_toml}: {exc}. Please replace the mypy "
            f"`packages` option with `files = {files}` manually."
        )
        return

    _report_mypy_unchecked_files({**mypy_config, "files": files}, python_files)


def _list_python_files() -> list[str] | None:
    """List the Python files in the repository with git.

    Returns:
        The tracked files plus the untracked files that are not ignored, or `None`
            if git can't be run or fails, for example outside a git repository.
    """
    try:
        output = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
            + ["--", "*.py", "*.pyi"],
            text=True,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    # Tracked files deleted from the working tree are listed too
    return [path for path in output.split("\0") if path and Path(path).is_file()]


def _parse_mypy_exclude(mypy_config: dict[str, Any]) -> list[str]:
    """Get the mypy `exclude` regular expressions, parsed like mypy does."""
    exclude = mypy_config.get("exclude", [])
    if isinstance(exclude, str):
        exclude = [exclude]
    return [str(rx).strip() for rx in exclude if str(rx).strip()]


def _parse_mypy_files(mypy_config: dict[str, Any]) -> list[str]:
    """Get the mypy `files` paths, expanded like mypy does, relative to the cwd."""
    files = mypy_config.get("files", [])
    if isinstance(files, str):
        files = files.split(",")
    checked: list[str] = []
    for entry in (str(e).strip() for e in files):
        if not entry:
            continue
        entry = os.path.expandvars(os.path.expanduser(entry))
        for path in glob.glob(entry, recursive=True) or [entry]:
            try:
                path = os.path.relpath(os.path.abspath(path))
            except ValueError:  # On Windows, a path on another drive
                continue
            checked.append(Path(path).as_posix())
    return checked


def _is_covered_by(path: str, entry: str) -> bool:
    """Tell whether mypy checks a file when given a path to check.

    Args:
        path: The file, relative to the current directory, in POSIX form.
        entry: The path given to mypy, in the same form.

    Returns:
        Whether `entry` is `path` itself, or a directory containing `path` in
            which mypy would find it (mypy skips some names when looking for files
            in a directory).
    """
    if path == entry:
        return True
    if entry == ".":
        relative = path
    elif path.startswith(f"{entry}/"):
        relative = path[len(entry) + 1 :]
    else:
        return False
    # mypy skips these when looking for files in a directory
    return not any(
        name in ("__pycache__", "site-packages", "node_modules") or name.startswith(".")
        for name in relative.split("/")
    )


def _is_excluded(path: str, exclude: list[str]) -> bool:
    """Tell whether a file, or any of its parent directories, matches `exclude`."""
    parts = path.split("/")
    candidates = [f"{'/'.join(parts[:i])}/" for i in range(1, len(parts))]
    return any(re.search(rx, c) for rx in exclude for c in [*candidates, path])


def _has_mypy_sources(
    path: str, python_files: list[str] | None, exclude: list[str]
) -> bool:
    """Tell whether mypy would find any Python file to check in a path.

    mypy aborts if a path in `files` doesn't exist, or is a directory where it
    finds no Python files, because they are all in directories it skips, or
    excluded.

    Args:
        path: The path to check, relative to the current directory.
        python_files: The Python files in the repository, as listed by git, or
            `None` if they couldn't be listed, to look for them in `path` instead.
        exclude: The mypy `exclude` regular expressions.

    Returns:
        Whether mypy would find at least one Python file to check in `path`.
    """
    if python_files is None:
        root = Path(path)
        found = [root] if root.is_file() else root.rglob("*.py*")
        python_files = [
            p.as_posix() for p in found if p.is_file() and p.suffix in (".py", ".pyi")
        ]
    # Explicitly listed files are checked even if they match `exclude`
    return any(
        _is_covered_by(file, path) and (file == path or not _is_excluded(file, exclude))
        for file in python_files
    )


def _report_mypy_unchecked_files(
    mypy_config: dict[str, Any], python_files: list[str] | None
) -> None:
    """Report the Python files known to git that mypy won't check as a manual step.

    A file is checked if it is covered by a path in `files` and doesn't match any
    of the `exclude` regular expressions, the same as the nox `mypy` session does:
    both options are parsed like mypy does, `files` entries are expanded (`~`,
    environment variables and globs) and made relative to the current directory,
    and files inside a directory entry are not covered if mypy would skip them
    when looking for files in that directory.
    """
    if python_files is None:
        manual_step(
            "Couldn't list the Python files in the repository with git. Please make "
            "sure the mypy `files` option in pyproject.toml covers all of them, or "
            "`exclude` the ones that shouldn't be checked."
        )
        return

    checked = _parse_mypy_files(mypy_config)
    exclude = _parse_mypy_exclude(mypy_config)

    groups: dict[str, int] = {}
    for path in python_files:
        if any(_is_covered_by(path, entry) for entry in checked):
            continue
        if _is_excluded(path, exclude):
            continue
        group = f"{path.split('/', 1)[0]}/" if "/" in path else path
        groups[group] = groups.get(group, 0) + 1

    if not groups:
        print("  No Python files found outside the paths mypy checks")
        return

    listing = ", ".join(
        (
            f"{group} ({count} file{'s' if count != 1 else ''})"
            if group.endswith("/")
            else group
        )
        for group, count in sorted(groups.items())
    )
    manual_step(
        f"Found Python files that mypy doesn't check: {listing}. Please add them to "
        "the mypy `files` option in pyproject.toml if they should be type-checked, "
        "or to `exclude` if not. Otherwise the nox `mypy` session warns about them, "
        "and fails in CI."
    )


def enable_mkdocstrings_relative_crossrefs() -> None:
    """Enable relative cross-references in the mkdocstrings Python handler.

    Adds `relative_crossrefs: true` to `plugins.mkdocstrings.handlers.python.options`,
    keeping the options in alphabetical order, as the template does. A file that
    already sets the option is left untouched, whatever its value, so a project
    that disabled it on purpose keeps it disabled.

    Anything that does not look like what the template generates is reported as
    a manual step instead of guessed at.
    """
    mkdocs_yml = Path("mkdocs.yml")
    option = "relative_crossrefs"
    manual_fix = (
        f"Please add `{option}: true` to "
        "`plugins.mkdocstrings.handlers.python.options` manually."
    )

    if not mkdocs_yml.exists():
        manual_step(
            f"{mkdocs_yml} does not exist. Every project should have one; "
            f"please check why it is missing. {manual_fix}"
        )
        return

    try:
        lines = mkdocs_yml.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError as exc:
        manual_step(f"Failed to read {mkdocs_yml}: {exc}. {manual_fix}")
        return

    if any(line.lstrip().startswith(f"{option}:") for line in lines):
        print(f"  Skipped {mkdocs_yml}: `{option}` already set")
        return

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip())

    def find_child(start: int, end: int, key: str) -> tuple[int, int] | None:
        """Find a key in `lines[start:end]` and the end of its block."""
        index = next(
            (i for i in range(start, end) if lines[i].rstrip() == key),
            None,
        )
        if index is None:
            return None
        indent = indent_of(key)
        # The block ends at the first non-blank line indented at most as much
        # as the key itself.
        block_end = next(
            (
                i
                for i in range(index + 1, end)
                if lines[i].strip() and indent_of(lines[i]) <= indent
            ),
            end,
        )
        return index, block_end

    options = None
    mkdocstrings = find_child(0, len(lines), "  - mkdocstrings:")
    if mkdocstrings is not None:
        handlers = find_child(mkdocstrings[0] + 1, mkdocstrings[1], "      handlers:")
        if handlers is not None:
            python = find_child(handlers[0] + 1, handlers[1], "        python:")
            if python is not None:
                options = find_child(python[0] + 1, python[1], "          options:")
    if options is None:
        manual_step(
            f"Could not find the mkdocstrings `handlers.python.options` block "
            f"in {mkdocs_yml}. {manual_fix}"
        )
        return

    options_index, options_end = options
    option_indent = " " * 12
    keys = [
        i
        for i in range(options_index + 1, options_end)
        if indent_of(lines[i]) == len(option_indent)
        and not lines[i].lstrip().startswith("#")
    ]
    if not keys:
        manual_step(
            f"The mkdocstrings `handlers.python.options` block in {mkdocs_yml} "
            f"is empty or has an unexpected indentation. {manual_fix}"
        )
        return

    # Insert before the first option sorting after ours, or after the last one
    # (and its value, if it spans several lines) otherwise.
    insert_index = next(
        (i for i in keys if lines[i].lstrip().split(":", 1)[0] > option), None
    )
    if insert_index is None:
        insert_index = 1 + max(
            i for i in range(keys[-1], options_end) if lines[i].strip()
        )
    else:
        # Keep any comments right above the next option attached to it.
        while lines[insert_index - 1].lstrip().startswith("#"):
            insert_index -= 1
    lines.insert(insert_index, f"{option_indent}{option}: true\n")

    try:
        replace_file_atomically(mkdocs_yml, "".join(lines))
        print(f"  Updated {mkdocs_yml}: added `{option}: true`")
    except OSError as exc:
        manual_step(f"Failed to update {mkdocs_yml}: {exc}. {manual_fix}")


_GRIFFE_FREQUENZ_CORE_REQUIREMENT = '"griffe-frequenz-core == 1.1.0",'
"""The ``dev-mkdocs`` requirement added by the migration."""

_GRIFFE_FREQUENZ_CORE_EXTENSION = "griffe_frequenz_core.deprecations"
"""The mkdocstrings extension enabled by the migration."""

# The icon is `material/grave-stone`, from the set shipped by mkdocs-material.
# It is kept in its own constant because the data URI is far too long for one
# source line.
_DEPRECATED_ADMONITION_ICON = (
    "url('data:image/svg+xml;charset=utf-8,"
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    '<path d="M10 2h4c3.31 0 5 2.69 5 6v10.66C16.88 17.63 15.07 17 12 17s-4.88'
    ".63-7 1.66V8c0-3.31 1.69-6 5-6M8 8v1.5h8V8zm1 4v1.5h6V12zM3 22v-.69"
    "c2.66-1.69 10.23-5.47 18-.06V22z\"/></svg>')"
)

# Braces are doubled because this is an f-string; the rendered CSS has single
# braces, and must match the template byte for byte.
_DEPRECATED_ADMONITION_CSS = f"""
/* A "Deprecated" admonition, styled like a warning but with its own icon. */
:root {{
  --md-admonition-icon--deprecated: {_DEPRECATED_ADMONITION_ICON};
}}

.md-typeset .admonition.deprecated,
.md-typeset details.deprecated {{
  border-color: #cc9900;
}}

.md-typeset .deprecated > .admonition-title,
.md-typeset .deprecated > summary {{
  background-color: #cc99001a;
}}

.md-typeset .deprecated > .admonition-title::before,
.md-typeset .deprecated > summary::before {{
  background-color: #cc9900;
  -webkit-mask-image: var(--md-admonition-icon--deprecated);
  mask-image: var(--md-admonition-icon--deprecated);
}}
"""

_ADMONITION_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<kind>[A-Za-z][A-Za-z0-9_ ]*):(?P<title>.*?)\s*$"
)
"""A Google-style docstring section header, as griffe parses admonitions."""

_DEPRECATED_ADMONITION_RE = re.compile(r"^(?P<indent>[ \t]*)Deprecated:[ \t]*$")
"""A `Deprecated:` admonition header, written the way it should be."""

_DEPRECATION_MENTION_RE = re.compile(
    r"\bdeprecat(?:e|ed|es|ing|ion|ions)\b", re.IGNORECASE
)
"""A mention of a deprecation in prose.

Only whole words count, so identifiers that merely contain the word, such as
`DeprecationWarning`, `deprecated_member` or `ignoring_deprecations`, don't.
Docstrings that explain how deprecations are handled are full of them.
"""

_DEPRECATION_HELPERS = frozenset({"deprecated_member", "DeprecatedMember"})
"""Helpers that deprecate a symbol the `deprecated` decorator cannot reach.

`frequenz.core.enum.deprecated_member` and `DeprecatedMember` mark an enum
member. The griffe extension only writes a complete notice for the member when
both `new_name` and `since` are passed, otherwise the member's docstring needs
a hand-written one. Such a call is worth reporting even though it says nothing
in prose.
"""

_DEPRECATIONS_GUIDE_URL = (
    "https://github.com/frequenz-floss/docs/blob/v0.x.x/python/deprecations.md"
)
"""The guide on how deprecations are marked and documented at Frequenz."""

_DEPRECATIONS_AGENT_PROMPT = f"""\
Fix the deprecations that the frequenz-repo-config migration listed,
following {_DEPRECATIONS_GUIDE_URL}.
Use the git history and tags to find the version each symbol was deprecated
in. If no release has the deprecation yet, ask me which version comes next.
`mkdocs build --strict` lists every symbol still missing a notice. Skip
listed docstrings that don't describe a deprecation. Ask me when a
replacement or a version isn't clear, and before changing runtime warnings
or signatures. Finish when `mkdocs build --strict` and `nox` pass."""
"""A prompt for an AI agent to do the deprecation steps the migration reports.

Most of them need the version a symbol was deprecated in and its replacement.
The script can't find those, but an agent following the deprecations guide can,
from the project's history or by asking.
"""

_SKIPPED_DIRS = frozenset({"__pycache__", "build", "dist", "node_modules", "site"})
"""Directory names never searched for Python sources."""

_TEST_FILE_RE = re.compile(r"^(conftest|test_.+|.+_test)\.py$")
"""A file holding tests rather than documented code."""

_THIS_SCRIPT = Path(__file__).resolve() if "__file__" in globals() else None
"""This script, when it was run from a file rather than piped into `python3`.

A checked out copy of this script is itself full of the word "deprecated", so
it is skipped entirely.
"""

_MAX_MENTIONS_PER_FILE = 10
"""How many mentions of a deprecation are reported for a single file.

A module that implements deprecation support, rather than one that deprecates
something, says the word on nearly every line and would bury the rest of the
report under itself.
"""


@dataclass
class _DeprecationReport:
    """The deprecations a scan of the sources leaves for a human to deal with."""

    undocumented: list[str] = field(default_factory=list)
    """Symbols a `deprecated` decorator marks without a `Deprecated:` notice."""

    ambiguous: list[str] = field(default_factory=list)
    """Admonitions that are not a plain `Warning: Deprecated`."""

    unrendered: list[str] = field(default_factory=list)
    """Symbols a helper deprecates without a notice the extension can write."""

    unmarked: list[str] = field(default_factory=list)
    """Docstrings talking about a deprecation that nothing marks as one."""


@dataclass(frozen=True, kw_only=True)
class _Docstring:
    """A docstring found in a source, and how its symbol is marked."""

    start: int
    """The line the docstring starts at."""

    end: int
    """The line the docstring ends at."""

    name: str
    """The qualified name of the symbol it documents."""

    decorated: bool = False
    """Whether that symbol carries a `deprecated` decorator."""

    helper_line: int | None = None
    """Where a helper from `_DEPRECATION_HELPERS` deprecates that symbol.

    Only set when the call doesn't pass both `new_name` and `since`, so the
    griffe extension can't write a complete notice for it.
    """


def migrate_griffe_frequenz_core_dependency() -> None:
    """Add ``griffe-frequenz-core`` to the ``dev-mkdocs`` dependencies.

    Its griffe extension documents deprecations in the rendered documentation,
    so it is only needed to build the docs.

    It replaces ``griffe-warnings-deprecated``, which a few projects adopted by
    hand before this release, so that requirement is replaced in place, or
    removed when the new one is already there. The step is skipped when only
    the new requirement is there.
    """
    pyproject = Path("pyproject.toml")
    manual_hint = (
        f"Please add `{_GRIFFE_FREQUENZ_CORE_REQUIREMENT}` to the `dev-mkdocs` "
        "optional dependencies, and remove `griffe-warnings-deprecated` if "
        "present, manually."
    )
    if not pyproject.exists():
        manual_step(f"{pyproject} was not found. {manual_hint}")
        return

    try:
        content = pyproject.read_text(encoding="utf-8")
    except OSError as exc:
        manual_step(f"Failed to read {pyproject}: {exc}. {manual_hint}")
        return

    has_new = "griffe-frequenz-core" in content
    old_requirement = re.search(
        r'(?m)^(?P<indent>[ \t]*)"griffe-warnings-deprecated\b[^"\n]*",?[^\n]*\n',
        content,
    )

    if old_requirement is not None:
        if has_new:
            new_content = (
                content[: old_requirement.start()] + content[old_requirement.end() :]
            )
            message = "removed griffe-warnings-deprecated"
        else:
            new_content = (
                content[: old_requirement.start()]
                + f"{old_requirement['indent']}{_GRIFFE_FREQUENZ_CORE_REQUIREMENT}\n"
                + content[old_requirement.end() :]
            )
            message = "replaced griffe-warnings-deprecated with griffe-frequenz-core"
    elif "griffe-warnings-deprecated" in content:
        manual_step(
            f"`griffe-warnings-deprecated` was found in {pyproject}, but not as "
            f"a dependency on its own line. {manual_hint}"
        )
        return
    elif has_new:
        print(f"  Skipped {pyproject}: griffe-frequenz-core already present")
        return
    else:
        section = re.search(r"(?ms)^dev-mkdocs\s*=\s*\[\n(?P<entries>.*?)^\]", content)
        if section is None:
            manual_step(
                f"No `dev-mkdocs` dependency group found in {pyproject}. Please "
                f"add `{_GRIFFE_FREQUENZ_CORE_REQUIREMENT}` to the group that "
                "installs the documentation tooling manually."
            )
            return

        entries = section["entries"].splitlines(keepends=True)
        indent = next(
            (
                entry[: len(entry) - len(entry.lstrip())]
                for entry in entries
                if entry.lstrip().startswith('"')
            ),
            "  ",
        )
        # The generated list is sorted by raw string, so `Markdown` sorts before
        # `black`; inserting with the same comparison keeps migrated projects
        # identical to freshly generated ones.
        position = next(
            (
                index
                for index, entry in enumerate(entries)
                if entry.lstrip().startswith('"')
                and entry.strip() > _GRIFFE_FREQUENZ_CORE_REQUIREMENT
            ),
            len(entries),
        )
        entries.insert(position, f"{indent}{_GRIFFE_FREQUENZ_CORE_REQUIREMENT}\n")

        new_content = (
            content[: section.start("entries")]
            + "".join(entries)
            + content[section.end("entries") :]
        )
        message = "added griffe-frequenz-core to dev-mkdocs"

    try:
        replace_file_atomically(pyproject, new_content)
        print(f"  Updated {pyproject}: {message}")
    except OSError as exc:
        manual_step(f"Failed to update {pyproject}: {exc}. {manual_hint}")


_GRIFFE_FREQUENZ_CORE_DEFAULTS = {"kind": "deprecated", "title": "Deprecated"}
"""The `griffe_warnings_deprecated` options the new extension has as defaults."""


def migrate_griffe_frequenz_core_extension() -> None:
    """Enable the griffe-frequenz-core extension in ``mkdocs.yml``.

    The extension replaces `griffe_warnings_deprecated`, and both enabled make
    a strict build fail, so an existing `griffe_warnings_deprecated` entry is
    replaced in place. Its `kind: deprecated` and `title: Deprecated` options
    are dropped, as they are the new extension's defaults, and any other
    option is kept. When the new extension is already enabled, the old entry
    is just removed.

    Otherwise the extension is added to the mkdocstrings handler's
    `extensions`, creating the option if needed. The step is skipped when
    the extension is already enabled, and a manual step is emitted when the
    mkdocstrings handler options cannot be found.
    """
    mkdocs = Path("mkdocs.yml")
    manual_hint = (
        "Please add the extension manually to the mkdocs.yml file under "
        "plugins.mkdocstrings.handlers.python.options.extensions, removing "
        "`griffe_warnings_deprecated` if present:\n"
        f"\t- {_GRIFFE_FREQUENZ_CORE_EXTENSION}"
    )

    if not mkdocs.exists():
        manual_step(f"{mkdocs} was not found. {manual_hint}")
        return

    try:
        content = mkdocs.read_text(encoding="utf-8")
    except OSError as exc:
        manual_step(f"Failed to read {mkdocs}: {exc}. {manual_hint}")
        return

    lines = content.splitlines(keepends=True)
    has_new = any(
        re.match(
            rf"^\s*-\s+{re.escape(_GRIFFE_FREQUENZ_CORE_EXTENSION)}\s*:?\s*$", line
        )
        for line in lines
    )
    old_index = next(
        (
            index
            for index, line in enumerate(lines)
            if re.match(r"^\s*-\s+griffe_warnings_deprecated\b", line)
        ),
        None,
    )

    if old_index is not None:
        replaced = _replace_griffe_warnings_deprecated(
            mkdocs, lines, old_index, has_new=has_new, manual_hint=manual_hint
        )
        if replaced is None:
            return
        lines, message = replaced
    elif "griffe_warnings_deprecated" in content:
        manual_step(
            f"`griffe_warnings_deprecated` was found in {mkdocs}, but not as an "
            f"entry of its own in a block list. {manual_hint}"
        )
        return
    elif has_new or _GRIFFE_FREQUENZ_CORE_EXTENSION in content:
        print(f"  Skipped {mkdocs}: the extension is already enabled")
        return
    else:
        if not _add_griffe_frequenz_core_extension(mkdocs, lines, manual_hint):
            return
        message = "enabled the griffe-frequenz-core extension"

    try:
        replace_file_atomically(mkdocs, "".join(lines))
        print(f"  Updated {mkdocs}: {message}")
    except OSError as exc:
        manual_step(f"Failed to update {mkdocs}: {exc}. {manual_hint}")


def _replace_griffe_warnings_deprecated(
    mkdocs: Path,
    lines: list[str],
    old_index: int,
    *,
    has_new: bool,
    manual_hint: str,
) -> tuple[list[str], str] | None:
    """Replace the `griffe_warnings_deprecated` entry of a list of extensions.

    Args:
        mkdocs: The path of the file, only used in messages.
        lines: The lines of the file.
        old_index: The index of the line with the old entry.
        has_new: Whether the new extension is already enabled, in which case
            the old entry is only removed.
        manual_hint: What to do when the entry can't be replaced.

    Returns:
        The new lines and a description of the change, or `None` when the
        entry was left alone and a manual step emitted.
    """
    entry = re.match(
        r"^(?P<prefix>\s*-\s+)griffe_warnings_deprecated\s*:?\s*(?P<rest>.*?)\s*$",
        lines[old_index],
    )
    if entry is None or (entry["rest"] and not entry["rest"].startswith("#")):
        manual_step(
            f"The `griffe_warnings_deprecated` entry in {mkdocs} has its options "
            f"written inline, so it was left alone. {manual_hint}"
        )
        return None

    # The entry's options are the lines indented deeper than its dash. Blank
    # lines only belong to it when more options follow.
    dash_indent = len(lines[old_index]) - len(lines[old_index].lstrip())
    end = old_index + 1
    for index in range(old_index + 1, len(lines)):
        line = lines[index]
        if not line.strip():
            continue
        if len(line) - len(line.lstrip()) <= dash_indent:
            break
        end = index + 1
    options = lines[old_index + 1 : end]

    kept = [
        option
        for option in options
        if not _is_default_griffe_frequenz_core_option(option)
    ]
    kept_options = [option for option in kept if option.strip()]

    if has_new:
        if kept_options:
            manual_step(
                f"`griffe_warnings_deprecated` was removed from {mkdocs}, as "
                f"`{_GRIFFE_FREQUENZ_CORE_EXTENSION}` was already enabled. "
                "Please move these options to it, if still needed:\n"
                + "\n".join(f"      {option.strip()}" for option in kept_options)
            )
        return lines[:old_index] + lines[end:], "removed griffe_warnings_deprecated"

    if kept_options:
        new_entry = [f"{entry['prefix']}{_GRIFFE_FREQUENZ_CORE_EXTENSION}:\n", *kept]
        if any(re.match(r"^\s*kind\s*:", option) for option in kept_options):
            manual_step(
                f"The `{_GRIFFE_FREQUENZ_CORE_EXTENSION}` extension in {mkdocs} "
                "keeps a custom `kind`. Hand-written `Deprecated:` notices are "
                "only recognized with the default kind. The extension's "
                "documentation explains how to write notices for yours: "
                "https://github.com/frequenz-floss/griffe-frequenz-core#hand-written-admonitions"
            )
    else:
        new_entry = [f"{entry['prefix']}{_GRIFFE_FREQUENZ_CORE_EXTENSION}\n"]

    return (
        lines[:old_index] + new_entry + lines[end:],
        "replaced griffe_warnings_deprecated with griffe-frequenz-core",
    )


def _is_default_griffe_frequenz_core_option(line: str) -> bool:
    """Tell whether an option line sets one of the new extension's defaults.

    Args:
        line: The option line.

    Returns:
        Whether the line can be dropped.
    """
    option = re.match(
        r"""^\s*(?P<key>\w+)\s*:\s*(?P<quote>["']?)(?P<value>[^"'#]*?)(?P=quote)\s*(#.*)?$""",
        line,
    )
    return (
        option is not None
        and _GRIFFE_FREQUENZ_CORE_DEFAULTS.get(option["key"]) == option["value"]
    )


def _add_griffe_frequenz_core_extension(
    mkdocs: Path, lines: list[str], manual_hint: str
) -> bool:
    """Add the new extension to the mkdocstrings handler options.

    Args:
        mkdocs: The path of the file, only used in messages.
        lines: The lines of the file, updated in place.
        manual_hint: What to do when the options can't be found.

    Returns:
        Whether the extension was added.
    """
    options_index = None
    in_mkdocstrings = False
    for index, line in enumerate(lines):
        if re.match(r"^\s*-\s+mkdocstrings:\s*$", line):
            in_mkdocstrings = True
        elif in_mkdocstrings and re.match(r"^\s*options:\s*$", line):
            options_index = index
            break

    if options_index is None:
        manual_step(
            f"No mkdocstrings handler `options:` found in {mkdocs}. {manual_hint}"
        )
        return False

    options_line = lines[options_index]
    indent = options_line[: len(options_line) - len(options_line.lstrip())]

    for index in range(options_index + 1, len(lines)):
        line = lines[index]
        if not line.strip():
            continue
        line_indent = len(line) - len(line.lstrip())
        if line_indent <= len(indent):
            break
        if line_indent == len(indent) + 2 and re.match(r"^\s*extensions\s*:\s*$", line):
            following = next(
                (later for later in lines[index + 1 :] if later.strip()), ""
            )
            item_indent = following[: len(following) - len(following.lstrip())]
            if not following.lstrip().startswith("-"):
                item_indent = f"{indent}  "
            lines.insert(
                index + 1, f"{item_indent}- {_GRIFFE_FREQUENZ_CORE_EXTENSION}\n"
            )
            return True
        if line_indent == len(indent) + 2 and re.match(r"^\s*extensions\s*:", line):
            manual_step(
                f"The mkdocstrings `extensions` option in {mkdocs} is written "
                f"inline, so it was left alone. {manual_hint}"
            )
            return False

    lines.insert(
        options_index + 1,
        f"{indent}  extensions:\n{indent}  - {_GRIFFE_FREQUENZ_CORE_EXTENSION}\n",
    )
    return True


def migrate_deprecated_admonition_css() -> None:
    """Style the `Deprecated:` admonition in ``docs/_css/mkdocstrings.css``.

    Both the extension and the hand-written admonitions render with
    `class="deprecated"`, so this single rule styles them identically: like a
    warning, but with a grave stone icon and its own colour.

    The step is skipped when the rule is already there, which is the case for
    projects that adopted the styling by hand before this release.
    """
    css = Path("docs/_css/mkdocstrings.css")
    manual_hint = (
        "Please add the `Deprecated` admonition style to your mkdocstrings CSS "
        f"manually:\n\n{_DEPRECATED_ADMONITION_CSS}\n"
    )

    if not css.exists():
        manual_step(f"{css} was not found. {manual_hint}")
        return

    try:
        content = css.read_text(encoding="utf-8")
    except OSError as exc:
        manual_step(f"Failed to read {css}: {exc}. {manual_hint}")
        return

    if "--md-admonition-icon--deprecated" in content:
        print(f"  Skipped {css}: the `Deprecated` admonition is already styled")
        return

    if content and not content.endswith("\n"):
        content += "\n"

    try:
        replace_file_atomically(css, content + _DEPRECATED_ADMONITION_CSS)
        print(f"  Updated {css}: added the `Deprecated` admonition style")
    except OSError as exc:
        manual_step(f"Failed to update {css}: {exc}. {manual_hint}")


def migrate_deprecation_admonitions() -> None:
    """Convert hand-written deprecation admonitions, and report the rest.

    Deprecations are now surfaced as a `Deprecated:` admonition, never as
    `Warning: Deprecated`, because a title replaces the word "Deprecated" in
    the rendered output.  A plain `Warning: Deprecated` maps to `Deprecated:`
    without touching the body, so it is converted automatically.

    Any other variant, such as `Note: Deprecated` or a custom title, is
    reported instead, since only a human can tell what was meant.

    The griffe extension needs a hand-written notice for a symbol carrying a
    `typing_extensions.deprecated` decorator, as the decorator only has the
    runtime warning, and for an enum member whose helper call doesn't pass both
    `new_name` and `since`. Without one, `mkdocs build --strict` fails, so
    those symbols are reported too.

    Whatever is left is found by searching the docstrings for the word
    "deprecated" itself, since most projects announce their deprecations as
    plain prose that no parser can recognize.
    """
    converted_total = 0
    report = _DeprecationReport()

    for path in _iter_python_files(Path(".")):
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            manual_step(
                f"Failed to read {path}: {exc}. Please replace its "
                "`Warning: Deprecated` admonitions with `Deprecated:` manually."
            )
            continue

        try:
            tree = ast.parse(content)
        except (SyntaxError, ValueError) as exc:
            # A file that never says the word has nothing to convert anyway,
            # and cookiecutter templates that only look like Python are
            # common enough to be worth not complaining about.
            if _DEPRECATION_MENTION_RE.search(content):
                manual_step(
                    f"Failed to parse {path}: {exc}. Please replace its "
                    "`Warning: Deprecated` admonitions with `Deprecated:` "
                    "manually."
                )
            continue

        new_content, converted = _convert_deprecation_admonitions(
            path, content, tree, report
        )
        if new_content is None:
            continue

        try:
            replace_file_atomically(path, new_content)
        except OSError as exc:
            manual_step(
                f"Failed to update {path}: {exc}. Please replace its "
                "`Warning: Deprecated` admonitions with `Deprecated:` manually."
            )
            continue

        converted_total += converted
        print(f"  Updated {path}: converted {converted} deprecation admonition(s)")

    if converted_total == 0:
        print("  No `Warning: Deprecated` admonitions found to convert")

    if report.undocumented:
        manual_step(
            "These symbols carry a `deprecated` decorator, but their docstring "
            "has no `Deprecated:` admonition. The decorator message is the "
            "runtime warning, so `mkdocs build --strict` fails until the "
            "docstring has a notice. Please add one to each of these "
            "docstrings:\n" + _indented_list(report.undocumented)
        )

    if report.ambiguous:
        manual_step(
            "These deprecation admonitions are not a plain "
            "`Warning: Deprecated`, so they were left alone. Please rewrite "
            "them as `Deprecated:` with no title, moving any extra wording "
            "into the body:\n" + _indented_list(report.ambiguous)
        )

    if report.unrendered:
        manual_step(
            "These symbols are deprecated by a helper, such as "
            "`deprecated_member()`, called without both `new_name` and "
            "`since`, and their docstring has no `Deprecated:` admonition. "
            "The griffe extension can't build a complete notice for them, so "
            "`mkdocs build --strict` fails. Please pass both arguments when "
            "the member has a replacement, or add a notice to each of these "
            "docstrings:\n" + _indented_list(report.unrendered)
        )

    if report.unmarked:
        manual_step(
            "These docstrings talk about a deprecation without carrying a "
            "`Deprecated:` admonition, so nothing marks it as one on the "
            "rendered page. The docstrings are searched for the word itself, "
            "case-insensitively, so expect false positives; please check each "
            "one and document the real deprecations:\n"
            + _indented_list(report.unmarked)
        )

    if report.undocumented or report.ambiguous or report.unrendered or report.unmarked:
        manual_step(
            "The deprecations guide explains how each of the deprecations "
            "listed above should be marked and documented:\n"
            f"      {_DEPRECATIONS_GUIDE_URL}\n"
            "      To have an AI agent do these steps, give it this prompt, "
            "followed by the steps listed above:\n"
            + "\n".join(
                f"          {line}" for line in _DEPRECATIONS_AGENT_PROMPT.splitlines()
            )
        )


def _indented_list(locations: list[str]) -> str:
    """Indent the locations of a report so they read as a list.

    Args:
        locations: The locations to format.

    Returns:
        The locations, one per line, indented under the message.
    """
    return "\n".join(f"      {location}" for location in locations)


def _iter_python_files(root: Path) -> Iterator[Path]:
    """Yield the Python sources under ``root``, skipping build and tool output.

    Args:
        root: The directory to walk.

    Yields:
        Each Python source file found, in a stable order.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not name.startswith(".")
            and name not in _SKIPPED_DIRS
            and not name.endswith(".egg-info")
        )
        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue
            path = Path(dirpath, filename)
            if _THIS_SCRIPT is not None and path.resolve() == _THIS_SCRIPT:
                continue
            yield path


def _convert_deprecation_admonitions(  # pylint: disable=too-many-locals
    path: Path,
    content: str,
    tree: ast.Module,
    report: _DeprecationReport,
) -> tuple[str | None, int]:
    """Rewrite the `Warning: Deprecated` admonitions in one Python source.

    Args:
        path: The path of the source, only used to build report locations.
        content: The source as read from disk.
        tree: The parsed source.
        report: Collects everything found that a human has to deal with.

    Returns:
        The new source and the number of admonitions converted, or `None` and
        zero when nothing was converted.
    """
    lines = content.splitlines(keepends=True)
    converted = 0
    reported: set[int] = set()
    docstrings = _collect_docstrings(tree)

    for docstring in docstrings:
        # The summary is always the first line, so sections start on the next
        # one, and only the ones at the docstring's own indentation are
        # sections: anything deeper belongs to an `Args:` entry or similar.
        start = docstring.start
        last = min(docstring.end, len(lines))
        indents = [
            len(line) - len(line.lstrip()) for line in lines[start:last] if line.strip()
        ]
        if not indents:
            continue
        base_indent = min(indents)

        for index in range(start, last):
            match = _ADMONITION_RE.match(lines[index])
            if match is None:
                continue

            kind = match["kind"]
            title = match["title"].strip()
            indent = match["indent"]
            if len(indent) != base_indent:
                continue
            if kind != "Deprecated" and not _is_deprecation_title(title):
                continue
            if not _has_indented_body(lines, index, indent, docstring.end):
                continue

            location = f"{path}:{index + 1} ({docstring.name})"
            if kind == "Deprecated":
                if title:
                    report.ambiguous.append(
                        f"{location}: custom title `{kind}: {title}`"
                    )
                    reported.add(index)
            elif kind == "Warning" and title == "Deprecated":
                newline = lines[index][len(lines[index].rstrip("\r\n")) :]
                lines[index] = f"{indent}Deprecated:{newline}"
                converted += 1
            else:
                report.ambiguous.append(f"{location}: `{kind}: {title}`")
                reported.add(index)

    if not _is_test_code(path):
        headers, admonitions = _find_deprecated_admonitions(lines)
        report.undocumented.extend(
            _find_undocumented_deprecations(path, lines, docstrings, headers)
        )
        report.unrendered.extend(
            _find_unrendered_deprecations(path, lines, docstrings, headers)
        )
        report.unmarked.extend(
            _find_unmarked_deprecations(
                path, lines, docstrings, headers, reported | admonitions
            )
        )

    if converted == 0:
        return None, 0
    return "".join(lines), converted


def _is_test_code(path: Path) -> bool:
    """Tell whether a source holds tests rather than documented code.

    Every deprecation is supposed to be covered by a test asserting that it
    warns, so tests are where the word appears most and where it never means
    anything is missing.

    Args:
        path: The path of the source.

    Returns:
        Whether the source is a test.
    """
    return "tests" in path.parts or _TEST_FILE_RE.match(path.name) is not None


def _find_deprecated_admonitions(lines: list[str]) -> tuple[set[int], set[int]]:
    """Locate the `Deprecated:` admonitions already written in a source.

    Args:
        lines: The source lines.

    Returns:
        The indexes of the header lines, and the indexes of every line the
        admonitions occupy, header and body alike.
    """
    headers: set[int] = set()
    occupied: set[int] = set()

    # An admonition body is indented deeper than its header, so the block ends
    # at the first line that is not, which is also where the docstring ends.
    body_indent: int | None = None
    for index, line in enumerate(lines):
        if body_indent is not None:
            if not line.strip() or len(line) - len(line.lstrip()) > body_indent:
                occupied.add(index)
                continue
            body_indent = None
        header = _DEPRECATED_ADMONITION_RE.match(line)
        if header is not None:
            body_indent = len(header["indent"])
            headers.add(index)
            occupied.add(index)

    return headers, occupied


def _find_undocumented_deprecations(
    path: Path, lines: list[str], docstrings: list[_Docstring], headers: set[int]
) -> list[str]:
    """Find the symbols a decorator deprecates without a `Deprecated:` notice.

    The decorator only carries the runtime warning, so the griffe extension
    needs a hand-written notice in the docstring. Without one, it shows the
    warning instead and logs a warning, which fails a strict build.

    Symbols without a docstring are not reported: they are usually overloads,
    setters or deleters, whose notice goes in the docstring of the function or
    property, and a missing docstring is reported by the linters anyway.

    Args:
        path: The path of the source, only used to build report locations.
        lines: The source lines, after the admonitions were converted.
        docstrings: The docstrings found in the source.
        headers: The indexes of the `Deprecated:` admonition headers.

    Returns:
        One `path:line (name)` location per symbol, in source order, cut short
        after `_MAX_MENTIONS_PER_FILE` of them.
    """
    found = sorted(
        (docstring.start, f"{path}:{docstring.start} ({docstring.name})")
        for docstring in docstrings
        if docstring.decorated
        and headers.isdisjoint(
            range(docstring.start - 1, min(docstring.end, len(lines)))
        )
    )
    return _cut_short(path, [location for _, location in found])


def _find_unrendered_deprecations(
    path: Path, lines: list[str], docstrings: list[_Docstring], headers: set[int]
) -> list[str]:
    """Find the symbols a helper deprecates without a complete notice.

    The griffe extension writes the notice of an enum member deprecated with a
    helper such as `deprecated_member()` from its `new_name` and `since`
    arguments. When either is missing, or not a literal string, the member's
    own docstring has to carry the admonition, or the extension logs a warning
    and a strict build fails. A symbol whose docstring already has one is
    therefore not reported.

    Args:
        path: The path of the source, only used to build report locations.
        lines: The source lines, after the admonitions were converted.
        docstrings: The docstrings found in the source.
        headers: The indexes of the `Deprecated:` admonition headers.

    Returns:
        One `path:line (name)` location per symbol, in source order, cut short
        after `_MAX_MENTIONS_PER_FILE` of them.
    """
    found = sorted(
        (docstring.helper_line, f"{path}:{docstring.helper_line} ({docstring.name})")
        for docstring in docstrings
        if docstring.helper_line is not None
        and headers.isdisjoint(
            range(docstring.start - 1, min(docstring.end, len(lines)))
        )
    )
    return _cut_short(path, [location for _, location in found])


def _find_unmarked_deprecations(
    path: Path,
    lines: list[str],
    docstrings: list[_Docstring],
    headers: set[int],
    excluded: set[int],
) -> list[str]:
    """Find the docstrings that talk about a deprecation without marking it.

    Most deprecations are announced as prose, in an `Args:` entry, an
    attribute docstring or a module summary, so the only way to find them all
    is to search for the word itself and let a human sort out the false
    positives.

    Only docstrings are searched. A deprecation has to be said in the
    documentation to reach the reader, and the word appears all over the code
    around one, in the `warnings.warn()` call that announces it at runtime and
    in every filter that silences it again, none of which is anything to fix.
    A `deprecated` decorator needs no exclusion either, since its message is
    not a docstring.

    Docstrings that already have a `Deprecated:` admonition are skipped
    entirely, since the symbol is already marked, and their summaries often
    say so too, as in "The old thing (deprecated)."

    Args:
        path: The path of the source, only used to build report locations.
        lines: The source lines, after the admonitions were converted.
        docstrings: The docstrings found in the source.
        headers: The indexes of the `Deprecated:` admonition headers.
        excluded: The indexes of the lines already reported on their own, and
            of the admonitions that already render as written.

    Returns:
        One `path:line: text` location per mention left, in source order, cut
        short after `_MAX_MENTIONS_PER_FILE` of them.
    """
    candidates: set[int] = set()
    for docstring in docstrings:
        docstring_lines = range(docstring.start - 1, min(docstring.end, len(lines)))
        if headers.isdisjoint(docstring_lines):
            candidates.update(docstring_lines)
    candidates -= excluded

    return _cut_short(
        path,
        [
            f"{path}:{index + 1}: {lines[index].strip()}"
            for index in sorted(candidates)
            if _DEPRECATION_MENTION_RE.search(lines[index])
        ],
    )


def _cut_short(path: Path, found: list[str]) -> list[str]:
    """Keep a file's findings from burying the rest of the report.

    Args:
        path: The path the findings are in.
        found: The locations found in it.

    Returns:
        The locations, cut short after `_MAX_MENTIONS_PER_FILE` of them.
    """
    if len(found) <= _MAX_MENTIONS_PER_FILE:
        return found

    rest = len(found) - _MAX_MENTIONS_PER_FILE
    return found[:_MAX_MENTIONS_PER_FILE] + [f"{path}: ... and {rest} more"]


def _collect_docstrings(tree: ast.Module) -> list[_Docstring]:
    """Locate every docstring in a module, with the symbol that owns it.

    Attributes count too, through the string literal that follows their
    assignment: a module-level alias or an enum member is exactly the kind of
    symbol the decorator cannot reach, so the admonition is all it has.

    Args:
        tree: The parsed module.

    Returns:
        One `_Docstring` per docstring found, in no particular order.
    """
    found: list[_Docstring] = []

    def record(
        docstring: ast.Constant,
        name: str,
        *,
        decorated: bool = False,
        helper_line: int | None = None,
    ) -> None:
        found.append(
            _Docstring(
                start=docstring.lineno,
                end=docstring.end_lineno or docstring.lineno,
                name=name,
                decorated=decorated,
                helper_line=helper_line,
            )
        )

    module_docstring = _docstring_node(tree)
    if module_docstring is not None:
        record(module_docstring, "<module>")

    def walk(node: ast.AST, prefix: str) -> None:
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for previous, statement in zip(body, body[1:]):
                target = _assignment_target(previous)
                attribute_docstring = _string_expression(statement)
                if target is not None and attribute_docstring is not None:
                    record(
                        attribute_docstring,
                        f"{prefix}.{target}" if prefix else target,
                        helper_line=_deprecation_helper_line(previous),
                    )

        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified_name = f"{prefix}.{child.name}" if prefix else child.name
                docstring = _docstring_node(child)
                if docstring is not None:
                    record(
                        docstring,
                        qualified_name,
                        decorated=_has_deprecated_decorator(child),
                    )
                walk(child, qualified_name)
            elif hasattr(child, "body"):
                walk(child, prefix)

    walk(tree, "")
    return found


def _deprecation_helper_line(statement: ast.stmt) -> int | None:
    """Return the line where a helper deprecates the symbol a statement assigns.

    Only calls the griffe extension can't write a complete notice for count,
    meaning the ones not passing both `new_name` and `since` as literal
    strings.

    Args:
        statement: The assignment to inspect.

    Returns:
        The line of the call, or `None` when the statement assigns something
        else, or the call passes both arguments.
    """
    if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
        return None

    call = statement.value
    if not isinstance(call, ast.Call):
        return None

    if isinstance(call.func, ast.Attribute):
        name = call.func.attr
    elif isinstance(call.func, ast.Name):
        name = call.func.id
    else:
        return None

    if name not in _DEPRECATION_HELPERS:
        return None

    literal_keywords = {
        keyword.arg
        for keyword in call.keywords
        if isinstance(keyword.value, ast.Constant)
        and isinstance(keyword.value.value, str)
    }
    if {"new_name", "since"} <= literal_keywords:
        return None
    return call.lineno


def _docstring_node(node: ast.AST) -> ast.Constant | None:
    """Return the docstring literal of a node, if it has one.

    Args:
        node: The module, class or function to inspect.

    Returns:
        The string constant holding the docstring, or `None`.
    """
    body = getattr(node, "body", None)
    if not isinstance(body, list) or not body:
        return None
    return _string_expression(body[0])


def _string_expression(statement: ast.stmt) -> ast.Constant | None:
    """Return the string literal a statement consists of, if that is all it is.

    Args:
        statement: The statement to inspect.

    Returns:
        The string constant, or `None` when the statement is something else.
    """
    if (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    ):
        return statement.value
    return None


def _assignment_target(statement: ast.stmt) -> str | None:
    """Return the name a statement assigns to, if it assigns to just one.

    Args:
        statement: The statement to inspect.

    Returns:
        The name assigned to, or `None` when the statement is not a plain
        assignment to a single name.
    """
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, ast.AnnAssign):
        targets = [statement.target]
    else:
        return None

    if len(targets) != 1 or not isinstance(targets[0], ast.Name):
        return None
    return targets[0].id


def _has_deprecated_decorator(
    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    """Tell whether a symbol carries a `deprecated` decorator.

    Any spelling counts: `@deprecated`, `@typing_extensions.deprecated` and
    `@warnings.deprecated`, called or not.

    Args:
        node: The class or function to inspect.

    Returns:
        Whether one of its decorators is named `deprecated`.
    """
    for decorator in node.decorator_list:
        expression = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(expression, ast.Attribute) and expression.attr == "deprecated":
            return True
        if isinstance(expression, ast.Name) and expression.id == "deprecated":
            return True
    return False


def _is_deprecation_title(title: str) -> bool:
    """Tell whether an admonition title announces a deprecation.

    Only the first word counts, so `Deprecated since v1.2` matches but
    `Deprecation-aware mode`, a section that merely talks about deprecations,
    does not.

    Args:
        title: The text after the admonition kind.

    Returns:
        Whether the title starts with a word announcing a deprecation.
    """
    words = title.split(maxsplit=1)
    if not words:
        return False
    return words[0].strip(".,;:!").lower() in ("deprecate", "deprecated", "deprecation")


def _has_indented_body(lines: list[str], index: int, indent: str, end: int) -> bool:
    """Tell whether a docstring section header is followed by its body.

    A `Title:` line only becomes an admonition when an indented block follows
    it; otherwise it is ordinary prose and must be left alone.

    Args:
        lines: The source lines.
        index: The index of the header line.
        indent: The indentation of the header line.
        end: The line number where the docstring ends.

    Returns:
        Whether the next non-blank line is indented deeper than the header.
    """
    for line in lines[index + 1 : end]:
        if not line.strip():
            continue
        return len(line) - len(line.lstrip()) > len(indent)
    return False


def find_python_package(pyproject_content: str) -> str | None:
    """Find the Python package (import name) of the current project.

    The cookiecutter replay file is the authoritative source, as it is what
    generated the project in the first place.  Projects that lost it (or that
    were never generated from the template) fall back to the packages `mypy`
    is configured to check.

    Args:
        pyproject_content: The contents of the project's `pyproject.toml`.

    Returns:
        The Python package name, or `None` if it could not be determined.
    """
    package = read_cookiecutter_str_var("python_package")
    if package is not None:
        return package

    mypy_section_match = re.search(
        r"(?ms)^\[tool\.mypy\]\n.*?(?=^\[|\Z)", pyproject_content
    )
    if mypy_section_match is None:
        return None

    packages_match = re.search(
        r"""^packages\s*=\s*\[\s*["']([\w.]+)["']""",
        mypy_section_match.group(0),
        flags=re.MULTILINE,
    )
    if packages_match is None:
        return None

    return packages_match.group(1)


def migrate_own_deprecations_are_errors() -> None:
    """Make using the project's own deprecated symbols an error in pytest.

    Deprecations coming from dependencies stay mere warnings, as there is not
    always a fix available for them, but a symbol this project deprecated
    itself should never be used by the time it is released, so tests using one
    must fail.

    The filter is a heuristic: it matches deprecation messages mentioning the
    fully qualified name of the deprecated symbol, which is the message style
    prescribed by the [deprecations
    guide](https://github.com/frequenz-floss/docs/blob/v0.x.x/python/deprecations.md).

    It is inserted right after the `once::` entries, so any project-specific
    filter later in the list can still override it.
    """
    pyproject = Path("pyproject.toml")
    hint = (
        "Please add an `error:` filter for the project's own deprecation "
        "warnings to `filterwarnings` in `[tool.pytest.ini_options]` manually "
        "(see the release notes for an example)."
    )

    if not pyproject.exists():
        manual_step(f"{pyproject} not found. {hint}")
        return

    try:
        content = pyproject.read_text(encoding="utf-8")
    except OSError as exc:
        manual_step(f"Failed to read {pyproject}: {exc}. {hint}")
        return

    package = find_python_package(content)
    if package is None:
        manual_step(
            "Could not determine the Python package of this project (no "
            f"`.cookiecutter-replay.json` and no `packages` in `[tool.mypy]`). {hint}"
        )
        return

    pytest_section_match = re.search(
        r"(?ms)^\[tool\.pytest\.ini_options\]\n.*?(?=^\[|\Z)", content
    )
    if pytest_section_match is None:
        manual_step(f"{pyproject} has no `[tool.pytest.ini_options]` section. {hint}")
        return

    # Dots may or may not be escaped in a filter written by hand
    package_re = r"\\?\.".join(map(re.escape, package.split(".")))
    pytest_section = pytest_section_match.group(0)
    if re.search(
        rf"""^\s*["']error:.*{package_re}.*DeprecationWarning["'],?$""",
        pytest_section,
        flags=re.MULTILINE,
    ):
        print(f"  Skipped {pyproject}: deprecations of {package} are already errors")
        return

    # We insert after the last `once::` entry, as later filters take precedence
    anchor_matches = list(
        re.finditer(
            r"""^(\s*)["']once::(?:Pending)?DeprecationWarning["'],$""",
            pytest_section,
            flags=re.MULTILINE,
        )
    )
    if not anchor_matches:
        old_style = "-Wdefault::DeprecationWarning" in pytest_section
        manual_step(
            f"{pyproject} has no `once::DeprecationWarning` entry in "
            "`filterwarnings` under `[tool.pytest.ini_options]`"
            + (
                "; the project still configures warnings via `addopts`, so you "
                "should run the v0.14.0 migration script first. "
                if old_style
                else ". "
            )
            + hint
        )
        return

    new_filter = r"""
        # But using our own deprecated symbols is an error, so we don't release code
        # still using our own deprecated symbols, which will be noise for users.
        # This is only a heuristic: it catches deprecation messages mentioning the
        # fully qualified name of the deprecated symbol, as in "pkg.mod.OldThing is
        # deprecated since v1.2.0. Use [pkg.mod.NewThing][] instead.". This is the
        # recommended style in the deprecation guide:
        # https://github.com/frequenz-floss/docs/blob/v0.x.x/python/deprecations.md
        'error:.*{package}\.[\w\.]+ (is|was) deprecated:DeprecationWarning',
    """
    anchor_match = anchor_matches[-1]
    indent = anchor_match.group(1)
    new_entry = "\n".join(
        f"{indent}{line.strip()}" for line in new_filter.strip().splitlines()
    ).replace("{package}", package.replace(".", r"\."))

    insert_at = anchor_match.end()
    new_pytest_section = (
        pytest_section[:insert_at] + "\n" + new_entry + pytest_section[insert_at:]
    )

    try:
        replace_file_contents_atomically(
            pyproject, pytest_section, new_pytest_section, 1, content=content
        )
        print(f"  Updated {pyproject}: deprecations of {package} are now errors")
    except OSError as exc:
        manual_step(f"Failed to update {pyproject}: {exc}. {hint}")


_REPO_CONFIG_MIGRATION_OLD_JOB_IF = """\
    if: |
      github.event_name == 'pull_request_target' &&
      contains(github.event.pull_request.title, 'the repo-config group')
"""
"""The job condition the repo-config migration workflow had before."""

_REPO_CONFIG_MIGRATION_NEW_JOB_IF = """\
    if: |
      github.event_name == 'pull_request_target' &&
      github.event.pull_request.user.login == 'dependabot[bot]' &&
      github.event.pull_request.head.repo.full_name == github.repository &&
      contains(github.event.pull_request.title, 'the repo-config group')
"""
"""The job condition that only lets Dependabot PRs from the repository in."""

_REPO_CONFIG_MIGRATION_NEW_JOB_IF_COMMENT = """\
    #
    # Only Dependabot PRs from this repository are handled.  The PR author is
    # checked instead of the actor, because humans trigger the workflow too,
    # when they change the intervention labels.
"""
"""The comment explaining the new job condition, added right before it."""

_REPO_CONFIG_MIGRATION_TOKEN_ID = "        id: create-app-token\n"
"""The line identifying the step that creates the app token."""

_REPO_CONFIG_MIGRATION_TOKEN_IF = """\
        if: |
          github.actor == 'dependabot[bot]' &&
          github.event.action != 'labeled' &&
          github.event.action != 'unlabeled'
"""
"""The condition that only creates the app token when the action uses it."""

_REPO_CONFIG_MIGRATION_TOKEN_IF_COMMENT = """\
        # The action only uses this token when Dependabot triggered the event
        # and it is not a label change, so don't create it otherwise.  Label
        # changes are handled with the GITHUB_TOKEN.
"""
"""The comment explaining the token condition, added right before it."""

_REPO_CONFIG_MIGRATION_OLD_HEADER = (
    "# pull_request trigger.  The action mitigates the risk by:\n"
)
"""The header comment line introducing the mitigations before."""

_REPO_CONFIG_MIGRATION_NEW_HEADER = """\
# pull_request trigger.  The risk is mitigated by:
#   - Only running the job for Dependabot PRs from this repository, and
#     only creating the app token for events triggered by Dependabot.
"""
"""The header comment lines introducing the mitigations now."""


def migrate_repo_config_migration_workflow() -> None:
    """Only create the repo-config migration app token for Dependabot.

    The workflow runs on `pull_request_target`, and its job condition only
    checked the PR title, so a PR from a fork with a matching title got a
    GitHub App token with write permissions.  The job condition now also
    requires the PR to be opened by Dependabot from a branch in the same
    repository, and the token is only created for the events where the
    action uses it.

    The job condition and the token step are updated independently, and
    whichever doesn't look like what the template generated is reported as a
    manual step.  The header comment is updated only if it is unchanged, as
    it doesn't affect how the workflow runs.
    """
    path = Path(".github/workflows/repo-config-migration.yaml")
    manual_hint = (
        "Please update it manually to match the template: add "
        "`github.event.pull_request.user.login == 'dependabot[bot]'` and "
        "`github.event.pull_request.head.repo.full_name == github.repository` "
        "to the job `if` condition, and only run the `create-app-token` step "
        "`if: github.actor == 'dependabot[bot]' && github.event.action != "
        "'labeled' && github.event.action != 'unlabeled'`."
    )

    if not path.exists():
        manual_step(
            f"{path} is missing. Generated projects are expected to have this "
            "workflow; please restore it from the template."
        )
        return

    try:
        content = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError as exc:
        manual_step(f"Failed to read {path}: {exc}. {manual_hint}")
        return

    original = content

    if _REPO_CONFIG_MIGRATION_NEW_JOB_IF in content:
        print(f"  Skipped {path}: the job condition is already up to date")
    elif _REPO_CONFIG_MIGRATION_OLD_JOB_IF in content:
        content = content.replace(
            _REPO_CONFIG_MIGRATION_OLD_JOB_IF,
            _REPO_CONFIG_MIGRATION_NEW_JOB_IF_COMMENT
            + _REPO_CONFIG_MIGRATION_NEW_JOB_IF,
            1,
        )
    else:
        manual_step(
            f"The job `if` condition in {path} doesn't match the template. "
            f"{manual_hint}"
        )

    token_step = content.find(_REPO_CONFIG_MIGRATION_TOKEN_ID)
    if token_step == -1:
        manual_step(
            f"Couldn't find the `create-app-token` step in {path}. {manual_hint}"
        )
    else:
        token_step_end = token_step + len(_REPO_CONFIG_MIGRATION_TOKEN_ID)
        if content.startswith(
            _REPO_CONFIG_MIGRATION_TOKEN_IF, token_step_end
        ) or content.startswith(
            _REPO_CONFIG_MIGRATION_TOKEN_IF_COMMENT + _REPO_CONFIG_MIGRATION_TOKEN_IF,
            token_step_end,
        ):
            print(f"  Skipped {path}: the token step condition is already up to date")
        elif content.startswith("        uses:", token_step_end):
            content = (
                content[:token_step_end]
                + _REPO_CONFIG_MIGRATION_TOKEN_IF_COMMENT
                + _REPO_CONFIG_MIGRATION_TOKEN_IF
                + content[token_step_end:]
            )
        else:
            manual_step(
                f"The `create-app-token` step in {path} doesn't match the "
                f"template. {manual_hint}"
            )

    content = content.replace(
        _REPO_CONFIG_MIGRATION_OLD_HEADER, _REPO_CONFIG_MIGRATION_NEW_HEADER, 1
    )

    if content == original:
        return

    try:
        replace_file_atomically(path, content)
        print(f"  Updated {path}: only create the app token for Dependabot PRs")
    except OSError as exc:
        manual_step(f"Failed to update {path}: {exc}. {manual_hint}")


def migrate_license_files() -> None:
    """Remove the `license-files` option when there is no `LICENSE` file.

    The template used to set `license-files = ["LICENSE"]` for every license,
    but only MIT projects get a `LICENSE` file.  setuptools warns when the
    pattern doesn't match any files, and it will fail the build after
    2027-02-18.

    Only the exact line the template generated is removed.  Any other
    `license-files` value was set by hand, so it is left alone.
    """
    pyproject = Path("pyproject.toml")
    if not pyproject.exists():
        print(f"  Skipped: {pyproject} not found")
        return
    if Path("LICENSE").exists():
        print("  Skipped: the project has a LICENSE file")
        return

    try:
        content = pyproject.read_text(encoding="utf-8")
    except OSError as exc:
        manual_step(
            f"Failed to read {pyproject}: {exc}. Please remove the "
            '`license-files = ["LICENSE"]` line manually, as there is no '
            "LICENSE file."
        )
        return

    new_content = re.sub(
        r'(?m)^license-files\s*=\s*\[\s*"LICENSE"\s*\][ \t]*\n', "", content
    )
    if new_content == content:
        print(f'  Skipped {pyproject}: no `license-files = ["LICENSE"]` found')
        return

    try:
        replace_file_atomically(pyproject, new_content)
    except OSError as exc:
        manual_step(
            f"Failed to update {pyproject}: {exc}. Please remove the "
            '`license-files = ["LICENSE"]` line manually, as there is no '
            "LICENSE file."
        )
        return
    print(f"  Updated {pyproject}: removed `license-files`, as there is no LICENSE")


_PULL_REQUEST_TARGET_WORKFLOWS = (
    "auto-dependabot.yaml",
    "black-migration.yaml",
    "grpc-migration.yaml",
    "isort-migration.yaml",
    "labeler.yml",
    "repo-config-migration.yaml",
)
"""The template workflows that run on `pull_request_target`."""

_PULL_REQUEST_TARGET_DOCS_URL = (
    "https://frequenz-floss.github.io/frequenz-repo-config-python/latest/"
    "user-guide/start-a-new-project/configure-github/"
    "#allow-pull_request_target-workflows"
)
"""The documentation explaining how to allow the `pull_request_target` event."""


def check_pull_request_target_policy() -> None:
    """Check that the `pull_request_target` workflows are not blocked.

    GitHub blocks the `pull_request_target` event in public repositories by
    default, unless an Actions policy allows it.  The policy can't be read
    without admin permissions, so this looks at the latest
    `pull_request_target` run of each template workflow the project has
    instead.  A run that ended with a startup failure is reported as a manual
    step, as it most likely means the event is blocked.

    The check is skipped when the repository can't be determined, and for
    workflows that never ran on `pull_request_target` or whose runs can't be
    fetched.  The workflows that couldn't be fetched are mentioned in the
    manual step, if there is one.
    """
    workflows = [
        name
        for name in _PULL_REQUEST_TARGET_WORKFLOWS
        if Path(".github/workflows", name).exists()
    ]
    if not workflows:
        print("  Skipped: no workflows running on `pull_request_target` found")
        return

    repo = _get_github_repository()
    if repo is None:
        print("  Skipped: couldn't determine the GitHub repository")
        return

    failed: list[str] = []
    unchecked: list[str] = []
    for name in workflows:
        try:
            result = _get_latest_pull_request_target_result(repo, name)
        except _GitHubApiError as exc:
            print(f"  Skipped {name}: couldn't get its runs: {exc}")
            unchecked.append(name)
            continue
        if result is None:
            print(f"  Skipped {name}: no `pull_request_target` runs found")
        elif result == "startup_failure":
            failed.append(name)
        else:
            print(f"  Checked {name}: the latest run is {result}")

    if failed:
        unchecked_note = (
            f" These workflows couldn't be checked: {', '.join(unchecked)}."
            if unchecked
            else ""
        )
        manual_step(
            "The latest `pull_request_target` run of these workflows ended with "
            f"a startup failure: {', '.join(failed)}. This most likely means "
            "GitHub's default Actions policy blocks the `pull_request_target` "
            "event in this repository. Please create an Actions policy that "
            "allows it for these workflows, as explained in "
            f"{_PULL_REQUEST_TARGET_DOCS_URL}. If a policy already allows the "
            "event, the failure might come from a run that happened before it "
            f"was created, and you can ignore this.{unchecked_note}"
        )


class _GitHubApiError(Exception):
    """An error getting data from the GitHub API."""


def _get_github_repository() -> str | None:
    """Get the `owner/name` of the GitHub repository of the project.

    Returns:
        The repository from the `GITHUB_REPOSITORY` environment variable, set
            in GitHub Actions, or from `gh repo view` otherwise, or `None` if
            neither works.
    """
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo:
        return repo
    try:
        return subprocess.check_output(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            text=True,
            stderr=subprocess.PIPE,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _get_latest_pull_request_target_result(repo: str, workflow: str) -> str | None:
    """Get the result of the latest `pull_request_target` run of a workflow.

    The public GitHub API is used directly, as `gh` might not be authenticated.
    A token in `GH_TOKEN` or `GITHUB_TOKEN` is used if there is one, but it is
    not needed for public repositories.

    Args:
        repo: The repository, as `owner/name`.
        workflow: The workflow file name.

    Returns:
        The conclusion of the latest run, or its status if it is not completed
            yet, or `None` if there are no runs, or the workflow or repository
            is not found (for example because the repository is private and
            there is no token).

    Raises:
        _GitHubApiError: If the API request fails for any other reason.
    """
    url = (
        f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs"
        "?event=pull_request_target&per_page=1"
    )
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json"}
    )
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise _GitHubApiError(f"HTTP {exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise _GitHubApiError(str(exc)) from exc

    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not runs:
        return None
    # A run that is not completed yet has no conclusion, only a status
    result = runs[0].get("conclusion") or runs[0].get("status")
    return result if isinstance(result, str) else None


def manual_step(message: str) -> None:
    """Print a manual step message in yellow."""
    _manual_steps.append(message)
    print(f"\033[0;33m>>> {message}\033[0m")


if __name__ == "__main__":
    main()
