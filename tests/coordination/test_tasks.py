"""Team tasks: offer, withdraw and listing on the memory store, with a fake clock."""

from __future__ import annotations

from typing import Any

import pytest

from hpc_core.contract.identifiers import ValidationError
from hpc_core.coordination import layout
from hpc_core.coordination.records import TaskClaim, TaskOffer, TaskState, encode
from hpc_core.coordination.registry import NodeIdentity, NodeSession
from hpc_core.coordination.store import NotFound
from hpc_core.coordination.tasks import (
    DEFAULT_EXPIRY_SECONDS,
    UNFINISHED_LIMIT,
    TaskRefused,
    claim,
    cleanup,
    list_tasks,
    offer,
    release_stale_claim,
    withdraw,
    write_state,
)
from hpc_core.testing import ManualClock, MemoryFolderStore

ALICE = "alice-console-a1"
BOB = "bob-console-b1"
WHEN = "2026-11-28T10:00:00Z"
LATER = "2026-11-29T10:00:00Z"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def folder(clock: ManualClock) -> MemoryFolderStore:
    return MemoryFolderStore(clock=clock)


def _offer(folder: MemoryFolderStore, **changes: Any) -> TaskOffer:
    fields: dict[str, Any] = {
        "task_id": "smoke",
        "owner_node_id": ALICE,
        "owner_profile_id": "alice",
        "name": "smoke test",
        "workdir": "runs/smoke",
        "argv": ["python", "-c", "print(1)"],
        "partition": "cpu",
        "cpus": 1,
        "gpus": 0,
        "time_limit_minutes": 10,
    }
    fields.update(changes)
    return offer(folder, **fields)


def _raw_offer(task_id: str, owner: str = ALICE, schema_version: int = 1) -> TaskOffer:
    """An offer written straight into the folder, for setup: offering is tested above."""
    return TaskOffer(
        schema_version, task_id, owner, owner.split("-", 1)[0], "t", WHEN, LATER,
        "runs/x", ("true",), "cpu", 1, 0, 10,
    )  # fmt: skip


def _claim_by(folder: MemoryFolderStore, task_id: str, node_id: str) -> None:
    """Write a claim directly: claiming itself is task 1.4."""
    record = TaskClaim(1, task_id, node_id, node_id.split("-", 1)[0], WHEN)
    folder.create_exclusive(layout.claim_path(task_id), encode(record))


