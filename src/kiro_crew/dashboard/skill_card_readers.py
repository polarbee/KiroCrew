"""What a skill or plugin-import card reads before it is shown, before its press and Undo.

One :func:`snapshot` per kind of :mod:`kiro_crew.change_card_skill_kinds`, called by
``change_cards_readers.read_state``:

* ``skill.install`` fetches the bundle the Skills page's install fetches, from the same
  provider, and digests it the way that route does (``discover._bundle_sha256``), so
  the press installs exactly the files the card listed: the route refuses another
  bundle (``bundle_changed``). After the install it reads the installed folder's
  fingerprint, which the Undo's delete is guarded by.
* ``skill.remove`` reads whether the skill is there and is one a delete may remove.
* ``plugin.import`` converts the package into a temporary folder
  (:func:`kiro_crew.apps.plugin_import_checks.stage`) and lists what the app brings;
  the route installs only the app with the same digest.

:func:`undo_changed` is the compare-and-set an Undo runs on, :func:`after_shows` the
check that the read after an Apply shows the write.
"""

from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from typing import Any

from kiro_crew import change_card_skill_kinds as kinds

#: How long a preview waits for a registry's bundle, as the install route does.
_FETCH_TIMEOUT = 15.0
#: The install route's bundle limit.
_BUNDLE_MAX_BYTES = 5 * 1024 * 1024
#: The files a skill bundle may carry without running code.
_DOCUMENT_SUFFIXES = (".md", ".markdown", ".mdx", ".txt", ".rst")
#: The most of a skill's own description a card shows.
_DESCRIPTION_CHARS = 500


def _fail(code: str, message: str) -> Exception:
    from kiro_crew.change_card_catalog_kinds import CardCatalogError

    return CardCatalogError(code, message)


def is_code(path: str) -> bool:
    """Whether a bundle file is one an agent may run: a script, or anything not a document."""
    parts = PurePosixPath(path.replace("\\", "/").lower()).parts or ("",)
    return "scripts" in parts[:-1] or not parts[-1].endswith(_DOCUMENT_SUFFIXES)


def install_key(provider: Any, provider_name: str, p: dict[str, Any]) -> str:
    """The key the install route writes *p*'s skill under, or ``""`` when it would refuse."""
    from kiro_crew.dashboard.handlers import discover

    name = p.get("name") or ""
    slug = (
        discover._slugify(name)
        if name
        else discover._install_slug(provider, p["skill_id"], p["skill_id"])
    )
    if not slug or not discover._SAFE_SLUG_RE.fullmatch(slug):
        return ""
    return f"{provider_name}/{slug}"


def folder_fingerprint(key: str) -> str | None:
    """sha256 over the installed skill folder's files, or ``None`` when it is gone. Blocking."""
    from kiro_crew.apps.plugin_import_checks import tree_digest
    from kiro_crew.skills import skills_dir

    root = skills_dir() / key
    if not root.is_dir() or root.is_symlink():
        return None
    return tree_digest(root)


def _installed(state: Any, key: str) -> bool:
    """Whether the skills catalog or the skills folder has *key*. Blocking."""
    from kiro_crew.dashboard.handlers._shared import _get_skills
    from kiro_crew.skills import skills_dir

    return (skills_dir() / key).exists() or _get_skills(state).load_skill(key) is not None


async def _fetch_bundle(provider: Any, skill_id: str) -> list[tuple[str, str]]:
    """The files the install route would write for *skill_id*. Raises ``CardCatalogError``."""
    from kiro_crew.skill_providers.base import SkillProviderError

    try:
        bundle = None
        if hasattr(provider, "fetch_skill_bundle"):
            bundle = await asyncio.wait_for(
                provider.fetch_skill_bundle(skill_id), timeout=_FETCH_TIMEOUT
            )
        if bundle is None and not callable(getattr(provider, "is_install_of", None)):
            content = await asyncio.wait_for(
                provider.fetch_skill_content(skill_id), timeout=_FETCH_TIMEOUT
            )
            bundle = [("SKILL.md", content)] if content else None
    except asyncio.TimeoutError:
        raise _fail("fetch_timeout", "the skill registry did not answer in time") from None
    except SkillProviderError as exc:
        raise _fail(exc.code, "the skill registry could not send this skill") from None
    except Exception:  # noqa: BLE001 - provider code; the card refuses, the gateway stays up
        raise _fail("fetch_failed", "the skill could not be fetched from its registry") from None
    if not bundle:
        raise _fail("skill_not_found", f"no skill '{skill_id}' on this registry")
    if sum(len(text.encode("utf-8")) for _path, text in bundle) > _BUNDLE_MAX_BYTES:
        raise _fail("skill_too_large", "the skill is larger than 5 MiB")
    return list(bundle)


