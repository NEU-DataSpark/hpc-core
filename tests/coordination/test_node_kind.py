"""The ``collector`` node kind: its record, its writer and its election."""

from __future__ import annotations

import json

import pytest

from hpc_core.contract.identifiers import ValidationError
from hpc_core.coordination import layout
from hpc_core.coordination.limits import usage
from hpc_core.coordination.records import KIND_COLLECTOR, KINDS, decode_node
from hpc_core.coordination.registry import (
    OUTCOME_BEAT,
    OUTCOME_REGISTERED,
    NodeIdentity,
    NodeSession,
    collector_identity,
    discover,
    init_layout,
)
from hpc_core.coordination.shared import elect_collector
from hpc_core.coordination.store import NotFound
from hpc_core.testing import ManualClock, MemoryFolderStore

INTERVAL = 60


def _world() -> tuple[MemoryFolderStore, ManualClock]:
    clock = ManualClock()
    store = MemoryFolderStore(clock=clock)
    init_layout(store, "team")
    return store, clock


def _collector(
    store: MemoryFolderStore, clock: ManualClock, node: str = "collector-a"
) -> NodeSession:
    session = NodeSession(
        store, collector_identity(node, machine="m1", interval_seconds=INTERVAL), clock=clock.now
    )
    assert session.register().outcome == OUTCOME_REGISTERED
    return session


def _console(store: MemoryFolderStore, clock: ManualClock, node: str, *, mark: bool) -> NodeSession:
    identity = NodeIdentity(
        node, "alice", "console", interval_seconds=INTERVAL, shared_collector=mark
    )
    session = NodeSession(store, identity, clock=clock.now)
    assert session.register().outcome == OUTCOME_REGISTERED
    return session


def test_collector_is_a_known_kind() -> None:
    assert KIND_COLLECTOR == "collector"
    assert KIND_COLLECTOR in KINDS


def test_the_collector_record_holds_its_facts_and_no_quota_pin_or_lease() -> None:
    store, clock = _world()
    _collector(store, clock)
    record = decode_node(store.read_text(layout.node_path("collector-a")), "collector-a")
    assert not isinstance(record, str) and hasattr(record, "kind")
    assert record.kind == "collector"
    assert record.shared_collector is True
    assert record.machine == "m1"
    assert record.share_queue_limits == {}
    assert record.node_quota is None
    document = json.loads(store.read_text(layout.node_path("collector-a")))
    assert "node_quota" not in document and "share_queue_limits" not in document


def test_the_collector_writes_no_profile_record() -> None:
    store, clock = _world()
    _collector(store, clock)
    with pytest.raises(NotFound):
        store.read_text(layout.profile_path("collector-a"))


def test_a_collector_needs_its_mark_and_takes_no_quota() -> None:
    with pytest.raises(ValidationError):
        NodeIdentity("collector-a", "collector-a", "collector", shared_collector=False)
    with pytest.raises(ValidationError):
        NodeIdentity(
            "collector-a", "collector-a", "collector", shared_collector=True, node_quota={"h100": 1}
        )


def test_heartbeat_keeps_one_identity_and_a_restart_with_the_same_id_does_not_add_a_node() -> None:
    store, clock = _world()
    first = _collector(store, clock)
    clock.advance(INTERVAL)
    assert first.beat().outcome == OUTCOME_BEAT
    # A clean stop, then a new process with the same node id.
    assert first.leave() == "left"
    _collector(store, clock)
    nodes = discover(store).nodes
    assert [view.record.node_id for view in nodes] == ["collector-a"]


def test_a_clean_stop_removes_the_record() -> None:
    store, clock = _world()
    session = _collector(store, clock)
    assert session.leave() == "left"
    assert discover(store).nodes == ()


def test_the_election_reads_collector_records_only() -> None:
    store, clock = _world()
    # A console and a skill with smaller ids that mark themselves candidates are never elected.
    _console(store, clock, "a-console-a1", mark=True)
    _console(store, clock, "a-console-a2", mark=False)
    assert elect_collector(discover(store)) is None
    _collector(store, clock, "collector-z")
    assert elect_collector(discover(store)) == "collector-z"


def test_the_smallest_online_collector_wins_and_a_quiet_one_hands_over() -> None:
    store, clock = _world()
    first = _collector(store, clock, "collector-a")
    second = _collector(store, clock, "collector-b")
    assert elect_collector(discover(store)) == "collector-a"
    clock.advance(200)  # more than three intervals: collector-a is stale
    second.beat()
    assert elect_collector(discover(store)) == "collector-b"
    first.beat()
    assert elect_collector(discover(store)) == "collector-a"


def test_a_collector_counts_in_no_profiles_nodes_even_with_a_profile_id_as_its_own() -> None:
    store, clock = _world()
    _console(store, clock, "alice-console-a1", mark=False)
    # The collector's id equals the console node's profile id; it is still no node of that profile.
    _collector(store, clock, "alice")
    assert usage(store, "alice").nodes == 1
