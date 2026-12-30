"""What the plugin import route and its change card both check, in one place.

:func:`contained_source` is the folder rule: a plugin folder is imported only from
inside the asking chat's folder, so an agent cannot point a card at a package outside
it. A link is followed and judged by its real target, which must be inside the folder
too; a link swapped after the preview changes the digest the press compares.
:func:`stage` converts
the package into a fresh temporary folder (:func:`kiro_crew.apps.plugin_import.
convert_plugin_package`) and digests what it wrote, so a card's preview and the
route's install compare the same app (``expected_digest``).

Blocking: callers run these off the event loop.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.apps.plugin_import import (
    ImportReport,
    PluginImportError,
    convert_plugin_package,
)

#: The name of the converted app's folder inside a stage.
_STAGED_APP = "app"


def _below(path: str, root: str) -> str | None:
    """*path* relative to *root* when it is *root* or below it, else ``None``."""
    try:
        rel = os.path.relpath(path, root)
    except ValueError:  # another drive on Windows
        return None
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return None
    return rel


def contained_source(source_path: str, workspace: str) -> str:
    """The real path of *source_path*, a folder inside *workspace* as spelled and as resolved.

    A relative *source_path* is read from *workspace*, and either spelling of the
    workspace (as given, or its real path) is accepted. Raises ``PluginImportError``
    with ``no_chat_folder``, ``outside_chat_folder`` or ``not_a_folder``.
    """
    if not workspace or not os.path.isabs(workspace):
        raise PluginImportError("no_chat_folder", "this chat has no folder to import from")
    base = os.path.normpath(os.path.abspath(workspace))
    base_real = os.path.realpath(base)
    lexical = os.path.normpath(
        source_path if os.path.isabs(source_path) else os.path.join(base, source_path)
    )
    real = os.path.realpath(lexical)
    lexical_rel = _below(lexical, base)
    if lexical_rel is None:
        lexical_rel = _below(lexical, base_real)
    real_rel = _below(real, base_real)
    if lexical_rel is None or real_rel is None:
        raise PluginImportError(
            "outside_chat_folder", f"{source_path} is not inside this chat's folder"
        )
    if not os.path.isdir(real):
        raise PluginImportError("not_a_folder", f"{source_path} is not a folder")
    return real


def tree_digest(root: Path) -> str:
    """sha256 over every regular file below *root*: its relative path and contents.

    A link below *root* is skipped. Also the installed skill folder's fingerprint a
    ``skill.install`` card's Undo is guarded by (``skill_card_readers``).
    """
    rows: list[list[str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if path.is_symlink() or not path.is_file():
                continue
            rows.append(
                [path.relative_to(root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()]
            )
    return hashlib.sha256(json.dumps(rows).encode("ascii")).hexdigest()


@dataclass
class Stage:
    """A package converted into a temporary folder: remove it with :meth:`close`."""

    folder: Path
    app_dir: Path
    report: ImportReport
    digest: str
    manifest: dict[str, Any]

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def stage(source: str, name: str | None = None) -> Stage:
    """Convert the package at *source* into a new temporary folder. Raises ``PluginImportError``."""
    folder = Path(tempfile.mkdtemp(prefix="kirocrew-plugin-import-"))
    try:
        app_dir = folder / _STAGED_APP
        report = convert_plugin_package(Path(source), app_dir, name_override=name or None)
        manifest = json.loads((app_dir / "app.json").read_text(encoding="utf-8"))
        return Stage(folder, app_dir, report, tree_digest(app_dir), manifest)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


__all__ = ["Stage", "contained_source", "stage", "tree_digest"]
