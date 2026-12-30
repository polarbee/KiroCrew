"""The idle session pressure recycle (``session_pressure_recycle``).

Covers each skip rule, each episode start and stop condition, the shared-runtime
order, and that the layer stays off by default.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import session_cleanup_spare
from kiro_crew import session_pressure_recycle as pr
from kiro_crew.config.sections_session import SessionConfig
from kiro_crew.resource_status import POSTURE_AMPLE, POSTURE_CRITICAL, POSTURE_TIGHT

_REAL_HOLDS = pr.holds_open_ledger_item
IDLE = 3600.0  # past the default 1800 s idle floor
NOW = 100_000.0


def _settings(**over: Any) -> pr.Settings:
    base = dict(enabled=True, hold_secs=60.0, min_idle_secs=1800.0, stop_psi=5.0)
    base.update(over)
    return pr.Settings(**base)


class _Sem:
    def __init__(self, locked: bool = False) -> None:
        self._locked = locked

    def locked(self) -> bool:
        return self._locked


def _session(idle: float = IDLE, *, busy: bool = False, launch: Any = None) -> Any:
    return SimpleNamespace(last_used=NOW - idle, semaphore=_Sem(busy), launch=launch)


class _Cleanup:
    def __init__(self, rows, *, persistent=(), subagents=(), injecting=()) -> None:
        self.rows = rows
        self.subagents = set(subagents)
        self.injecting = set(injecting)
        self.cleaned = 0
        self._deps = SimpleNamespace(
            monotonic=lambda: NOW,
            get_persistent_keys=lambda: frozenset(persistent),
            get_channel_prefix=lambda: "slack:",
            get_maintenance_executor=lambda: None,
            stats_factory=lambda: SimpleNamespace(inc_session_cleaned=self._inc),
        )

    def _inc(self) -> None:
        self.cleaned += 1

    def session_runtime_pids(self):
        return list(self.rows)

    def _harness_background_launch(self, session):
        return session.launch

    def _injection_pending(self, key: str) -> bool:
        return key in self.injecting

    async def _has_attached_subagents(self, key: str) -> bool:
        return key in self.subagents


class _Manager:
    def __init__(self, cleanup: _Cleanup, *, enabled: bool = True, found: bool | None = False):
        session = SessionConfig()
        session.pressure_recycle = enabled
        self._cfg = SimpleNamespace(session=session)
        self._cleanup = cleanup
        self._lock = asyncio.Lock()
        self._pressure_recycle = pr.PressureRecycleState()
        self._memory_guard = SimpleNamespace(last_found=found)
        self.resets: list[str] = []
        self.notices: list[tuple[str, str]] = []

    def _cleanup_boundary(self) -> _Cleanup:
        return self._cleanup

    async def reset(self, key, *, expect_session, skip_if_busy, skip_if_injecting) -> bool:
        assert skip_if_busy and skip_if_injecting and expect_session is not None
        self.resets.append(key)
        return True

    async def _fire_recycle_callback(self, key: str, *, reason: str) -> None:
        self.notices.append((key, reason))


@pytest.fixture(autouse=True)
def _measure(_floor_monkeypatch: pytest.MonkeyPatch) -> dict[int, int]:
    sizes: dict[int, int] = {}

    async def build(_cleanup, _loop):
        return lambda pid: sizes.get(pid, 100)

    _floor_monkeypatch.setattr(session_cleanup_spare, "build_rss_measure", build)
    return sizes


@pytest.fixture(autouse=True)
def _bound(_floor_monkeypatch: pytest.MonkeyPatch) -> set[str]:
    keys: set[str] = set()
    _floor_monkeypatch.setattr(pr, "holds_open_ledger_item", keys.__contains__)
    return keys


def _run(manager: _Manager, *, armed: bool = True) -> bool:
    status = SimpleNamespace(decision_posture=POSTURE_CRITICAL, available_gb=1.0)
    return asyncio.run(pr.run_pass(manager, status, armed=armed, stall=50.0, guard=None))


# --- default off ---------------------------------------------------------------


def test_off_by_default() -> None:
    cfg = SimpleNamespace(session=SessionConfig())
    assert pr.settings_of(cfg).enabled is False
    state = pr.PressureRecycleState()
    took = pr.advance(
        state, pr.settings_of(cfg), armed=True, posture=POSTURE_CRITICAL, stall=90.0, now=1e6
    )
    assert took is False and state.armed_since is None


def test_off_pass_recycles_nothing() -> None:
    cleanup = _Cleanup([("a", 1, _session())])
    manager = _Manager(cleanup, enabled=False)
    assert _run(manager) is False and manager.resets == []


def test_snapshot_absent_when_off_and_unused() -> None:
    manager = _Manager(_Cleanup([]), enabled=False)
    assert pr.snapshot(manager) is None
    manager._pressure_recycle.recycled = 2
    assert pr.snapshot(manager) == {"enabled": False, "episode": False, "recycled": 2}


# --- episode start and stop ---------------------------------------------------


def test_start_waits_for_hold() -> None:
    state, s = pr.PressureRecycleState(), _settings()
    assert not pr.advance(state, s, armed=True, posture=POSTURE_CRITICAL, stall=90, now=0)
    assert not pr.advance(state, s, armed=True, posture=POSTURE_CRITICAL, stall=90, now=59)
    assert pr.advance(state, s, armed=True, posture=POSTURE_CRITICAL, stall=90, now=60)


def test_break_in_trigger_restarts_hold() -> None:
    state, s = pr.PressureRecycleState(), _settings()
    pr.advance(state, s, armed=True, posture=POSTURE_CRITICAL, stall=90, now=0)
    pr.advance(state, s, armed=False, posture=POSTURE_TIGHT, stall=90, now=30)
    assert not pr.advance(state, s, armed=True, posture=POSTURE_CRITICAL, stall=90, now=61)
    assert pr.advance(state, s, armed=True, posture=POSTURE_CRITICAL, stall=90, now=121)


def test_start_needs_guard_to_find_no_tree() -> None:
    cleanup = _Cleanup([("a", 1, _session())])
    manager = _Manager(cleanup, found=True)
    assert _run(manager) is False
    assert manager.resets == [] and manager._pressure_recycle.episode is False


def test_guard_never_ran_counts_as_found() -> None:
    manager = _Manager(_Cleanup([("a", 1, _session())]), found=None)
    assert _run(manager) is False and manager.resets == []


def test_episode_passes_after_trigger_lifts() -> None:
    state, s = pr.PressureRecycleState(episode=True), _settings()
    assert pr.advance(state, s, armed=False, posture=POSTURE_TIGHT, stall=3, now=0)
    assert pr.advance(state, s, armed=False, posture=POSTURE_AMPLE, stall=7, now=1)


def test_unarmed_pass_in_episode_ignores_guard_result() -> None:
    cleanup = _Cleanup([("a", 1, _session())])
    manager = _Manager(cleanup, found=True)
    manager._pressure_recycle.episode = True
    assert _run(manager, armed=False) is True and manager.resets == ["a"]


def test_episode_ends_below_stop_bar_once_posture_clears() -> None:
    state, s = pr.PressureRecycleState(episode=True), _settings()
    assert not pr.advance(state, s, armed=False, posture=POSTURE_AMPLE, stall=4.9, now=0)
    assert state.episode is False


def test_episode_holds_while_posture_tight_even_with_low_stall() -> None:
    state, s = pr.PressureRecycleState(episode=True), _settings()
    assert pr.advance(state, s, armed=False, posture=POSTURE_TIGHT, stall=0.0, now=0)
    assert state.episode is True


def test_unreadable_stall_lets_posture_end_episode() -> None:
    assert pr.episode_over(POSTURE_AMPLE, None, 5.0)
    assert not pr.episode_over(POSTURE_CRITICAL, None, 5.0)


def test_switching_off_ends_episode() -> None:
    state = pr.PressureRecycleState(episode=True, armed_since=0)
    assert not pr.advance(
        state, _settings(enabled=False), armed=True, posture=POSTURE_CRITICAL, stall=90, now=1
    )
    assert state.episode is False and state.armed_since is None


def test_stall_figure_prefers_cgroup_share() -> None:
    assert pr.stall_figure(12.0, 30.0) == 30.0
    assert pr.stall_figure(12.0, None) == 12.0


# --- skip rules ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "kwargs"),
    [
        pytest.param([("p", 1, _session())], {"persistent": ["p"]}, id="persistent"),
        pytest.param([("slack:c", 1, _session())], {}, id="channel"),
        pytest.param([("a", 1, _session(idle=600))], {}, id="idle-below-floor"),
        pytest.param([("a", 1, _session(busy=True))], {}, id="turn-in-flight"),
        pytest.param([("a", 1, _session())], {"injecting": ["a"]}, id="injection"),
        pytest.param([("a", 1, _session(launch=(120.0, "Workflow")))], {}, id="bg-launch"),
        pytest.param([("a", 1, _session())], {"subagents": ["a"]}, id="sub-agents"),
    ],
)
def test_skip_rule(rows, kwargs) -> None:
    manager = _Manager(_Cleanup(rows, **kwargs))
    assert _run(manager) is False and manager.resets == []


def test_old_background_launch_does_not_hold() -> None:
    manager = _Manager(_Cleanup([("a", 1, _session(launch=(90_000.0, "old")))]))
    assert _run(manager) is True and manager.resets == ["a"]


def test_skipped_session_falls_through_to_next() -> None:
    rows = [("old", 1, _session(idle=9000)), ("young", 2, _session(idle=4000))]
    manager = _Manager(_Cleanup(rows, subagents=["old"]))
    assert _run(manager) is True and manager.resets == ["young"]


# --- one per pass, notice, count ----------------------------------------------


def test_one_recycle_per_pass_with_notice_and_count() -> None:
    rows = [("a", 1, _session(idle=9000)), ("b", 2, _session(idle=4000))]
    cleanup = _Cleanup(rows)
    manager = _Manager(cleanup)
    assert _run(manager) is True
    assert manager.resets == ["a"]
    assert manager._pressure_recycle.recycled == 1 and cleanup.cleaned == 1
    assert manager.notices[0][0] == "a" and "memory pressure" in manager.notices[0][1]
    assert manager._pressure_recycle.episode is True


# --- runtime order ------------------------------------------------------------


def _t(key: str, pid: int, idle: float, candidate: bool = True) -> pr.Tenant:
    return pr.Tenant(key, pid, idle, candidate)


def test_single_tenant_runtimes_before_shared() -> None:
    tenants = [_t("s1", 1, 9000), _t("s2", 1, 8000), _t("solo", 2, 2000)]
    order = [t.key for t, _g in pr.attempt_order(tenants)]
    assert order == ["solo", "s1"]


def test_singles_idle_longest_first_ties_to_larger_tree() -> None:
    tenants = [_t("a", 1, 5000.2), _t("b", 2, 5000.7), _t("c", 3, 9000)]
    order = [t.key for t, _g in pr.attempt_order(tenants, {1: 10, 2: 900})]
    assert order == ["c", "b", "a"]
    assert [t.key for t, _g in pr.attempt_order(tenants, {1: 900, 2: 10})] == ["c", "a", "b"]


def test_shared_runtime_needs_every_tenant_a_candidate() -> None:
    tenants = [_t("s1", 1, 9000), _t("s2", 1, 100, candidate=False)]
    assert pr.attempt_order(tenants) == []


def test_shared_runtime_offers_its_idle_longest_session() -> None:
    tenants = [_t("s1", 1, 4000), _t("s2", 1, 9000), _t("s3", 1, 6000)]
    ((first, group),) = pr.attempt_order(tenants)
    assert first.key == "s2" and len(group) == 3


def test_shared_runtimes_ordered_by_most_recent_tenant() -> None:
    tenants = [_t("a1", 1, 9000), _t("a2", 1, 2000), _t("b1", 2, 5000), _t("b2", 2, 4000)]
    assert [t.key for t, _g in pr.attempt_order(tenants)] == ["b1", "a1"]


def test_shared_runtime_drains_one_per_pass() -> None:
    rows = [("s1", 7, _session(idle=4000)), ("s2", 7, _session(idle=9000))]
    cleanup = _Cleanup(rows)
    manager = _Manager(cleanup)
    assert _run(manager) is True and manager.resets == ["s2"]
    cleanup.rows = [r for r in rows if r[0] != "s2"]
    assert _run(manager) is True and manager.resets == ["s2", "s1"]


def test_shared_runtime_skipped_when_any_tenant_has_subagents() -> None:
    rows = [("s1", 7, _session(idle=4000)), ("s2", 7, _session(idle=9000))]
    manager = _Manager(_Cleanup(rows, subagents=["s1"]))
    assert _run(manager) is False and manager.resets == []


def test_worker_bound_to_open_item_is_skipped(_bound: set[str]) -> None:
    _bound.add("w")
    rows = [("w", 1, _session(idle=9000)), ("b", 2, _session(idle=4000))]
    manager = _Manager(_Cleanup(rows))
    assert _run(manager) is True and manager.resets == ["b"]


def test_shared_runtime_skipped_when_any_tenant_holds_open_item(_bound: set[str]) -> None:
    _bound.add("s1")
    rows = [("s1", 7, _session(idle=4000)), ("s2", 7, _session(idle=9000))]
    manager = _Manager(_Cleanup(rows))
    assert _run(manager) is False and manager.resets == []


@pytest.mark.parametrize("answer, want", [(True, True), (False, False), (OSError, True)])
def test_ledger_check_uses_the_worker_binding_and_fails_closed(
    _floor_monkeypatch: pytest.MonkeyPatch, answer: Any, want: bool
) -> None:
    from kiro_crew import work_ledger

    def holds(key: str) -> bool:
        assert key == "dashboard:chat-w"
        if answer is OSError:
            raise OSError("unreadable")
        return answer

    _floor_monkeypatch.setattr(work_ledger, "worker_holds_open_item", holds)
    assert _REAL_HOLDS("dashboard:chat-w") is want


def test_held_note_survives_the_reset() -> None:
    """A note held on an idle slot stays held: the reset never touches the slot."""
    import time
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session = SessionConfig()
    cfg.session.pressure_recycle = True
    cfg.session.pool_size = 0
    manager = SessionManager(cfg=cfg, provider_factory=None)
    session = MagicMock(provider=AsyncMock(), last_used=time.monotonic() - IDLE)
    session.semaphore.locked.return_value = False
    manager._sessions["dashboard:chat-n"] = session
    manager.get_pid = MagicMock(return_value=4242)
    slot = _ChatSlot("chat-n")
    note = {"content": "held", "cls": "reconcile-note"}
    slot._deferred_notes.append(note)

    assert _run(manager, armed=False) is True
    assert "dashboard:chat-n" not in manager._sessions
    assert slot._deferred_notes == [note]


def test_ties_are_measured_for_order(_measure: dict[int, int]) -> None:
    _measure.update({1: 50, 2: 5000})
    now_rows = [("a", 1, _session(idle=4000)), ("b", 2, _session(idle=4000))]
    manager = _Manager(_Cleanup(now_rows))
    assert _run(manager) is True and manager.resets == ["b"]


# --- observe: single flight ---------------------------------------------------


def test_observe_starts_one_pass_at_a_time() -> None:
    manager = _Manager(_Cleanup([]))
    manager._pressure_recycle.episode = True
    status = SimpleNamespace(decision_posture=POSTURE_CRITICAL, available_gb=1.0)

    async def go() -> None:
        pr.observe(manager, status, armed=False, stall=50.0, guard=None)
        first = manager._pressure_recycle.task
        pr.observe(manager, status, armed=False, stall=50.0, guard=None)
        assert manager._pressure_recycle.task is first
        await first

    asyncio.run(go())


# --- the guard records what its pass found ------------------------------------


@pytest.mark.parametrize("relieved", [True, False])
def test_guard_pass_records_found(monkeypatch: pytest.MonkeyPatch, relieved: bool) -> None:
    from kiro_crew import session_memory_guard as guard
    from kiro_crew import session_memory_guard_hold

    async def relieve(_low: str) -> bool:
        return relieved

    async def inputs(_manager: Any) -> Any:
        return SimpleNamespace(
            tenants={}, spawned={}, acp_ids={}, runtimes={}, protected=frozenset()
        )

    monkeypatch.setattr(guard, "guard_inputs", inputs)
    monkeypatch.setattr(session_memory_guard_hold, "publish", lambda _inputs: None)
    monkeypatch.setattr(guard, "scan_host", lambda *_a: None)
    monkeypatch.setattr(guard, "_was_low", lambda _status, _trigger: "low")
    manager = SimpleNamespace(
        _memory_guard=guard.MemoryGuardState(), memory_guard_job_relief=relieve
    )
    assert manager._memory_guard.last_found is None
    asyncio.run(guard._pass(manager, SimpleNamespace(available_gb=1.0), None, "critical"))
    assert manager._memory_guard.last_found is relieved


# --- notifier hand-off and the resource status line ---------------------------


@pytest.mark.parametrize(
    ("trigger", "psi", "share", "want"),
    [
        ("critical", 40.0, None, (True, 40.0, "guard-task")),
        (None, 3.0, None, (False, 3.0, None)),
        ("psi-cgroup", 40.0, 25.0, (True, 25.0, "guard-task")),
    ],
)
def test_notifier_hands_every_sample_over(trigger, psi, share, want) -> None:
    from kiro_crew.notifications.resource_pressure import ResourcePressureNotifier

    seen: list[tuple] = []
    fake = SimpleNamespace(
        pressure_recycle=lambda _s, armed, stall, guard: seen.append((armed, stall, guard)),
        _view_share=share,
        _psi=psi,
        _guard_pass="guard-task",
    )
    ResourcePressureNotifier._maybe_pressure_recycle(fake, SimpleNamespace(), trigger)
    assert seen == [want]


def test_resource_status_line_from_gateway_payload() -> None:
    from kiro_crew.mcp_tools import spawn

    view = {"enabled": True, "episode": True, "recycled": 3}
    lines = spawn._live_pressure_recycle_lines(lambda: {"pressure_recycle": view})
    assert lines == ["  Idle session pressure recycle: on, recycling now; 3 recycled since start"]
    assert spawn._live_pressure_recycle_lines(lambda: {}) == []
    assert spawn._live_pressure_recycle_lines(lambda: None) == []
