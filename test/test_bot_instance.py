"""A Bot's instance token: written once, kept through edits and restarts, never shared."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_member_memory_adopt import _create

from kiro_crew.channel_host import bot_instance
from kiro_crew.channel_host.bot_inbox import address_of
from kiro_crew.channel_host.bot_instance import caller_owner, current_owner, owner_at
from kiro_crew.events.api import Refused


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The crewmate routes past their independent owner check."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )

    async def _owner(request: Any, operation: Any) -> None:
        return None

    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.memory_admin.require_owner_dashboard_request", _owner
    )


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_delete,
        api_kirocrew_agent_update,
        api_kirocrew_agents_create,
    )

    app = web.Application()
    app.router.add_post("/api/agents", api_kirocrew_agents_create)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app.router.add_delete("/api/agents/{name}", api_kirocrew_agent_delete)
    return app


def _reload() -> None:
    """A later read sees the file, as a restart would."""
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()


def _set_instance(name: str, value: Any) -> None:
    """Write the Bot *name*'s entry as a hand edit or an older build would: *value*, or
    no ``instance`` key at all for :data:`ABSENT`."""
    from kiro_crew.config.loader import update_config_locked

    def mutate(data: dict) -> dict:
        entry = data["agents"][name]
        entry.pop("instance", None)
        if value is not ABSENT:
            entry["instance"] = value
        return data

    update_config_locked(mutate=mutate)
    _reload()


ABSENT = object()


def _stored(name: str) -> Any:
    from kiro_crew.config.loader import config_path

    return json.loads(config_path().read_text())["agents"][name].get("instance", ABSENT)


@pytest.mark.asyncio
async def test_each_create_writes_a_new_token_and_an_adopter_gets_its_own() -> None:
    async with TestClient(TestServer(_app())) as client:
        made = await (await _create(client, "reviewer")).json()
        slug = made["member_id"]
        first = current_owner(slug)
        assert first is not None and first.startswith(f"{slug}#")
        assert await caller_owner(address_of(slug), subscribing=True) == first
        assert (await client.delete("/api/agents/reviewer")).status == 200
        assert current_owner(slug) == ""
        adopted = await _create(client, "scout", adopt_memory_store=made["memory_store"])
        assert adopted.status == 200, await adopted.text()
    _reload()
    second = current_owner(slug)
    assert second is not None and second.startswith(f"{slug}#") and second != first


@pytest.mark.asyncio
async def test_a_bot_made_before_tokens_gets_one_at_its_first_subscribe() -> None:
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_instance("reviewer", ABSENT)
    address = address_of(slug)
    # Which instance it is cannot be told yet: it owns no row, and acts as its session.
    assert current_owner(slug) is None
    assert await caller_owner(address) == ""
    owner = await caller_owner(address, subscribing=True)
    assert owner.startswith(f"{slug}#")
    _reload()
    assert await owner_at(address) == owner
    assert await caller_owner(address, subscribing=True) == owner


@pytest.mark.asyncio
async def test_two_first_subscribes_at_once_write_one_token() -> None:
    """Only a call that read the entry with no token writes one, and only while it still
    has none: the others are refused and asked to try again, never handed a token they
    did not read."""
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_instance("reviewer", ABSENT)
    made = await asyncio.gather(
        *(caller_owner(address_of(slug), subscribing=True) for _ in range(4)),
        return_exceptions=True,
    )
    won = [owner for owner in made if isinstance(owner, str)]
    assert len(set(won)) == 1
    assert all(
        isinstance(lost, Refused) and lost.code == "unavailable" for lost in made if lost not in won
    )
    _reload()
    assert current_owner(slug) == won[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [ABSENT, ""], ids=["absent", "empty"])
async def test_a_bot_with_no_token_that_still_owns_rows_gets_none_written(value: Any) -> None:
    """Its token was lost (a whole-record save from an older read writes ``""``): a new
    one would end the rows it owns, so none is written until it is put back."""
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_instance("reviewer", value)
    with pytest.raises(Refused):
        await caller_owner(address_of(slug), subscribing=True, owns_rows=lambda: True)
    assert _stored("reviewer") == value
    # With no row owned there, the empty one a seeded default Bot carries is written.
    owner = await caller_owner(address_of(slug), subscribing=True, owns_rows=lambda: False)
    assert owner.startswith(f"{slug}#")


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "not-a-token", 7])
async def test_an_instance_this_build_did_not_write_is_unknown_and_never_written_over(
    value: Any,
) -> None:
    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
    _set_instance("reviewer", value)
    assert current_owner(slug) is None
    assert await owner_at(address_of(slug)) is None
    with pytest.raises(Refused) as refused:
        await caller_owner(address_of(slug), subscribing=True)
    assert refused.value.code == "unavailable"
    assert _stored("reviewer") == value


@pytest.mark.asyncio
async def test_an_edit_of_the_bot_keeps_its_token() -> None:
    """A rename, or any update written from a config read before the token, keeps it."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import persist_member_config

    async with TestClient(TestServer(_app())) as client:
        slug = (await (await _create(client, "reviewer")).json())["member_id"]
        _set_instance("reviewer", ABSENT)
        stale = KiroCrewConfig.load()
        owner = await caller_owner(address_of(slug), subscribing=True)
        renamed = await client.put("/api/agents/reviewer", json={"display_name": "Reviewer 2"})
        assert renamed.status == 200, await renamed.text()
        _reload()
        assert current_owner(slug) == owner
        # The whole record of a snapshot that never saw the token.
        await asyncio.to_thread(
            persist_member_config,
            stale,
            "reviewer",
            expected_store=stale.agents["reviewer"].memory_store,
        )
    _reload()
    assert current_owner(slug) == owner


@pytest.mark.asyncio
async def test_a_config_not_read_whole_answers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot_instance, "_whole_config", lambda: None)
    assert current_owner("momo") is None
    assert await owner_at(address_of("momo")) is None
    # A list or a cancel acts as the session alone; a subscribe is refused.
    assert await caller_owner(address_of("momo")) == ""
    with pytest.raises(Refused) as refused:
        await caller_owner(address_of("momo"), subscribing=True)
    assert refused.value.code == "unavailable"


@pytest.mark.asyncio
async def test_a_chat_address_has_no_owner() -> None:
    assert await owner_at("inbox:chat") == ""
    assert await caller_owner("inbox:chat", subscribing=True) == ""
