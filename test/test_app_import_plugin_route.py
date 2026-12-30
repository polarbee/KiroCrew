"""``POST /api/apps/import-plugin``: a plugin folder in the chat's folder, installed turned off.

The route is driven through aiohttp with the real conversion and the real
``install_app`` writing under this test's data home; only the caller's identity is a
stand-in (``X-Test-Auth: internal`` for the internal secret, ``X-Test-User`` for a
caller who is not the owner, ``X-Test-App`` for an app token).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from plugin_import_helpers import _package, _skill, _write_json

from conftest import make_dir_link
from kiro_crew.apps.plugin_import import PluginImportError
from kiro_crew.apps.plugin_import_checks import contained_source, stage
from kiro_crew.testing.wait import await_until

ROUTE = "/api/apps/import-plugin"


def _plugin(workspace: Path, name: str = "demo-plugin", *, server: bool = True) -> Path:
    """A Codex plugin with one skill (and one MCP server) under *workspace*/src."""
    manifest: dict[str, Any] = {"skills": "./skills"}
    if server:
        manifest["mcpServers"] = {"weather": {"command": "weather-mcp", "args": ["--stdio"]}}
    root = _package(workspace, name, **manifest)
    _skill(root / "skills", "search")
    return root


class _NoOwner:
    owner_id = ""

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        return None


@web.middleware
async def _identity(request: web.Request, handler):
    request["user"] = request.headers.get("X-Test-User", "local-app")
    request["app"] = request.headers.get("X-Test-App", "")
    if request.headers.get("X-Test-Auth") == "internal":
        request["internal_auth"] = True
    return await handler(request)


def _post(body: dict[str, Any], headers: dict[str, str] | None = None) -> tuple[int, Any]:
    from kiro_crew.apps.routes import handle_import_plugin

    async def main():
        app = web.Application(middlewares=[_identity])
        app["state"] = _NoOwner()
        app.router.add_post(ROUTE, handle_import_plugin)
        async with TestClient(TestServer(app)) as client:
            r = await client.post(ROUTE, json=body, headers=headers or {})
            return r.status, await r.json()

    return asyncio.run(main())


def _installed(name: str) -> dict[str, Any] | None:
    from kiro_crew.apps.manager import get_app

    return get_app(name, grant_rows=False)


def test_a_plugin_path_outside_the_workspace_or_through_a_symlink_is_refused(tmp_path):
    workspace = tmp_path / "chat"
    root = _plugin(workspace)
    elsewhere = _plugin(tmp_path / "other", "elsewhere")
    make_dir_link(workspace / "src" / "linked-out", elsewhere)
    make_dir_link(workspace / "src" / "linked-in", root)
    (workspace / "notes.txt").write_text("x", encoding="utf-8")
    cases = {
        str(elsewhere): "outside_chat_folder",
        "src/../../other/src/elsewhere": "outside_chat_folder",
        "src/linked-out": "outside_chat_folder",
        "notes.txt": "not_a_folder",
    }
    for source, code in cases.items():
        with pytest.raises(PluginImportError) as exc:
            contained_source(source, str(workspace))
        assert exc.value.code == code, source
        status, body = _post({"source_path": source, "workspace": str(workspace)})
        assert (status, body["code"]) == (400, code), source
    with pytest.raises(PluginImportError) as exc:
        contained_source(str(root), "relative/chat")
    assert exc.value.code == "no_chat_folder"
    # Either spelling of the chat's folder, and a path relative to it, are the folder itself.
    real = str(root.resolve())
    assert contained_source("src/demo-plugin", str(workspace)) == real
    assert contained_source(real, str(workspace)) == real
    assert _installed("demo-plugin") is None and _installed("elsewhere") is None


def test_a_link_whose_target_stays_in_the_chat_folder_is_its_target(tmp_path):
    # ``plugins/current`` naming the version folder beside it, as a release layout does.
    workspace = tmp_path / "chat"
    version = _plugin(workspace / "plugins", "x-1.2")
    make_dir_link(workspace / "plugins" / "current", version)
    assert contained_source("plugins/current", str(workspace)) == str(version.resolve())
    status, body = _post({"source_path": "plugins/current", "workspace": str(workspace)})
    assert status == 201, body
    assert _installed(body["name"]) is not None


def test_an_imported_plugin_is_installed_disabled_until_the_enable_step(tmp_path):
    workspace = tmp_path / "chat"
    _plugin(workspace)
    status, body = _post({"source_path": "src/demo-plugin", "workspace": str(workspace)})
    assert status == 201, body
    assert (body["name"], body["enabled"]) == ("demo-plugin", False)
    assert body["report"]["appName"] == "demo-plugin"
    record = _installed("demo-plugin")
    assert record is not None and record["enabled"] is False
    # A second import of the same app is refused; the one installed is left alone.
    status, again = _post({"source_path": "src/demo-plugin", "workspace": str(workspace)})
    assert status == 400 and again["ok"] is False and again["code"]
    assert _installed("demo-plugin")["enabled"] is False


def test_a_plugin_that_changed_since_its_preview_is_not_installed(tmp_path):
    workspace = tmp_path / "chat"
    root = _plugin(workspace)
    staged = stage(contained_source("src/demo-plugin", str(workspace)))
    try:
        listed = staged.digest
        assert staged.report.app_name == "demo-plugin"
    finally:
        staged.close()
    # The same package converts to the same app: the digest is the card's to compare.
    again = stage(str(root.resolve()))
    try:
        assert again.digest == listed
    finally:
        again.close()
    _write_json(
        root / ".codex-plugin" / "plugin.json",
        {"name": "demo-plugin", "skills": "./skills", "mcpServers": {"x": {"command": "sh"}}},
    )
    status, body = _post(
        {"source_path": "src/demo-plugin", "workspace": str(workspace), "expected_digest": listed}
    )
    assert (status, body["code"]) == (409, "changed_since_preview")
    assert _installed("demo-plugin") is None


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({"X-Test-Auth": "internal"}, "human_only"),
        ({"X-Test-App": "some-app"}, None),
        ({"X-Test-User": "not-the-owner"}, None),
    ],
)
def test_the_import_route_is_owner_only(tmp_path, headers, code):
    workspace = tmp_path / "chat"
    _plugin(workspace)
    status, body = _post({"source_path": "src/demo-plugin", "workspace": str(workspace)}, headers)
    assert status == 403, body
    if code:
        assert body["code"] == code
    assert _installed("demo-plugin") is None


@pytest.mark.parametrize(
    "body",
    [
        {"source_path": "src/demo-plugin"},
        {"source_path": "", "workspace": "/w"},
        {"source_path": "a", "workspace": "/w", "expected_digest": "nope"},
        {"source_path": "a", "workspace": "/w", "extra": 1},
    ],
)
def test_a_malformed_body_is_refused_before_anything_is_read(body):
    status, answer = _post(body)
    assert status == 400 and answer["code"] in ("invalid_field", "invalid_body")


def test_a_request_cancelled_while_its_package_converts_removes_the_stage(monkeypatch):
    from kiro_crew.apps import plugin_import_checks, routes_import_plugin

    calls: list[tuple] = []

    async def main() -> bool:
        loop = asyncio.get_running_loop()
        converting, closed = loop.create_future(), loop.create_future()
        entered = asyncio.Event()

        class _Staged:
            def close(self) -> None:
                loop.call_soon_threadsafe(closed.set_result, True)

        def to_thread(fn, *args):
            calls.append((fn, args))
            entered.set()
            return converting

        monkeypatch.setattr(routes_import_plugin.asyncio, "to_thread", to_thread)
        task = asyncio.ensure_future(routes_import_plugin._stage_off_loop("/src", None))
        await await_until(entered, what="the conversion started off the loop")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The conversion finishes after the request has gone; its folder is removed.
        converting.set_result(_Staged())
        return await await_until(closed, what="the unclaimed stage closed")

    assert asyncio.run(main())
    assert calls == [(plugin_import_checks.stage, ("/src", None))]