def _bundle_meta(bundle: list[tuple[str, str]]) -> tuple[str, str]:
    """The ``name`` and ``description`` the bundle's top ``SKILL.md`` gives (``""`` when none)."""
    from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter

    text = next((body for path, body in bundle if path == "SKILL.md"), "")
    meta = parse_frontmatter(text, SKILL_LOADER) if text else {}
    return str(meta.get("name") or "").strip(), str(meta.get("description") or "").strip()


async def _install_snapshot(
    p: dict[str, Any], evidence: list[dict[str, Any]], state: Any
) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers import discover
    from kiro_crew.external_text import redact_external_text
    from kiro_crew.skill_providers.base import provider_available

    made = (evidence[0] if evidence else {}).get("key")
    if isinstance(made, str) and made:
        fingerprint = await asyncio.to_thread(folder_fingerprint, made)
        return {"key": made, "installed": fingerprint is not None, "fingerprint": fingerprint}
    registry = await asyncio.to_thread(discover._get_registry)
    provider = registry.get(p["provider"])
    if provider is None or not await asyncio.to_thread(provider_available, provider):
        raise _fail("provider_unavailable", f"no skill registry '{p['provider']}' is available")
    key = install_key(provider, p["provider"], p)
    if not key:
        raise _fail("invalid_slug", "a skill folder name cannot be made from that id or name")
    if await asyncio.to_thread(_installed, state, key):
        return {"key": key, "installed": True}
    bundle = await _fetch_bundle(provider, p["skill_id"])
    files = [path for path, _text in bundle]
    skill_name, description = _bundle_meta(bundle)
    return {
        "key": key,
        "installed": False,
        "skill_name": redact_external_text(skill_name) or key.rsplit("/", 1)[-1],
        "description": redact_external_text(description[:_DESCRIPTION_CHARS]),
        "registry_name": str(getattr(provider, "display_name", "") or p["provider"]),
        "bundle_sha256": await asyncio.to_thread(discover._bundle_sha256, bundle),
        "files": [redact_external_text(path) for path in files],
        "code_files": [redact_external_text(path) for path in files if is_code(path)],
    }


def _keys_named(state: Any, name: str) -> list[str]:
    """The keys of the skills the Skills page lists as *name*. Blocking."""
    from kiro_crew.dashboard.handlers._shared import _get_skills

    rows = _get_skills(state).list_skills()
    return sorted(str(row["key"]) for row in rows if row.get("name") == name and row.get("key"))


def _remove_snapshot(p: dict[str, Any], state: Any) -> dict[str, Any]:
    """What a removal acts on: *name* as a skill's key, or else as the one skill's name."""
    from kiro_crew.dashboard.handlers.prompts_skill_edits import READONLY_SKILL_KEY_PREFIXES

    name = p["name"]
    key, matches = name, []
    if not _installed(state, name):
        matches = _keys_named(state, name)
        if len(matches) == 1:
            key = matches[0]
    installed = _installed(state, key)
    return {
        "key": key,
        "installed": installed,
        "read_only": key.startswith(READONLY_SKILL_KEY_PREFIXES),
        "same_name": matches if len(matches) > 1 else [],
        # An edit to the folder after the preview refuses the press (changed_since_preview).
        "fingerprint": folder_fingerprint(key) if installed else None,
    }


