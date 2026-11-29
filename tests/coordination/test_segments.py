"""Segmented datasets: immutable segments, replaced group manifests and reads, on three stores.

The memory store and the command store over the simulated folder share one manual clock. The local
store is a real folder under ``tmp_path``. Each behaviour of the segmented-shared-datasets spec has
one test here, and the store-specific ones say which store they need.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hpc_core.contract.identifiers import ValidationError
from hpc_core.coordination import layout
from hpc_core.coordination.command_store import CommandFolderStore
from hpc_core.coordination.records import (
    REASON_DIGEST,
    REASON_NOT_JSON,
    SCHEMA_VERSION,
    SegmentRecord,
    Unreadable,
    encode,
)
from hpc_core.coordination.segments import (
    FileRef,
    SegmentConflict,
    SegmentedCopy,
    SegmentedMissing,
    publish_segmented_top,
    read_group_manifest,
    read_segment,
    remove_segmented_file,
    write_group_manifest,
    write_segment,
)
from hpc_core.coordination.shared import read_shared, shared_ages
from hpc_core.coordination.store import FolderStore, LocalFolderStore, StoreError
from hpc_core.testing import ManualClock, MemoryFolderStore, SimulatedFolderTransport
from hpc_core.testing.fault_store import FaultyFolderStore

ROOT = "/team"
DATASET = "workload-history"
NODE = "alice-a1"
PAYLOAD = {"rows": [{"hour": 1, "partition": "cpu"}]}


def _memory() -> MemoryFolderStore:
    return MemoryFolderStore()


@pytest.fixture(params=["memory", "local", "command"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[FolderStore]:
    if request.param == "memory":
        yield _memory()
    elif request.param == "local":
        yield LocalFolderStore(tmp_path)
    else:
        yield CommandFolderStore(SimulatedFolderTransport(MemoryFolderStore(), ROOT), ROOT)


def _publish_top(store: FolderStore) -> None:
    publish_segmented_top(store, DATASET, node_id=NODE, payload={"index": []})


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- Top manifest is a shared file -------------------------------------------------------------


def test_the_top_manifest_is_read_with_the_existing_read_and_has_an_age(store: FolderStore) -> None:
    _publish_top(store)
    result = read_shared(store, DATASET)
    assert result.payload == {"index": []}  # type: ignore[union-attr]
    assert result.collector_node_id == NODE  # type: ignore[union-attr]


def test_ages_list_the_dataset_once_and_not_its_folder(store: FolderStore) -> None:
    _publish_top(store)
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    assert set(shared_ages(store)) == {DATASET}


def test_a_top_manifest_over_48_kib_is_refused_and_the_previous_one_stays() -> None:
    memory = _memory()
    _publish_top(memory)
    before = memory.read_text(layout.shared_path(DATASET))
    with pytest.raises(ValidationError, match="48 KiB limit"):
        publish_segmented_top(memory, DATASET, node_id=NODE, payload={"pad": "x" * 60 * 1024})
    assert memory.read_text(layout.shared_path(DATASET)) == before


# --- Names are checked before any store access -------------------------------------------------


@pytest.mark.parametrize("name", ["../s", "S1", "", "x" * 60])
def test_an_unsafe_name_is_refused_before_any_store_call(name: str) -> None:
    refusing = FaultyFolderStore(_memory(), failures=[AssertionError("store touched")])
    with pytest.raises(ValidationError, match="segment name"):
        write_segment(refusing, DATASET, name, node_id=NODE, payload=PAYLOAD)
    refusing = FaultyFolderStore(_memory(), failures=[AssertionError("store touched")])
    with pytest.raises(ValidationError, match="segment name"):
        read_segment(refusing, DATASET, name)
    refusing = FaultyFolderStore(_memory(), failures=[AssertionError("store touched")])
    with pytest.raises(ValidationError, match="segment name"):
        remove_segmented_file(refusing, DATASET, name)


# --- Segments are immutable and idempotent -----------------------------------------------------


def test_the_same_text_under_the_same_name_is_a_no_op(store: FolderStore) -> None:
    first = write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    second = write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    assert first == second
    copy = read_segment(store, DATASET, "s-1-1-aaaaaaaa")
    assert isinstance(copy, SegmentedCopy) and copy.payload == PAYLOAD


def test_other_text_under_an_existing_name_conflicts_and_leaves_the_file(
    store: FolderStore,
) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    with pytest.raises(SegmentConflict):
        write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload={"rows": []})
    copy = read_segment(store, DATASET, "s-1-1-aaaaaaaa")
    assert isinstance(copy, SegmentedCopy) and copy.payload == PAYLOAD


def test_the_returned_digest_and_size_are_those_of_the_stored_text(store: FolderStore) -> None:
    ref = write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    text = encode(_segment_record(PAYLOAD))
    assert ref == FileRef("s-1-1-aaaaaaaa", _sha(text), len(text.encode("utf-8")))


def _segment_record(payload: dict[str, Any]) -> SegmentRecord:
    return SegmentRecord(SCHEMA_VERSION, DATASET, NODE, payload)


def test_two_concurrent_creators_leave_one_whole_file_on_a_real_folder(tmp_path: Path) -> None:
    local = LocalFolderStore(tmp_path)
    local.make_dirs(layout.segmented_dir(DATASET))
    barrier = threading.Barrier(8)
    outcomes: list[str] = []

    def creator(index: int) -> None:
        barrier.wait()
        try:
            write_segment(local, DATASET, "s-2-2-bbbbbbbb", node_id=NODE, payload={"n": index})
            outcomes.append("written")
        except SegmentConflict:
            outcomes.append("conflict")

    threads = [threading.Thread(target=creator, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("written") == 1 and outcomes.count("conflict") == 7
    copy = read_segment(local, DATASET, "s-2-2-bbbbbbbb")
    assert isinstance(copy, SegmentedCopy)
    assert isinstance(copy.payload["n"], int)


def test_the_folder_keeps_no_temporary_file_after_a_segment_write(tmp_path: Path) -> None:
    local = LocalFolderStore(tmp_path)
    write_segment(local, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    names = sorted(path.name for path in layout_dir(tmp_path).iterdir())
    assert names == ["s-1-1-aaaaaaaa.txt"]


def layout_dir(root: Path) -> Path:
    return root / layout.segmented_dir(DATASET)


# --- Group manifests are replaced whole --------------------------------------------------------


def test_a_group_manifest_keeps_the_order_its_writer_gave(store: FolderStore) -> None:
    write_group_manifest(
        store, DATASET, "g-202601", node_id=NODE, payload={"entries": ["b", "a", "c"]}
    )
    copy = read_group_manifest(store, DATASET, "g-202601")
    assert isinstance(copy, SegmentedCopy)
    assert copy.payload == {"entries": ["b", "a", "c"]}


def test_a_group_manifest_is_replaced_by_the_next_write(store: FolderStore) -> None:
    write_group_manifest(store, DATASET, "g-202601", node_id=NODE, payload={"entries": ["a"]})
    write_group_manifest(store, DATASET, "g-202601", node_id=NODE, payload={"entries": ["a", "b"]})
    copy = read_group_manifest(store, DATASET, "g-202601")
    assert isinstance(copy, SegmentedCopy) and copy.payload == {"entries": ["a", "b"]}


def test_a_writer_that_stops_before_the_rename_leaves_the_previous_manifest() -> None:
    memory = _memory()
    write_group_manifest(memory, DATASET, "g-202601", node_id=NODE, payload={"entries": ["a"]})
    # The wrapper counts its own writes from one: the temporary write is the first, the rename the
    # second. Failing the rename models a writer that stopped after creating the temporary file.
    faulty = FaultyFolderStore(memory, fail_on_write=2)
    with pytest.raises(StoreError):
        write_group_manifest(faulty, DATASET, "g-202601", node_id=NODE, payload={"entries": ["z"]})
    copy = read_group_manifest(memory, DATASET, "g-202601")
    assert isinstance(copy, SegmentedCopy) and copy.payload == {"entries": ["a"]}


def test_a_half_written_temporary_name_is_never_read(store: FolderStore) -> None:
    write_group_manifest(store, DATASET, "g-202601", node_id=NODE, payload={"entries": ["a"]})
    folder = layout.segmented_dir(DATASET)
    store.write_text(f"{folder}/{layout.temp_name('deadbeefdeadbeef')}", '{"schema_ver')
    copy = read_group_manifest(store, DATASET, "g-202601")
    assert isinstance(copy, SegmentedCopy) and copy.payload == {"entries": ["a"]}
    assert all(not item.name.startswith(".") for item in store.list_dir(folder).entries)


# --- Reads: missing, unreadable, unreachable ---------------------------------------------------


def test_a_missing_segment_is_reported_as_missing(store: FolderStore) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    remove_segmented_file(store, DATASET, "s-1-1-aaaaaaaa")
    assert read_segment(store, DATASET, "s-1-1-aaaaaaaa") == SegmentedMissing(
        DATASET, "s-1-1-aaaaaaaa"
    )


def test_a_name_in_an_empty_dataset_is_missing_not_unreadable(store: FolderStore) -> None:
    assert read_segment(store, DATASET, "s-9-9-cccccccc") == SegmentedMissing(
        DATASET, "s-9-9-cccccccc"
    )


def test_a_corrupt_segment_is_unreadable_and_others_are_unaffected(store: FolderStore) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    write_segment(store, DATASET, "s-2-2-bbbbbbbb", node_id=NODE, payload=PAYLOAD)
    store.write_text(layout.segment_path(DATASET, "s-1-1-aaaaaaaa"), "not json\n")
    assert read_segment(store, DATASET, "s-1-1-aaaaaaaa") == Unreadable(REASON_NOT_JSON)
    assert isinstance(read_segment(store, DATASET, "s-2-2-bbbbbbbb"), SegmentedCopy)


def test_a_transport_failure_is_a_store_error_and_not_a_missing_file() -> None:
    memory = _memory()
    write_segment(memory, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    broken = FaultyFolderStore(
        memory, failures=[StoreError("login node unreachable", kind="unreachable")]
    )
    with pytest.raises(StoreError) as caught:
        read_segment(broken, DATASET, "s-1-1-aaaaaaaa")
    assert caught.value.kind == "unreachable"


def test_a_read_writes_nothing(store: FolderStore) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    before = store.list_dir(layout.segmented_dir(DATASET), hidden=True).entries
    read_segment(store, DATASET, "s-1-1-aaaaaaaa")
    read_segment(store, DATASET, "s-9-9-cccccccc")
    assert store.list_dir(layout.segmented_dir(DATASET), hidden=True).entries == before


def test_the_age_is_the_folder_time_minus_the_file_time() -> None:
    clock = ManualClock()
    memory = MemoryFolderStore(clock=clock)
    memory.make_dirs(layout.segmented_dir(DATASET))
    write_segment(memory, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    clock.advance(90)
    copy = read_segment(memory, DATASET, "s-1-1-aaaaaaaa")
    assert isinstance(copy, SegmentedCopy) and copy.age_seconds == 90


# --- Digest checks -----------------------------------------------------------------------------


def test_a_read_with_the_returned_digest_returns_the_payload(store: FolderStore) -> None:
    ref = write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    copy = read_segment(store, DATASET, "s-1-1-aaaaaaaa", sha256=ref.sha256, size=ref.size)
    assert isinstance(copy, SegmentedCopy) and copy.payload == PAYLOAD


def test_a_read_with_another_digest_returns_no_payload(store: FolderStore) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    result = read_segment(store, DATASET, "s-1-1-aaaaaaaa", sha256="0" * 64)
    assert result == Unreadable(REASON_DIGEST)


def test_a_read_with_another_size_is_refused_with_the_digest_reason(store: FolderStore) -> None:
    ref = write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    assert read_segment(store, DATASET, "s-1-1-aaaaaaaa", size=ref.size + 1) == Unreadable(
        REASON_DIGEST
    )


def test_a_group_manifest_digest_is_checked_the_same_way(store: FolderStore) -> None:
    ref = write_group_manifest(store, DATASET, "g-202601", node_id=NODE, payload={"entries": []})
    ok = read_group_manifest(store, DATASET, "g-202601", sha256=ref.sha256)
    assert isinstance(ok, SegmentedCopy)
    assert read_group_manifest(store, DATASET, "g-202601", sha256="f" * 64) == Unreadable(
        REASON_DIGEST
    )


# --- Size limit --------------------------------------------------------------------------------


def _padded(size_bytes: int) -> dict[str, str]:
    """A payload whose segment text is exactly ``size_bytes`` long."""
    base = len(encode(_segment_record({"pad": ""})).encode("utf-8"))
    return {"pad": "x" * (size_bytes - base)}


def test_a_segment_of_60_kib_is_refused_and_nothing_is_written() -> None:
    memory = _memory()
    memory.make_dirs(layout.segmented_dir(DATASET))
    with pytest.raises(ValidationError, match="48 KiB limit"):
        write_segment(memory, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=_padded(60 * 1024))
    assert memory.list_dir(layout.segmented_dir(DATASET)).entries == ()


def test_a_group_manifest_of_60_kib_is_refused_and_the_old_one_stays() -> None:
    memory = _memory()
    write_group_manifest(memory, DATASET, "g-202601", node_id=NODE, payload={"entries": ["a"]})
    with pytest.raises(ValidationError, match="48 KiB limit"):
        write_group_manifest(memory, DATASET, "g-202601", node_id=NODE, payload=_padded(60 * 1024))
    copy = read_group_manifest(memory, DATASET, "g-202601")
    assert isinstance(copy, SegmentedCopy) and copy.payload == {"entries": ["a"]}


def test_a_segment_of_exactly_48_kib_goes_through_the_command_store_unchanged() -> None:
    command = CommandFolderStore(SimulatedFolderTransport(MemoryFolderStore(), ROOT), ROOT)
    payload = _padded(layout.SEGMENT_LIMIT)
    ref = write_segment(command, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=payload)
    assert ref.size == layout.SEGMENT_LIMIT
    copy = read_segment(command, DATASET, "s-1-1-aaaaaaaa", sha256=ref.sha256)
    assert isinstance(copy, SegmentedCopy) and copy.payload == payload


def test_the_limit_error_names_the_48_kib_limit_and_not_the_one_mib_limit() -> None:
    memory = _memory()
    memory.make_dirs(layout.segmented_dir(DATASET))
    with pytest.raises(ValidationError) as caught:
        write_segment(memory, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=_padded(49153))
    assert "48 KiB" in str(caught.value)


# --- Removal -----------------------------------------------------------------------------------


def test_removing_a_segment_leaves_the_other_files_unchanged(store: FolderStore) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    write_segment(store, DATASET, "s-2-2-bbbbbbbb", node_id=NODE, payload=PAYLOAD)
    remove_segmented_file(store, DATASET, "s-1-1-aaaaaaaa")
    assert read_segment(store, DATASET, "s-1-1-aaaaaaaa") == SegmentedMissing(
        DATASET, "s-1-1-aaaaaaaa"
    )
    assert isinstance(read_segment(store, DATASET, "s-2-2-bbbbbbbb"), SegmentedCopy)


def test_removing_a_missing_name_succeeds(store: FolderStore) -> None:
    remove_segmented_file(store, DATASET, "s-9-9-cccccccc")
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    remove_segmented_file(store, DATASET, "s-9-9-cccccccc")
    assert isinstance(read_segment(store, DATASET, "s-1-1-aaaaaaaa"), SegmentedCopy)


def test_removal_does_not_touch_the_top_manifest_or_another_dataset(store: FolderStore) -> None:
    _publish_top(store)
    publish_segmented_top(store, "queue-history", node_id=NODE, payload={"index": []})
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    remove_segmented_file(store, DATASET, "s-1-1-aaaaaaaa")
    assert read_shared(store, DATASET).payload == {"index": []}  # type: ignore[union-attr]
    assert read_shared(store, "queue-history").payload == {"index": []}  # type: ignore[union-attr]


def test_the_json_of_a_written_segment_is_canonical_one_line(store: FolderStore) -> None:
    write_segment(store, DATASET, "s-1-1-aaaaaaaa", node_id=NODE, payload=PAYLOAD)
    text = store.read_text(layout.segment_path(DATASET, "s-1-1-aaaaaaaa"))
    assert text.endswith("\n") and text.count("\n") == 1
    assert json.loads(text)["dataset"] == DATASET
