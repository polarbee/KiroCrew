"""The rest of a conductor's `wait` that a queued message ended early.

A sleeping turn cannot read a queued message, so the message ends the sleep, and the step
the conductor had put off is then in nobody's hands: the turn that waited is over, and the
one the message starts answers the message. The gateway keeps the rest of the pause as a
one-shot wake-up of the same chat (:class:`kiro_crew.scheduling.chat_wakes.ChatWakes`), as
the ``schedule`` tool sets one: due when the sleep would have ended, once, after the
running turn, over a restart, and with no more rights than the turn that waited
(``channel_host.wake_rights``). With no wake-ups on this gateway nothing is kept, and the
tool's text sends the conductor back to `wait`.

One pause has one wake-up, however often it is interrupted, and no step is dropped on a
guess that two pauses are the same: a later `wait` that is interrupted too takes the kept
pause into its own (:func:`_joins`), and one that runs to its end is told what else is over
now (:func:`_hand_over`). When the conductor also sets a `schedule` for about the same time,
before or after, that one wakes the chat for both (:func:`into_schedule`). Only pauses and
schedules with the same rights go together, so no text of a turn with fewer rights reaches one
with more. A person's Stop calls all kept pauses off.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.scheduling.chat_wakes import Conversation

logger = logging.getLogger(__name__)

#: Most of one wait's own reason that the wake-up repeats, and most reasons in one.
_REASON_MAX = 500
_REASONS_MAX = 8
#: The tool's ping gives up after 5 s, and a sleep whose ending it missed sleeps on.
_KEEP_SECS = 3.5
#: A kept pause that ends this much before to this much after another `wait` does is over
#: with it: the model rounds, and it took a moment to answer the message.
_OVER_BEFORE_SECS = 60
_OVER_AFTER_SECS = 15
#: A `schedule` this much before to this much after the end of a kept pause is for the same
#: step in all likelihood: the model rounds what is left to whole minutes. It says both.
_SCHEDULE_SECS = 60
#: A schedule due sooner than this may be sent before the text is added to it.
_TOO_SOON_SECS = 5
#: How often, and how long apart, the sleep's own call is looked for: its frame may be read a
#: moment after its first ping is here.
_CALL_LOOKS = 20
_CALL_LOOK_SECS = 0.05
#: The reasons come first: a closed chat's bell note shows only how the text begins.
_HEAD = "You waited for this, and the time is over now:"
_TAIL = (
    "A message had ended that `wait` early. First look back at what came after it. If the step "
    "was done since, even before the time was over, or the user called it off, it is settled: do "
    "not do it again, do not repeat its result, and end this turn with one short line. Only if it "
    "is still open, do it now, once, and tell the user the result. If another step still has to "
    "wait for its time, call `wait` for the rest of that time: nothing else brings it back."
)
_tasks: set[asyncio.Task[Any]] = set()


def _text(reasons: list[str]) -> str:
    return "\n".join([_HEAD, *(f"- {reason}" for reason in reasons), "", _TAIL])


def _reasons(job: Any) -> list[str]:
    """What the kept pause *job* waits for: the lines :func:`_text` wrote."""
    return [line[2:] for line in job.message.splitlines() if line.startswith("- ")]


def _also(reasons: list[str]) -> str:
    """What a schedule for about the same time says too, after its own text."""
    return "\n\n" + _text(reasons)


def _spawn(work: Any) -> asyncio.Task[Any]:
    task = asyncio.ensure_future(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def _call_off(wakes: Any, chat: Conversation, jobs: list[Any]) -> None:
    """None of *jobs* starts a turn from here on, with no await; they leave the disk in the
    background."""
    ids = [job.id for job in jobs]
    if not ids:
        return
    wakes.call_off(ids)
    logger.info("kept pause: %d of %s called off", len(ids), chat.tab)

    async def remove() -> None:
        try:
            await wakes.remove_called_off(ids)
        except Exception:  # noqa: BLE001 - called off all the same until a restart
            logger.warning("kept pause: not removed for %s", chat.tab, exc_info=True)

    _spawn(remove())


def drop_all(state: Any, slot: Any) -> None:
    """A person stopped *slot*'s chat: call off its kept pauses."""
    from kiro_crew.scheduling.chat_wakes import conversation_of

    wakes = getattr(state, "_wakes", None)
    if wakes is None:
        return
    chat = conversation_of(slot)
    if chat is not None:
        _call_off(wakes, chat, wakes.kept_pauses(chat))