def test_a_valid_offer_is_written_with_its_fields_and_the_default_expiry(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    record = _offer(folder)
    assert record.argv == ("python", "-c", "print(1)")
    assert record.workdir == "runs/smoke"
    listing = list_tasks(folder)
    assert [entry.offer.task_id for entry in listing.entries] == ["smoke"]
    entry = listing.entries[0]
    assert (entry.state, entry.claimer_node_id, entry.expired) == ("waiting", None, False)
    assert entry.offer.expires_at != entry.offer.created_at
    clock.advance(DEFAULT_EXPIRY_SECONDS + 1)
    assert list_tasks(folder).entries[0].expired is True


def test_the_tasks_folder_is_created_by_the_first_offer_only(folder: MemoryFolderStore) -> None:
    from hpc_core.coordination.registry import init_layout

    init_layout(folder, "team")
    assert "tasks" not in folder.list_subdirs("_cluster")
    assert list_tasks(folder).entries == ()
    _offer(folder)
    assert "tasks" in folder.list_subdirs("_cluster")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"argv": "python -c 'print(1)'"}, "not one shell string"),
        ({"argv": []}, "at least one argument"),
        ({"argv": ["python", 3]}, "must be text"),
        ({"workdir": "/etc"}, "working folder"),
        ({"workdir": "runs/../../x"}, "working folder"),
        ({"workdir": "_cluster/leases"}, "working folder"),
        ({"task_id": "a.b"}, "task id"),
        ({"cpus": 0}, "CPU count"),
        ({"partition": "bad partition"}, "partition"),
    ],
)
def test_an_offer_outside_the_rules_is_refused_and_writes_nothing(
    folder: MemoryFolderStore, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _offer(folder, **changes)
    assert list_tasks(folder).entries == ()


def test_an_offer_with_a_bad_expiry_is_refused(folder: MemoryFolderStore) -> None:
    with pytest.raises(ValidationError, match="expiry"):
        _offer(folder, expires_in_seconds=0)
    with pytest.raises(ValidationError, match="expiry"):
        _offer(folder, expires_in_seconds=8 * 24 * 3600)


def test_a_task_id_already_in_use_is_refused_even_after_a_withdrawal(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder)
    with pytest.raises(TaskRefused) as refused:
        _offer(folder)
    assert refused.value.reason == "exists"
    withdraw(folder, owner_node_id=ALICE, task_id="smoke")
    _offer(folder)  # free again once withdrawn


def test_a_leftover_claim_blocks_reuse_of_its_task_id(folder: MemoryFolderStore) -> None:
    _offer(folder)
    _claim_by(folder, "smoke", BOB)
    folder.remove(layout.offer_path("smoke"))  # an offer lost while its claim remains
    with pytest.raises(TaskRefused) as refused:
        _offer(folder)
    assert refused.value.reason == "exists"


def test_the_team_refuses_an_offer_beyond_500_unfinished_tasks(folder: MemoryFolderStore) -> None:
    folder.make_dirs(layout.tasks_dir())
    for number in range(UNFINISHED_LIMIT):
        task_id = f"task-{number:04d}"
        folder.create_exclusive(layout.offer_path(task_id), encode(_raw_offer(task_id)))
    with pytest.raises(TaskRefused) as refused:
        _offer(folder, task_id="one-more")
    assert refused.value.reason == "folder-full"
    assert "500" in str(refused.value)
    assert len(folder.list_dir(layout.tasks_dir()).entries) == UNFINISHED_LIMIT


def test_finished_tasks_do_not_count_toward_the_limit(folder: MemoryFolderStore) -> None:
    folder.make_dirs(layout.tasks_dir())
    for number in range(UNFINISHED_LIMIT):
        task_id = f"task-{number:04d}"
        folder.create_exclusive(layout.offer_path(task_id), encode(_raw_offer(task_id)))
        _claim_by(folder, task_id, BOB)
        state = TaskState(1, task_id, "completed", WHEN)
        folder.create_exclusive(layout.state_path(task_id), encode(state))
    assert _offer(folder, task_id="after-all").task_id == "after-all"


def test_withdraw_before_a_claim_removes_the_offer(folder: MemoryFolderStore) -> None:
    _offer(folder)
    withdraw(folder, owner_node_id=ALICE, task_id="smoke")
    assert list_tasks(folder).entries == ()
    with pytest.raises(TaskRefused) as missing:
        withdraw(folder, owner_node_id=ALICE, task_id="smoke")
    assert missing.value.reason == "missing"


def test_withdraw_after_a_claim_is_refused_and_changes_nothing(folder: MemoryFolderStore) -> None:
    _offer(folder)
    _claim_by(folder, "smoke", BOB)
    with pytest.raises(TaskRefused) as refused:
        withdraw(folder, owner_node_id=ALICE, task_id="smoke")
    assert refused.value.reason == "claimed"
    entry = list_tasks(folder).entries[0]
    assert entry.claimer_node_id == BOB and entry.state == "claimed"


def test_a_non_owner_cannot_withdraw(folder: MemoryFolderStore) -> None:
    _offer(folder)
    with pytest.raises(TaskRefused) as refused:
        withdraw(folder, owner_node_id=BOB, task_id="smoke")
    assert refused.value.reason == "not-owner"
    assert len(list_tasks(folder).entries) == 1


def test_the_listing_is_ordered_by_creation_then_id(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _offer(folder, task_id="beta")
    _offer(folder, task_id="alpha")
    clock.advance(5)
    _offer(folder, task_id="gamma")
    assert [entry.offer.task_id for entry in list_tasks(folder).entries] == [
        "alpha",
        "beta",
        "gamma",
    ]


def test_a_claimed_entry_names_its_claimer_and_an_unclaimed_one_is_waiting(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder, task_id="free")
    _offer(folder, task_id="taken")
    _claim_by(folder, "taken", BOB)
    entries = {entry.offer.task_id: entry for entry in list_tasks(folder).entries}
    assert (entries["free"].state, entries["free"].claimer_node_id) == ("waiting", None)
    assert (entries["taken"].state, entries["taken"].claimer_node_id) == ("claimed", BOB)


def test_a_mixed_folder_lists_the_valid_tasks_and_counts_the_unreadable_ones(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder, task_id="first")
    _offer(folder, task_id="second")
    folder.write_text(layout.offer_path("corrupt"), "{not json\n")
    folder.write_text(layout.offer_path("newer"), encode(_raw_offer("newer", schema_version=2)))
    listing = list_tasks(folder)
    assert [entry.offer.task_id for entry in listing.entries] == ["first", "second"]
    assert listing.unreadable == 2


def test_an_offer_whose_argument_is_a_shell_string_is_unreadable_not_listed(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder)
    folder.write_text(layout.offer_path("bad"), '{"schema_version": 1, "argv": "x"}\n')
    listing = list_tasks(folder)
    assert len(listing.entries) == 1 and listing.unreadable == 1


def test_a_missing_tasks_folder_lists_as_empty(folder: MemoryFolderStore) -> None:
    listing = list_tasks(folder)
    assert listing.entries == () and listing.unreadable == 0


def _register(folder: MemoryFolderStore, clock: ManualClock, node_id: str) -> None:
    identity = NodeIdentity(node_id, node_id.split("-", 1)[0], "console", interval_seconds=60)
    NodeSession(folder, identity, clock=clock.now).register()


def _state(folder: MemoryFolderStore, task_id: str, state: str, job_id: str | None = None) -> None:
    record = TaskState(1, task_id, state, WHEN, job_id=job_id)
    folder.write_text(layout.state_path(task_id), encode(record))


def test_a_claim_is_written_and_the_task_reads_as_claimed(folder: MemoryFolderStore) -> None:
    _offer(folder)
    record = claim(folder, "smoke", node_id=BOB, profile_id="bob")
    assert (record.claimer_node_id, record.claimer_profile_id) == (BOB, "bob")
    entry = list_tasks(folder).entries[0]
    assert (entry.state, entry.claimer_node_id) == ("claimed", BOB)


def test_a_second_claim_is_refused_and_leaves_the_first_in_place(folder: MemoryFolderStore) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    with pytest.raises(TaskRefused) as refused:
        claim(folder, "smoke", node_id="carol-console-c1", profile_id="carol")
    assert refused.value.reason == "claimed"
    assert list_tasks(folder).entries[0].claimer_node_id == BOB


def test_an_expired_offer_cannot_be_claimed(folder: MemoryFolderStore, clock: ManualClock) -> None:
    _offer(folder, expires_in_seconds=60)
    clock.advance(61)
    with pytest.raises(TaskRefused) as refused:
        claim(folder, "smoke", node_id=BOB, profile_id="bob")
    assert refused.value.reason == "expired"
    with pytest.raises(NotFound):
        folder.stat(layout.claim_path("smoke"))


def test_a_withdrawn_offer_cannot_be_claimed(folder: MemoryFolderStore) -> None:
    _offer(folder)
    withdraw(folder, owner_node_id=ALICE, task_id="smoke")
    with pytest.raises(TaskRefused) as refused:
        claim(folder, "smoke", node_id=BOB, profile_id="bob")
    assert refused.value.reason == "missing"
    with pytest.raises(NotFound):
        folder.stat(layout.claim_path("smoke"))


def test_a_claim_on_an_unknown_task_is_refused(folder: MemoryFolderStore) -> None:
    with pytest.raises(TaskRefused) as refused:
        claim(folder, "nothing", node_id=BOB, profile_id="bob")
    assert refused.value.reason == "missing"


def test_a_claimed_task_whose_claimer_is_offline_is_released_by_another_node(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _register(folder, clock, BOB)
    _register(folder, clock, "carol-console-c1")
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    clock.advance(20 * 60 + 1)  # BOB's record is offline after 20 intervals of 60 seconds
    assert release_stale_claim(folder, "smoke", node_id="carol-console-c1") is True
    assert list_tasks(folder).entries[0].state == "waiting"
    assert claim(folder, "smoke", node_id="carol-console-c1", profile_id="carol").claimer_node_id


def test_a_claim_is_not_released_while_its_claimer_is_online_or_is_the_releaser(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _register(folder, clock, BOB)
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    assert release_stale_claim(folder, "smoke", node_id="carol-console-c1") is False
    clock.advance(20 * 60 + 1)
    assert release_stale_claim(folder, "smoke", node_id=BOB) is False


@pytest.mark.parametrize("state", ["submitting", "submitted", "running", "completed", "failed"])
def test_a_claim_past_claimed_is_never_released(
    folder: MemoryFolderStore, clock: ManualClock, state: str
) -> None:
    _register(folder, clock, BOB)
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    _state(folder, "smoke", state, job_id="42" if state != "completed" else None)
    clock.advance(20 * 60 + 1)
    assert release_stale_claim(folder, "smoke", node_id="carol-console-c1") is False
    assert list_tasks(folder).entries[0].claimer_node_id == BOB


def test_a_claim_with_no_claimer_record_counts_as_offline(folder: MemoryFolderStore) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")  # BOB never registered
    assert release_stale_claim(folder, "smoke", node_id="carol-console-c1") is True


def test_an_unreadable_claim_is_counted_and_its_task_is_left_out(folder: MemoryFolderStore) -> None:
    _offer(folder)
    folder.write_text(layout.claim_path("smoke"), "{broken\n")
    listing = list_tasks(folder)
    assert listing.entries == () and listing.unreadable == 1
    assert release_stale_claim(folder, "smoke", node_id="carol-console-c1") is False


def test_a_normal_run_writes_each_state_in_order_with_the_job_id_from_submitted_on(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    write_state(folder, "smoke", node_id=BOB, state="submitting")
    write_state(folder, "smoke", node_id=BOB, state="submitted", job_id="4242")
    write_state(folder, "smoke", node_id=BOB, state="running", job_id="4242")
    final = write_state(folder, "smoke", node_id=BOB, state="completed", job_id="4242")
    assert final.state == "completed" and final.job_id == "4242"
    entry = list_tasks(folder).entries[0]
    assert (entry.state, entry.job_id, entry.reason) == ("completed", "4242", None)


def test_a_backward_or_repeated_move_is_refused_and_the_record_is_unchanged(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    write_state(folder, "smoke", node_id=BOB, state="submitting")
    write_state(folder, "smoke", node_id=BOB, state="submitted", job_id="7")
    before = folder.read_text(layout.state_path("smoke"))
    for state in ("claimed", "submitting", "refused"):
        with pytest.raises(TaskRefused) as refused:
            write_state(folder, "smoke", node_id=BOB, state=state, reason="folder")
        assert refused.value.reason == "transition"
    assert folder.read_text(layout.state_path("smoke")) == before


def test_a_state_after_a_finished_state_is_refused(folder: MemoryFolderStore) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    write_state(folder, "smoke", node_id=BOB, state="submitting")
    write_state(folder, "smoke", node_id=BOB, state="failed", reason="exit-1")
    with pytest.raises(TaskRefused) as refused:
        write_state(folder, "smoke", node_id=BOB, state="running", job_id="9")
    assert refused.value.reason == "transition"


def test_another_node_cannot_write_the_state(folder: MemoryFolderStore) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    before = folder.read_text(layout.state_path("smoke"))
    with pytest.raises(TaskRefused) as refused:
        write_state(folder, "smoke", node_id="carol-console-c1", state="submitting")
    assert refused.value.reason == "not-claimer"
    assert folder.read_text(layout.state_path("smoke")) == before


def test_a_task_with_no_claim_takes_no_state(folder: MemoryFolderStore) -> None:
    _offer(folder)
    with pytest.raises(TaskRefused) as refused:
        write_state(folder, "smoke", node_id=BOB, state="claimed")
    assert refused.value.reason == "not-claimer"
    with pytest.raises(NotFound):
        folder.stat(layout.state_path("smoke"))


def test_a_refusal_before_submitting_carries_its_reason_and_no_job_id(
    folder: MemoryFolderStore,
) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    record = write_state(folder, "smoke", node_id=BOB, state="refused", reason="folder")
    assert (record.state, record.reason, record.job_id) == ("refused", "folder", None)
    entry = list_tasks(folder).entries[0]
    assert (entry.state, entry.reason) == ("refused", "folder")


def test_submitted_needs_the_job_id_and_refused_needs_a_reason(folder: MemoryFolderStore) -> None:
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    write_state(folder, "smoke", node_id=BOB, state="submitting")
    with pytest.raises(ValidationError, match="job id"):
        write_state(folder, "smoke", node_id=BOB, state="submitted")
    _offer(folder, task_id="other")
    claim(folder, "other", node_id=BOB, profile_id="bob")
    with pytest.raises(ValidationError, match="reason"):
        write_state(folder, "other", node_id=BOB, state="refused")


@pytest.mark.parametrize("state", ["submitting", "submitted", "running"])
def test_a_claimer_that_goes_offline_is_shown_as_unknown_only_past_claimed(
    folder: MemoryFolderStore, clock: ManualClock, state: str
) -> None:
    _register(folder, clock, BOB)
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    write_state(folder, "smoke", node_id=BOB, state="submitting")
    if state != "submitting":
        write_state(folder, "smoke", node_id=BOB, state="submitted", job_id="11")
    if state == "running":
        write_state(folder, "smoke", node_id=BOB, state="running", job_id="11")
    assert list_tasks(folder).entries[0].state == state
    clock.advance(20 * 60 + 1)
    entry = list_tasks(folder).entries[0]
    assert entry.state == "unknown" and entry.claimer_node_id == BOB


def test_an_online_claimer_keeps_its_state_and_a_claimed_task_is_not_unknown(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _register(folder, clock, BOB)
    _offer(folder)
    claim(folder, "smoke", node_id=BOB, profile_id="bob")
    clock.advance(20 * 60 + 1)  # claimer offline while only claimed
    assert list_tasks(folder).entries[0].state == "claimed"


def _finish(folder: MemoryFolderStore, task_id: str, state: str = "completed") -> None:
    _offer(folder, task_id=task_id)
    claim(folder, task_id, node_id=BOB, profile_id="bob")
    if state == "refused":
        write_state(folder, task_id, node_id=BOB, state="refused", reason="folder")
        return
    write_state(folder, task_id, node_id=BOB, state="submitting")
    write_state(folder, task_id, node_id=BOB, state="submitted", job_id="5")
    write_state(folder, task_id, node_id=BOB, state="running", job_id="5")
    write_state(folder, task_id, node_id=BOB, state=state, job_id="5")


def test_a_task_that_ended_8_days_ago_is_removed_and_one_ended_6_days_ago_is_kept(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _finish(folder, "old")
    clock.advance(2 * 24 * 3600)
    _finish(folder, "recent")
    clock.advance(6 * 24 * 3600)  # now: "old" ended 8 days ago, "recent" 6 days ago
    assert cleanup(folder) == 1
    assert [entry.offer.task_id for entry in list_tasks(folder).entries] == ["recent"]
    assert folder.list_dir(layout.tasks_dir()).entries[0].name.startswith("recent.")


def test_a_refused_task_is_retired_by_the_same_rule(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _finish(folder, "refused-one", state="refused")
    clock.advance(8 * 24 * 3600)
    assert cleanup(folder) == 1
    assert list_tasks(folder).entries == ()


def test_an_offer_expired_unclaimed_for_more_than_7_days_is_removed(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _offer(folder, task_id="lapsed")
    clock.advance(24 * 3600 + 8 * 24 * 3600)  # expired 8 days ago
    assert cleanup(folder) == 1
    assert list_tasks(folder).entries == ()


def test_an_offer_expired_only_recently_is_kept(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _offer(folder, task_id="recent-lapse")
    clock.advance(24 * 3600 + 6 * 24 * 3600)
    assert cleanup(folder) == 0
    assert len(list_tasks(folder).entries) == 1


def test_a_claimed_task_is_never_removed_by_age(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    _offer(folder, task_id="held")
    claim(folder, "held", node_id=BOB, profile_id="bob")
    clock.advance(30 * 24 * 3600)
    assert cleanup(folder) == 0
    assert list_tasks(folder).entries[0].state == "claimed"


def test_an_unreadable_record_is_kept_by_cleanup(
    folder: MemoryFolderStore, clock: ManualClock
) -> None:
    folder.make_dirs(layout.tasks_dir())
    folder.write_text(layout.offer_path("broken"), "{nope\n")
    clock.advance(30 * 24 * 3600)
    assert cleanup(folder) == 0
    assert folder.list_dir(layout.tasks_dir()).entries[0].name == "broken.offer.json"


def test_cleanup_on_a_missing_folder_removes_nothing(folder: MemoryFolderStore) -> None:
    assert cleanup(folder) == 0