def _server_line(config: Any) -> str:
    """The launch line of an MCP server *config*, through the credential redactor: the
    snapshot is kept with the card, also when the import is declined."""
    from kiro_crew.platform import redact_via_context

    if not isinstance(config, dict):
        return ""
    if isinstance(config.get("url"), str):
        return redact_via_context(config["url"])
    command = config.get("command")
    args = [a for a in config.get("args") or [] if isinstance(a, str)]
    return redact_via_context(" ".join([command, *args])) if isinstance(command, str) else ""


def _import_trust_needed(name: str) -> bool:
    from kiro_crew.apps.execution import third_party_execution_allowed, trusted_app_names

    return not third_party_execution_allowed() and name not in trusted_app_names()


def _import_snapshot(p: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """Blocking: the conversion copies the package."""
    from kiro_crew.apps.manager import get_app
    from kiro_crew.apps.plugin_import import PluginImportError
    from kiro_crew.apps.plugin_import_checks import contained_source, stage

    made = (evidence[0] if evidence else {}).get("name")
    if isinstance(made, str) and made:
        info = get_app(made, grant_rows=False)
        if info is None:
            return {"installed": False}
        return {
            "installed": True,
            "enabled": bool(info.get("enabled")),
            "version": str(info.get("version") or ""),
            "source": str(info.get("source") or ""),
            # Another install of the same name, made since, has another time.
            "installed_at": str(info.get("installedAt") or ""),
        }
    try:
        source = contained_source(p["source_path"], p.get(kinds.PARAM_WORKSPACE) or "")
        staged = stage(source, p.get("name"))
    except PluginImportError as exc:
        raise _fail(exc.code, exc.message) from None
    except (OSError, ValueError) as exc:
        raise _fail("conversion_failed", f"the plugin could not be read: {type(exc).__name__}")
    try:
        manifest = staged.manifest
        name = staged.report.app_name
        report = staged.report.to_dict()
        raw_servers = manifest.get("mcpServers")
        servers: dict[str, Any] = raw_servers if isinstance(raw_servers, dict) else {}
        skills = [s for s in manifest.get("skills") or [] if isinstance(s, str)]
        return {
            "installed": get_app(name, grant_rows=False) is not None,
            "app_name": name,
            "source": source,
            "digest": staged.digest,
            "skills": skills,
            "mcp_servers": [{"name": k, "command": _server_line(v)} for k, v in servers.items()],
            "unmapped": [
                {"kind": u.get("kind", ""), "reason": u.get("reason", "")}
                for u in report.get("unmapped") or []
            ],
            # Turning any imported app on runs the execution check, servers or not.
            "trust_needed": _import_trust_needed(name),
        }
    finally:
        staged.close()


async def snapshot(
    kind: str, p: dict[str, Any], evidence: list[dict[str, Any]], *, state: Any
) -> dict[str, Any]:
    """The gateway's read of what card *kind* acts on (or, with *evidence*, what it made)."""
    if kind == kinds.KIND_SKILL_INSTALL:
        return await _install_snapshot(p, evidence, state)
    if kind == kinds.KIND_SKILL_REMOVE:
        return await asyncio.to_thread(_remove_snapshot, p, state)
    return await asyncio.to_thread(_import_snapshot, p, evidence)


def undo_changed(kind: str, current: Any, after: Any) -> bool:
    """Whether what an Undo would remove differs from what the card left."""
    cur, then = current or {}, after or {}
    if kind == kinds.KIND_SKILL_INSTALL:
        keys: tuple[str, ...] = ("installed", "fingerprint")
    else:
        # An import: the app it made, as it left it, switch included.
        keys = ("installed", "version", "source", "installed_at", "enabled")
    return cur.get("installed") is not True or any(cur.get(k) != then.get(k) for k in keys)


def after_shows(kind: str, after: Any) -> bool:
    """Whether the read after an Apply shows what the card wrote."""
    a = after or {}
    if kind == kinds.KIND_SKILL_REMOVE:
        return a.get("installed") is False
    # An import, also one whose trust or enable failed: its Undo compares only what installed.
    return a.get("installed") is True


__all__ = [
    "after_shows",
    "folder_fingerprint",
    "install_key",
    "is_code",
    "snapshot",
    "undo_changed",
]
