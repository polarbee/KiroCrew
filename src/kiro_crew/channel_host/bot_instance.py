"""Which Bot instance owns an MCP event subscription sent to a Bot's address.

A Bot's address (``bot:<slug>``) follows its id, and a Bot that adopts a deleted Bot's kept
memory takes that id on purpose. So a row owned by the address, or by the session that
subscribed, would pass to the adopting Bot. The owner of a new ``to="bot"`` row is the Bot
instance instead: its id plus ``agents.<name>.instance``, a random token that every create
(an adopt too) writes into the new entry (``persist_member_config``), and that a Bot made
before tokens gets at its first subscribe. Nothing reuses one: a deleted Bot's token goes
with its config entry, so a Bot that adopts its store never matches its rows.

``docs/system-specs/modules/bot-subscription-parity.md`` states what this keeps.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import secrets
from collections.abc import Callable
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The config field of a Bot's entry that holds its token.
FIELD = "instance"
#: A token this build writes: ``secrets.token_hex(16)`` here, ``uuid4().hex`` at a create.
_TOKEN = re.compile(r"[0-9a-f]{32}")


def owner_key(slug: str, token: str) -> str:
    """The owner one Bot instance's rows carry."""
    return f"{slug}#{token}"


def _bot_named(cfg: Any, slug: str) -> Optional[tuple[str, Any]]:
    from kiro_crew import members

    for name, agent in cfg.agents.items():
        if not members.is_dispatchable_member_name(name):
            continue
        try:
            if members.member_slug(name, cfg) == slug:
                return name, agent
        except members.MemberSlugError:
            continue
    return None


def _whole_config() -> Any:
    """The loaded config, or None when it was not read whole: then nobody is judged."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
    from kiro_crew.config.unparsed import read_as_defaults

    try:
        cfg = KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - an unreadable config answers nothing
        return None
    degraded = set(getattr(cfg, "degraded_sections", ()) or ())
    if read_as_defaults(cfg) or degraded & {"agents", DEGRADED_WHOLE_CONFIG}:
        return None
    return cfg


def _valid(token: object) -> bool:
    return isinstance(token, str) and _TOKEN.fullmatch(token) is not None


def current_owner(slug: str) -> Optional[str]:
    """The owner key of the Bot *slug* now; ``""`` when no Bot has that id. None when that
    cannot be told: the config is not read whole, or the Bot's token is missing or not one
    this build wrote (a hand edit, a whole-file save from an older read). Then a row it may
    own is kept and sends nothing until the token is right again. Blocking."""
    cfg = _whole_config()
    if cfg is None:
        return None
    found = _bot_named(cfg, slug)
    if found is None:
        return ""
    token = getattr(found[1], FIELD, "")
    if _valid(token):
        return owner_key(slug, token)
    if token:
        logger.warning("events: Bot %r has an instance this build did not write", slug)
    return None


def stale(owner: str) -> Optional[bool]:
    """Whether *owner* (an owner key) is not the Bot of its id now: True, so what it owns
    wakes nobody; None when that cannot be told. Blocking."""
    slug, _, _ = owner.partition("#")
    now = current_owner(slug)
    return None if now is None else now != owner


def _token_to_write(slug: str) -> Optional[tuple[str, str, str]]:
    """``(name, member_id, token)`` of the live Bot *slug*, None when there is none or the
    config is not read whole. An absent token and the empty one a whole-record save writes
    both read as ``""``."""
    cfg = _whole_config()
    found = _bot_named(cfg, slug) if cfg is not None else None
    if found is None:
        return None
    name, agent = found
    return (name, getattr(agent, "member_id", ""), getattr(agent, FIELD, ""))


def owner_to_subscribe(slug: str, *, owns_rows: Callable[[], bool]) -> Optional[str]:
    """The owner key of the Bot *slug*, its token written first when its entry has none (a
    Bot made before tokens); None when the Bot or its entry cannot be read or written, or
    holds something there this build did not write, which is never written over. Nor is a
    token written while *owns_rows* says rows have an owner at the Bot's address: then the
    token it had was lost, and a new one would end them. Blocking."""
    found = _token_to_write(slug)
    if found is None:
        return None
    name, member_id, token = found
    if _valid(token):
        return owner_key(slug, token)
    if token:
        return None
    if owns_rows():
        logger.warning(
            "events: Bot %r has no instance but owns subscriptions; restore agents.%s.%s",
            slug,
            name,
            FIELD,
        )
        return None
    from kiro_crew.config.loader import _invalidate_config_cache, update_config_locked

    stored: list[str] = []

    def mutate(data: dict) -> Optional[dict]:
        stored.clear()  # update_config_locked may run the mutation again
        entry = (data.get("agents") or {}).get(name)
        # Written only where it was read missing: a token there since (another call's, or
        # a Bot re-made under the name since the read) is never taken as this call's.
        if (
            not isinstance(entry, dict)
            or (entry.get("member_id") or "") != member_id
            or entry.get(FIELD, "") != ""
        ):
            return None
        entry[FIELD] = secrets.token_hex(16)
        stored.append(entry[FIELD])
        return data

    try:
        update_config_locked(mutate=mutate)
    except Exception:  # noqa: BLE001 - said to the caller as unavailable
        logger.warning("events: the instance of Bot %r could not be saved", slug, exc_info=True)
        return None
    _invalidate_config_cache()
    return owner_key(slug, stored[0]) if stored else None


async def owner_at(address: str) -> Optional[str]:
    """:func:`current_owner` of the Bot *address* names; ``""`` for any other address.
    The ``owner_now`` of ``McpSource``."""
    from kiro_crew.channel_host.bot_inbox import slug_in

    slug = slug_in(address)
    if slug is None:
        return ""
    return await asyncio.to_thread(current_owner, slug)


async def caller_owner(
    address: str,
    *,
    subscribing: bool = False,
    owns_rows: Optional[Callable[[], bool]] = None,
) -> str:
    """The owner a call from the Bot's own thread acts as, for its Bot's *address*;
    ``""`` for a chat's address, or while it cannot be read (then the caller acts as its
    session alone). A subscribe writes the token first (:func:`owner_to_subscribe`, with
    *owns_rows*), and is refused while it cannot."""
    from kiro_crew.channel_host.bot_inbox import slug_in
    from kiro_crew.events.api import Refused

    slug = slug_in(address)
    if slug is None:
        return ""
    if not subscribing:
        found = await asyncio.to_thread(current_owner, slug)
        return found or ""
    owner = await asyncio.to_thread(
        functools.partial(owner_to_subscribe, slug, owns_rows=owns_rows or (lambda: False))
    )
    if owner is None:
        raise Refused("unavailable", "this Bot's identity could not be read or saved; try again")
    return owner