async def after_ping(
    request: web.Request,
    state: Any,
    slot: Any,
    provider: Any,
    body: dict[str, Any],
    reply: dict[str, Any],
) -> None:
    """After one ping of a `wait` on *slot*: keep the rest of a conductor's sleep that ends
    for a queued message (``reply["end_wait_kept"]``), and give one that slept to its end the
    kept pauses that are over too (``reply["kept_over"]``, their reasons)."""
    wakes = getattr(state, "_wakes", None)
    if wakes is None:
        return
    work: Any
    if body.get("wait_done"):
        if body.get("wait_over") is not True or not wakes.any_pause():
            return
        name, work = "kept_over", _hand_over
    elif reply.get("end_wait_reason") == "queued" and reply.get("end_wait_conductor"):
        name, work = "end_wait_kept", _keep
    else:
        return

    async def run() -> Any:
        try:
            return await work(request, state, wakes, slot, provider, body)
        except Exception:  # noqa: BLE001 - the sleep ends as it did, and the tool says so
            logger.warning("kept pause: failed for %s", slot.key, exc_info=True)
            return None

    task = _spawn(run())
    # Not cancelled when it takes longer: a pause stored late still comes, and the wait the
    # tool's text then asks for takes it over.
    await asyncio.wait({task}, timeout=_KEEP_SECS)
    if task.done() and not task.cancelled() and task.result():
        reply[name] = task.result()


async def _own_call(
    request: web.Request, slot: Any, provider: Any, body: dict[str, Any]
) -> dict[str, Any] | None:
    """The arguments of the running turn's own `wait` this ping comes from, or None: a
    sub-agent's `wait` can come with its parent's session key, and a late ping of the turn
    before this one comes with the same."""
    from kiro_crew.agent_sdk.open_calls import take_only_open_call
    from kiro_crew.member_memory_auth import session_key_is_attested

    turn, call = slot.task, None
    for _ in range(_CALL_LOOKS):
        if slot.task is not turn:
            return None
        call = take_only_open_call(provider, "wait")
        if call is not None:
            break
        await asyncio.sleep(_CALL_LOOK_SECS)
    if call is None or str(call.get("seconds")) != str(body.get("seconds")):
        logger.info("kept pause: no open call of the running turn is this wait's")
        return None
    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = request.get("internal_auth") is True and await asyncio.to_thread(
        session_key_is_attested, request, session_key
    )
    return call if attested else None


def _joins(job: Any, seconds: Any, now: float, ends: float) -> bool:
    """Whether the kept pause *job* goes into the one a `wait` of *seconds* that would end at
    *ends* leaves: it is over with it, or it is a `wait` of the same length called again.
    One that is due already waits for the running turn and comes right after it."""
    at = float(job.schedule.at_ts or 0)
    if at <= now or at > ends + _OVER_AFTER_SECS:
        return False
    return at >= ends - _OVER_BEFORE_SECS or job.name.split()[1] == str(seconds)


async def _with_rights(wakes: Any, chat: Conversation, jobs: list[Any], follows: Any) -> list[Any]:
    """The *jobs* whose wake-up has just the rights *follows*."""
    return [job for job in jobs if await wakes.rights_of(chat, job) == follows]


