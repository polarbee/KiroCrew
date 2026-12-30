"""The rest of a conductor's `wait` that a queued message ended comes back as a wake-up.

The inbox store, the cron engine on its own store, the signatures and the tab are real; what
the chat takes is recorded, as in ``test_schedule_wakes.py``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from member_memory_helpers import make_request

from kiro_crew.agent_sdk import open_calls
from kiro_crew.channel_host import inbox_worker, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard import kept_pause
from kiro_crew.dashboard.handlers import automation
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
SESSION = "dashboard:tab-1"
ENTRY = {"path": "wakes.db", "account": "crew"}
WAIT = {"seconds": 300, "reason": "the pump settles, then read it"}
ENDED = {"end_wait": "w1", "end_wait_reason": "queued", "end_wait_conductor": True}


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        seen.append({"event": message.event, **kw})

    async def conversation(state: Any, slot: Any, op: object) -> Any:
        return CHAT

    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr(inbox_worker, "_receive", receive)
    monkeypatch.setattr(automation, "_conversation", conversation)
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: CHAT)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda slot: slot.follows)
    return seen


@pytest.fixture
def world(taken: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """One tab that runs a turn with one open `wait`."""
    slot = SimpleNamespace(
        key="tab-1",
        linked_session_key="",
        turn_running=True,
        task=object(),
        _stop_generation=0,
        follows=True,
    )
    it = SimpleNamespace(slot=slot, call=dict(WAIT), state=None)

    def take(provider: Any, tool: str) -> Any:
        assert tool == "wait"
        call, it.call = it.call, None
        return call

    monkeypatch.setattr(open_calls, "take_only_open_call", take)
    monkeypatch.setattr(kept_pause, "_CALL_LOOK_SECS", 0)
    return it


async def _start(world: Any) -> ChatWakes:
    bell = SimpleNamespace(push=lambda note: None)
    slots = {"tab-1": world.slot}
    state = SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell, _slots=slots)
    wakes = build(SimpleNamespace(dashboard_state=state), ENTRY)
    await wakes.start()
    state._wakes = wakes
    world.state = state
    return wakes


async def _ping(world: Any, reply: Any = None, *, attested=True, **body: Any) -> dict[str, Any]:
    """One ping of the open `wait`: by default the one that ends it for a queued message."""
    reply = dict(ENDED) if reply is None else reply
    body = {"wait_id": "w1", "seconds": 300, "remaining": 200, **body}
    request = make_request(
        world.state,
        "/api/session-keepalive",
        body=body,
        internal=True,
        session=SESSION,
        attested=attested,
    )
    await kept_pause.after_ping(request, world.state, world.slot, None, body, reply)
    return reply


def _waits_again(world: Any, reason: str, seconds: int = 300) -> None:
    world.slot.task = object()
    world.call = {"seconds": seconds, "reason": reason}


async def _over(world: Any, seconds: int = 300) -> dict[str, Any]:
    return await _ping(world, {"ok": True}, wait_done=True, wait_over=True, seconds=seconds)


@pytest.mark.asyncio
async def test_a_queued_message_leaves_the_rest_of_the_pause_to_one_wake(world, taken) -> None:
    wakes = await _start(world)
    try:
        before = time.time()
        assert (await _ping(world))["end_wait_kept"] is True
        (job,) = wakes._jobs_of(CHAT)
        assert before + 199 <= job.schedule.at_ts <= time.time() + 201
        assert job.header.startswith("w1:1:") and job.delete_after_run
        await wakes._fire(job)
        await wakes._fire(job)
        assert len(taken) == 1 and WAIT["reason"] in taken[0]["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("follows, code", [(False, "0"), (wake_rights.LISTED, "2")])
async def test_it_has_no_more_rights_than_the_turn_that_waited(world, follows, code) -> None:
    world.slot.follows = follows
    wakes = await _start(world)
    try:
        assert (await _ping(world))["end_wait_kept"] is True
        assert wakes._jobs_of(CHAT)[0].header.startswith(f"w1:{code}:")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why", ["job_end", "no conductor", "unattested", "no call", "other call", "no turn", "off"]
)
async def test_nothing_is_kept_and_nothing_is_said(world, why: str) -> None:
    wakes = await _start(world)
    try:
        reply = dict(ENDED)
        if why == "job_end":
            reply["end_wait_reason"] = why
        elif why == "no conductor":
            del reply["end_wait_conductor"]
        elif why == "no call":
            world.call = None
        elif why == "other call":
            world.call["seconds"] = 60
        elif why == "no turn":
            world.slot.turn_running = False
        elif why == "off":
            world.state._wakes = None
        said = dict(reply)
        assert await _ping(world, reply, attested=why != "unattested") == said
        assert wakes._jobs_of(CHAT) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "seconds, remaining, wakes_left",
    [(200, 195, 1), (300, 280, 1), (60, 50, 2), (900, 890, 2)],
    ids=["the rest", "all of it again", "a short other one", "a long other one"],
)
async def test_a_pause_interrupted_again_has_one_wake(world, seconds, remaining, wakes_left):
    wakes = await _start(world)
    try:
        await _ping(world)
        for n in range(2):
            _waits_again(world, f"again {n}", seconds)
            reply = await _ping(world, seconds=seconds, remaining=remaining - n)
            assert reply["end_wait_kept"] is True
        jobs = sorted(wakes.kept_pauses(CHAT), key=lambda job: job.schedule.at_ts)
        assert len(jobs) == wakes_left
        said = [reason for job in jobs for reason in kept_pause._reasons(job)]
        # Whatever the model calls it, no step is dropped.
        assert sorted(said) == ["again 0", "again 1", WAIT["reason"]]
        await async_wait_until(lambda: len(wakes._jobs_of(CHAT)) == wakes_left)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["schedule", "pause"])
@pytest.mark.parametrize(
    "off, rights, wakes_left",
    [(-50, True, 1), (0, True, 1), (50, True, 1), (120, True, 2), (0, False, 2)],
    ids=["a bit before", "the same time", "a bit after", "another time", "other rights"],
)
async def test_a_schedule_for_the_same_time_wakes_the_chat_for_both(
    world, taken, first, off, rights, wakes_left
) -> None:
    wakes = await _start(world)
    args = {"in_seconds": 200 + off, "text": "Read pump A"}

    async def schedule() -> str:
        said = await automation._answer(wakes, CHAT, rights, "schedule", args, lends=lambda: True)
        assert said.startswith("Set.")
        return said.partition("id: ")[2].partition(".")[0]

    try:
        own = await schedule() if first == "schedule" else ""
        assert (await _ping(world))["end_wait_kept"] is True
        own = own or await schedule()
        await async_wait_until(lambda: len(wakes._jobs_of(CHAT)) == wakes_left)
        (job,) = [job for job in wakes._jobs_of(CHAT) if job.id == own]
        assert await wakes.rights_of(CHAT, job) is rights
        assert (WAIT["reason"] in job.message) is (wakes_left == 1)
        assert len(wakes.kept_pauses(CHAT)) == wakes_left - 1
        # Ended by a message once more, for what is left: nothing new comes.
        _waits_again(world, WAIT["reason"], 200)
        await _ping(world, seconds=200, remaining=199)
        await async_wait_until(lambda: len(wakes._jobs_of(CHAT)) == wakes_left)
        if wakes_left == 1:
            await wakes._fire(job)
            (event,) = taken
            assert event["own_text"].count(WAIT["reason"]) == 1
            assert "Read pump A" in event["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_pause_goes_into_no_turn_or_pause_with_other_rights(world, monkeypatch) -> None:
    wakes = await _start(world)
    try:
        world.slot.follows = False
        await _ping(world)
        world.slot.follows = True
        _waits_again(world, "the owner's own")
        await _ping(world, remaining=199)
        theirs, mine = wakes.kept_pauses(CHAT)
        assert kept_pause._reasons(theirs) == [WAIT["reason"]]
        assert kept_pause._reasons(mine) == ["the owner's own"]
        now = time.time()
        monkeypatch.setattr(kept_pause.time, "time", lambda: now + 210)
        _waits_again(world, "once more")
        assert (await _over(world))["kept_over"] == ["the owner's own"]
        assert wakes.kept_pauses(CHAT) == [theirs]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wait_that_runs_to_its_end_does_the_kept_step_itself(world, monkeypatch) -> None:
    wakes = await _start(world)
    try:
        await _ping(world)
        _waits_again(world, "another pump, longer")
        assert "kept_over" not in await _over(world)  # the kept one is not over yet
        now = time.time()
        monkeypatch.setattr(kept_pause.time, "time", lambda: now + 210)
        _waits_again(world, "the pump again")
        assert (await _over(world))["kept_over"] == [WAIT["reason"]]
        assert wakes.kept_pauses(CHAT) == []
        _waits_again(world, "and again")
        assert "kept_over" not in await _over(world)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_subagents_wait_takes_no_pause_of_its_parent(world, monkeypatch) -> None:
    wakes = await _start(world)
    try:
        await _ping(world)
        now = time.time()
        monkeypatch.setattr(kept_pause.time, "time", lambda: now + 210)
        assert "kept_over" not in await _over(world)  # the parent's turn has no open `wait`
        assert len(wakes.kept_pauses(CHAT)) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_drops_a_wake_that_was_sent_already_and_no_schedule(world, taken) -> None:
    wakes = await _start(world)
    try:
        own = await wakes.schedule(CHAT, "mine", {"at_ts": time.time() + 400}, follows=True)
        await _ping(world)
        (job,) = [job for job in wakes._jobs_of(CHAT) if job.id != own["id"]]
        kept_pause.drop_all(world.state, world.slot)
        event = f"sch_{job.id}_{int(job.schedule.at_ts)}"
        assert wakes.quiet_state(CHAT, event) == "gone"
        assert wakes.quiet_state(CHAT, f"sch_{own['id']}_1") is None
        await async_wait_until(lambda: [j.id for j in wakes._jobs_of(CHAT)] == [own["id"]])
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert taken == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stop_while_it_is_stored_keeps_nothing(world, monkeypatch) -> None:
    wakes = await _start(world)
    real = wakes.schedule

    async def schedule(*args: Any, **kw: Any) -> Any:
        made = await real(*args, **kw)
        world.slot._stop_generation += 1
        return made

    monkeypatch.setattr(wakes, "schedule", schedule)
    try:
        assert "end_wait_kept" not in await _ping(world)
        await async_wait_until(lambda: wakes._jobs_of(CHAT) == [])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_slow_store_does_not_hold_the_ping(world, monkeypatch) -> None:
    wakes = await _start(world)
    gate = asyncio.Event()

    async def schedule(*args: Any, **kw: Any) -> Any:
        await gate.wait()
        return {"id": "j", "next": 0}

    monkeypatch.setattr(wakes, "schedule", schedule)
    monkeypatch.setattr(kept_pause, "_KEEP_SECS", 0.01)
    try:
        assert "end_wait_kept" not in await _ping(world)
    finally:
        gate.set()
        await wakes.stop()


def test_only_the_one_open_call_gives_its_arguments() -> None:
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    spent: set[str] = set()
    calls = {"c1": {"arguments": {**WAIT, "__purpose": "x"}}, "c2": dict(WAIT)}
    named = SimpleNamespace(mcp_server_name="kirocrew-core", tool_name="wait")
    tracker = SimpleNamespace(
        states=lambda: [(call_id, named) for call_id in calls],
        is_spent=spent.__contains__,
        spend=lambda call_id: spent.add(call_id) is None,
    )
    raw = {scoped_tool_cache_key("s", call_id): given for call_id, given in calls.items()}
    handle = SimpleNamespace(_tool_tracker=tracker, _session_id="s", _tool_call_raw_params=raw)
    provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
    assert open_calls.take_only_open_call(provider, "wait") is None
    del calls["c2"]
    assert open_calls.take_only_open_call(provider, "wait") == WAIT
    assert open_calls.take_only_open_call(provider, "wait") is None
    assert open_calls.take_only_open_call(None, "wait") is None
