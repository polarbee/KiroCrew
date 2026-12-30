"""A change card records whether a person asked for it, and a Bot's check-in keeps its own cards.

rfc-agent-self-change, "Who may ask, and who presses": a card is raised from a turn a
person sent, and the turn that continues the asking chat after a press carries that
same request, so the card it raises records it too. A Bot's thread keeps what it may
raise from a turn the user did not send: its own-work cards and a capabilities card
that only adds servers the gateway already runs. Which turn is admitted at all is
pinned against the real admission in ``test_guide_admission.py``.
"""

from __future__ import annotations

import change_cards_helpers
from aiohttp import web
from change_cards_helpers import AGENT, SLOT, Clock, _propose, _propose_setting, _run
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    PROPOSE,
    _call,
    _owner_ok,
    _quiet_sel,
    _seed,
    _thread,
)

from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.chat_utils_injected_rows import CARD_IDS_META_KEY
from kiro_crew.dashboard.handlers import guide_turn_origin

world = change_cards_helpers.world


def test_a_card_a_person_asked_for_records_that_and_never_shows_it(world, tmp_path) -> None:
    store = CardStore(tmp_path / "c.json", clock=Clock())

    async def go(c):
        return await _propose_setting(c)

    card = _run(world, store, go)
    assert store.get(card["id"])["raised_on_person_turn"] is True
    assert "raised_on_person_turn" not in card


def test_the_next_card_a_continuation_raises_carries_the_same_request(world, tmp_path) -> None:
    store = CardStore(tmp_path / "c.json", clock=Clock())
    first = _propose(store, raised_on_person_turn=True)

    async def go(c):
        slot = c.server.app["state"].get_slot(SLOT)
        slot._turn_user_sent = False
        meta = {"injectKind": "card_result", CARD_IDS_META_KEY: [first["id"]]}
        slot._turn_row = {"role": "inject", "meta": meta}
        r = await c.post(
            "/api/cards/agent/propose",
            json={"kind": "setting.change", "params": {"path": "chat.verbosity", "value": "brief"}},
            headers=AGENT,
        )
        assert r.status == 200, await r.text()
        return await r.json()

    card = _run(world, store, go)
    assert store.get(card["id"])["raised_on_person_turn"] is True


def test_a_card_raised_for_a_persons_turn_records_it_with_no_flag_passed(world, tmp_path) -> None:
    """A raise site that passes no flag (a reconnect's next card) records what the
    chat's running turn carries, so the turn after it may raise the next card too."""
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

    store = CardStore(tmp_path / "c.json", clock=Clock())

    async def go(c):
        state = c.server.app["state"]
        assert state.get_slot(SLOT)._turn_user_sent is True
        return await propose_in_slot(
            state,
            SLOT,
            f"dashboard:{SLOT}",
            kind="setting.change",
            params={"path": "chat.verbosity", "value": "brief"},
            reason="you asked for shorter answers",
        )

    card = _run(world, store, go)
    assert store.get(card["id"])["raised_on_person_turn"] is True


def test_a_card_raised_on_a_gateway_turn_with_no_flag_records_no_request(world, tmp_path) -> None:
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

    store = CardStore(tmp_path / "c.json", clock=Clock())

    async def go(c):
        state = c.server.app["state"]
        state.get_slot(SLOT)._turn_user_sent = False
        return await propose_in_slot(
            state,
            SLOT,
            f"dashboard:{SLOT}",
            kind="setting.change",
            params={"path": "chat.verbosity", "value": "brief"},
            reason="the gateway's own change",
        )

    card = _run(world, store, go)
    assert store.get(card["id"])["raised_on_person_turn"] is False


def test_a_card_the_gateway_raised_records_no_persons_request(tmp_path) -> None:
    """``propose_in_slot`` for the gateway's own cards (a held-back project server)."""
    store = CardStore(tmp_path / "c.json", clock=Clock())
    assert _propose(store)["raised_on_person_turn"] is False


def _capture(monkeypatch) -> list[dict]:
    """Each card the Bot's request raises, with whether the request counted as a person's."""
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    seen: list[dict] = []

    async def fake_propose(request, _slot_key, _sk, *, kind, params, reason, **_kw):
        seen.append({"kind": kind, "person": request.get(guide_turn_origin.REQ_PERSON_REQUEST)})
        return web.json_response({"ok": True})

    monkeypatch.setattr(card_routes, "propose_for_caller", fake_propose)
    return seen


def test_a_bot_check_in_may_still_raise_its_own_work_and_gateway_server_cards(
    _floor_monkeypatch,
) -> None:
    from kiro_crew import change_card_catalog as catalog

    seen = _capture(_floor_monkeypatch)
    _seed()
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot._turn_goal_checkin = True
    goal = {"request": "goal", "params": {"long_term": "Ship the docs site"}}
    gateway = {"additions": [{"server": "teamchat", "source": "gateway"}]}
    servers = {"request": "capabilities", "params": {"draft": gateway}}
    assert _call(state, PROPOSE, goal, slot.key)[0] == 200
    status, body = _call(state, PROPOSE, servers, slot.key)
    assert body.get("code") != "not_user_turn", (status, body)
    outside = {"additions": [{"server": "x", "source": "registry", "registry_id": "io.x/x"}]}
    for ask in (
        {"request": "model", "params": {"model": "auto"}},
        {"request": "capabilities", "params": {"draft": outside}},
    ):
        status, body = _call(state, PROPOSE, ask, slot.key)
        assert (status, body["code"]) == (403, "not_user_turn")
    assert seen[0] == {"kind": catalog.KIND_CREWMATE_GOAL, "person": False}
    assert all(card["person"] is False for card in seen)
