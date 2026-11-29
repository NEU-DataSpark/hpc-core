"""One scripted sequence gives the same results on the local store, the memory store and the command
store over the simulated folder. This is the consumer-facing guarantee of the store interface."""

from __future__ import annotations

from pathlib import Path

import pytest

from hpc_core.coordination.command_store import CommandFolderStore
from hpc_core.coordination.store import LocalFolderStore, StoreError
from hpc_core.testing import MemoryFolderStore, SimulatedFolderTransport
from hpc_core.testing.contract import check_store_conformance, run_store_script

ROOT = "/team"


def _command_store() -> CommandFolderStore:
    folder = MemoryFolderStore()
    return CommandFolderStore(SimulatedFolderTransport(folder, ROOT), ROOT)


def test_the_script_gives_the_same_results_on_all_three_stores(tmp_path: Path) -> None:
    local = run_store_script(LocalFolderStore(tmp_path))
    memory = run_store_script(MemoryFolderStore())
    command = run_store_script(_command_store())
    assert local == memory == command
    assert ("create-a-again", "exists") in local
    assert ("read-missing", "not-found") in local


def test_the_consumer_check_accepts_a_conforming_store(tmp_path: Path) -> None:
    check_store_conformance(LocalFolderStore(tmp_path))
    check_store_conformance(_command_store())


def test_the_memory_store_creates_exclusively_removes_and_times_by_the_fake_clock() -> None:
    from hpc_core.coordination.store import Exists, NotFound
    from hpc_core.testing import ManualClock

    clock = ManualClock()
    memory = MemoryFolderStore(clock=clock)
    memory.make_dirs("team/d")
    memory.create_exclusive("team/d/a.txt", "one")
    with pytest.raises(Exists):
        memory.create_exclusive("team/d/a.txt", "two")
    clock.advance(120)
    assert memory.list_dir("team/d").now == clock.now()
    assert memory.stat("team/d/a.txt").modified == clock.now() - 120
    memory.remove("team/d/a.txt")
    memory.remove("team/d/a.txt")  # a missing name is not an error
    with pytest.raises(NotFound):
        memory.read_text("team/d/a.txt")


def test_a_publish_stopped_on_the_third_write_leaves_the_earlier_files_intact() -> None:
    from hpc_core.coordination.segments import write_group_manifest, write_segment
    from hpc_core.testing.fault_store import FaultyFolderStore

    memory = MemoryFolderStore()
    memory.make_dirs("_cluster/shared/workload-history.d")
    faulty = FaultyFolderStore(memory, fail_on_write=3)
    write_segment(faulty, "workload-history", "s-1-1-aaaaaaaa", node_id="alice-a1", payload={})
    write_segment(faulty, "workload-history", "s-2-2-bbbbbbbb", node_id="alice-a1", payload={})
    with pytest.raises(StoreError):
        write_group_manifest(
            faulty, "workload-history", "g-202601", node_id="alice-a1", payload={"entries": []}
        )
    folder = "_cluster/shared/workload-history.d"
    names = sorted(entry.name for entry in memory.list_dir(folder).entries)
    assert names == ["s-1-1-aaaaaaaa.txt", "s-2-2-bbbbbbbb.txt"]
    assert memory.read_text(f"{folder}/s-1-1-aaaaaaaa.txt").endswith("\n")
