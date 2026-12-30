"""A section repaired after a malformed value applies on the read that repairs it.

The loader keeps every section it has seen malformed in ``degraded_sections`` for the
life of the process, so its gates stay closed. The live appliers and the point-of-use
reads decide on what the snapshot holds (``degraded_now``): while the file holds the
bad value the snapshot keeps the section in force, and the read that repairs it
applies, a revocation included. Each case breaks a section on disk through the real
loader and watcher, then repairs it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from _hot_reload_helpers import write_config as _write
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name

from kiro_crew import approval_mode_live as aml
from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_TAILSCALE, degraded_now
from kiro_crew.dashboard import tailnet, tailnet_live
from kiro_crew.dashboard.server import _resolve_tailnet_trust
from kiro_crew.dashboard.tailnet import TailnetTrust
from kiro_crew.safety_override import reset_singleton, safety_override

_YOU = "you@example.com"
_OTHER = "other@example.com"


@pytest.fixture(autouse=True)
def _fresh_override():
    reset_singleton()
    yield
    reset_singleton()


def _tailscale(*logins: str) -> dict:
    return {
        "dashboard": {
            "tailscale": {"enabled": True, "trust_identity": True, "allowed_logins": list(logins)}
        }
    }


@pytest.mark.asyncio
async def test_a_login_removed_after_a_repaired_tailnet_list_is_no_longer_trusted(
    cfg_file: Path,
) -> None:
    _write(cfg_file, _tailscale(_YOU, _OTHER))
    w = live.ConfigWatch()
    w.prime(KiroCrewConfig.load())
    holder = tailnet_live.TailnetTrustHolder(
        TailnetTrust(trust_identity=True, allowed_logins=(_YOU, _OTHER))
    )
    w.subscribe(
        "dashboard.tailscale",
        callback=lambda change: tailnet_live.apply_change(
            {}, holder, _resolve_tailnet_trust, change
        ),
        name="tailnet",
    )

    with patch.object(tailnet, "is_governance_pinned_off", return_value=False):
        _write(cfg_file, _tailscale(_YOU, ""))
        await w.refresh_now()
        assert DEGRADED_TAILSCALE in degraded_now(KiroCrewConfig.load())
        broken = w.snapshot()
        assert broken is not None and DEGRADED_TAILSCALE in broken.degraded_sections
        assert broken.dashboard.tailscale.allowed_logins == [_YOU, _OTHER], "the last good list"
        assert holder.current().allowed_logins == (_YOU, _OTHER), "kept while the file is bad"

        _write(cfg_file, _tailscale(_YOU))
        await w.refresh_now()

    repaired = w.snapshot()
    assert repaired is not None and DEGRADED_TAILSCALE in repaired.degraded_sections
    assert holder.current().allowed_logins == (_YOU,)
    assert not w._stale


@pytest.mark.asyncio
async def test_an_agent_section_repaired_after_a_non_object_applies_its_mode_and_grant(
    cfg_file: Path,
) -> None:
    _write(
        cfg_file, {"agent": {"approval_mode": "interactive", "dangerously_skip_permissions": True}}
    )
    boot = KiroCrewConfig.load()
    w = live.watch()
    w.prime(boot)
    sub = aml.follow_declared_grant()
    callback = sub.callback()
    assert callback is not None
    with patch("kiro_crew.safety_override.sel"):
        # The grant the boot arms from the same file.
        await callback(
            ConfigChange(old=None, new=boot, changed=frozenset({aml.DECLARED_GRANT_PATH}))
        )
        assert safety_override().is_declared

        _write(cfg_file, {"agent": "not an object"})
        await w.refresh_now()
        assert aml.live_agent(boot).approval_mode == "interactive", "kept while the file is bad"
        assert live.section_in_force("agent", boot.agent).approval_mode == "interactive"
        assert safety_override().is_declared

        _write(cfg_file, {"agent": {"approval_mode": "auto"}})
        await w.refresh_now()

        snap = live.snapshot()
        assert snap is not None and "agent" in snap.degraded_sections
        assert aml.live_agent(boot).approval_mode == "auto"
        assert live.section_in_force("agent", boot.agent).approval_mode == "auto"
        assert not safety_override().is_declared, "the repaired section withdraws the grant"
    assert not w._stale


def test_a_config_built_without_a_read_answers_with_its_degraded_sections() -> None:
    built = KiroCrewConfig(_degraded_sections=frozenset({"agent"}))
    assert built._read_degraded_sections is None
    assert degraded_now(built) == frozenset({"agent"})
    read = KiroCrewConfig(
        _degraded_sections=frozenset({"agent", "dashboard"}),
        _read_degraded_sections=frozenset({"dashboard"}),
    )
    assert degraded_now(read) == frozenset({"dashboard"})