async def into_schedule(
    wakes: Any, chat: Conversation, at_ts: float, follows: Any
) -> tuple[str, Callable[[], None]]:
    """The text that a one-time schedule of *chat* for *at_ts*, about to be set by a turn with
    the rights *follows*, says too for the kept pauses it takes in, and what calls those off
    once it is set."""
    now = time.time()
    near = [
        job
        for job in wakes.kept_pauses(chat)
        if float(job.schedule.at_ts or 0) > now
        and abs(float(job.schedule.at_ts) - at_ts) <= _SCHEDULE_SECS
    ]
    taken = await _with_rights(wakes, chat, near, follows)
    reasons = list(dict.fromkeys(reason for job in taken for reason in _reasons(job)))
    text = _also(reasons[:_REASONS_MAX]) if reasons else ""
    return text, lambda: _call_off(wakes, chat, taken)


async def _keep(
    request: web.Request, state: Any, wakes: Any, slot: Any, provider: Any, body: dict[str, Any]
) -> bool:
    """Whether the rest of this sleep is kept now."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard.handlers.automation import _calling_slot, _conversation
    from kiro_crew.scheduling.chat_wakes import PAUSE_PREFIX

    # Read before anything is awaited, as the ``schedule`` tool's route does: the turn that
    # waited and its rights.
    session_key = request.headers.get("X-Session-Key", "").strip()
    if _calling_slot(state, session_key) is not slot:
        return False
    turn, stops, follows = slot.task, slot._stop_generation, wake_rights.setter_follows(slot)
    now = time.time()
    due = now + max(0, min(1800, int(body.get("remaining") or 0)))

    def same_turn() -> bool:
        return slot.task is turn and slot._stop_generation == stops

    call = await _own_call(request, slot, provider, body)
    chat = await _conversation(state, slot, "schedule") if call is not None else None
    if call is None or chat is None or not same_turn():
        return False
    near = [job for job in wakes.kept_pauses(chat) if _joins(job, call.get("seconds"), now, due)]
    joined = await _with_rights(wakes, chat, near, follows)
    reason = " ".join(str(call.get("reason") or "a set time").split())[:_REASON_MAX]
    reasons = dict.fromkeys([reason, *(old for job in joined for old in _reasons(job))])

    def lends() -> bool:
        return same_turn() and wake_rights.setter_follows(slot) == follows

    soonest = max(now + _TOO_SOON_SECS, due - _SCHEDULE_SECS)
    own = wakes.one_shots(chat, soonest, due + _SCHEDULE_SECS)
    for job in await _with_rights(wakes, chat, own, follows):
        new = [said for said in reasons if f"\n- {said}\n" not in job.message][:_REASONS_MAX]
        if not new or await wakes.add_text(chat, job, _also(new), lends=lends):
            _call_off(wakes, chat, joined)
            logger.info("kept pause: %s of %s says it too", job.id, slot.key)
            return True
    made = await wakes.schedule(
        chat,
        _text(list(reasons)[:_REASONS_MAX]),
        {"at_ts": due},
        follows=follows,
        lends=lends,
        name_prefix=f"{PAUSE_PREFIX}{call.get('seconds')} ",
    )
    if slot._stop_generation != stops:
        # A person's Stop came while it was stored, and did not find it.
        drop_all(state, slot)
        return False
    _call_off(wakes, chat, joined)
    logger.info("kept pause: %s of %s", made["id"], slot.key)
    return True


async def _hand_over(
    request: web.Request, state: Any, wakes: Any, slot: Any, provider: Any, body: dict[str, Any]
) -> list[str]:
    """The reasons of the kept pauses that are over by now, for the sleep that just ran to
    its end: its turn goes on now, so it does what they put off and no wake-up comes."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.scheduling.chat_wakes import conversation_of

    ends, chat, follows = time.time(), conversation_of(slot), wake_rights.setter_follows(slot)
    if chat is None or await _own_call(request, slot, provider, body) is None:
        return []
    ended = [
        job
        for job in wakes.kept_pauses(chat)
        if float(job.schedule.at_ts or 0) <= ends + _OVER_AFTER_SECS
    ]
    over = await _with_rights(wakes, chat, ended, follows)
    _call_off(wakes, chat, over)
    return list(dict.fromkeys(reason for job in over for reason in _reasons(job)))
