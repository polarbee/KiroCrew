"""The section the last read that parsed it gave, kept while a later read discards it.

The loader answers a section it cannot read (a non-object ``agent``, a tailnet list
with a blank entry) with its defaults or a fail-closed stand-in, and names it in that
read's ``_read_degraded_sections``. The live snapshot must not take those values:
while the section cannot be read, what is in force is what the last read that parsed
it gave, never the defaults and never the copy the gateway started with. This is the
watcher's one place for that rule, so every point-of-use reader and live applier that
reads the snapshot answers from those values.

The snapshot's per-read set then says what its values are: a section it names holds
defaults no read has replaced since the watcher's baseline. The gates keep reading the
sticky ``degraded_sections``, which this leaves as the new read reported it.
"""

from __future__ import annotations

import copy
from dataclasses import fields, is_dataclass
from typing import Any, Iterable

from kiro_crew.config.resolution import degraded_now


def _within(name: str, names: Iterable[str]) -> bool:
    """Whether *name*, or a section it sits in, is one of *names*."""
    parts = name.split(".")
    held = set(names)
    return any(".".join(parts[:i]) in held for i in range(1, len(parts) + 1))


def _path_exists(cfg: Any, path: str) -> bool:
    node = cfg
    for part in path.split("."):
        if not is_dataclass(node) or part not in {f.name for f in fields(node)}:
            return False
        node = getattr(node, part)
    return True


def _value_at(cfg: Any, path: str) -> Any:
    node = cfg
    for part in path.split("."):
        node = getattr(node, part)
    return node


def _put(root: Any, path: str, value: Any) -> None:
    """Set *path* on *root* (a copy), copying each section on the way so none is shared."""
    *parents, leaf = path.split(".")
    node = root
    for part in parents:
        child = copy.copy(getattr(node, part))
        object.__setattr__(node, part, child)
        node = child
    object.__setattr__(node, leaf, value)


def keep_last_good_sections(prev: Any, cfg: Any) -> Any:
    """*cfg* with each section its read discarded taken from *prev*, the snapshot in force.

    *prev* answers by induction: a section it does not name in its own per-read set is
    one the last read that parsed it gave. A section *prev* names too (it was discarded
    on the watcher's baseline and on every read since) has nothing better to keep and
    stays as this read left it, named. A section *prev* holds whole but with a part it
    names (``dashboard.tailscale``) keeps that part's name. Returns *cfg* itself when
    there is nothing to keep, a shallow copy otherwise; the loader's object is never
    changed.
    """
    if prev is None:
        return cfg
    discarded = degraded_now(cfg)
    if not discarded:
        return cfg
    held = degraded_now(prev)
    kept = {
        name
        for name in discarded
        if not _within(name, held) and _path_exists(cfg, name) and _path_exists(prev, name)
    }
    outer = sorted(n for n in kept if not _within(n, kept - {n}))
    if not outer:
        return cfg
    out = copy.copy(cfg)
    for name in outer:
        _put(out, name, _value_at(prev, name))
    carried = {name for name in held if any(name.startswith(top + ".") for top in outer)}
    object.__setattr__(out, "_read_degraded_sections", frozenset((discarded - kept) | carried))
    return out
