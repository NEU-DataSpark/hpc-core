"""Every command builder of the package has a class, and the class is what the classifier says.

``hpc_core.slurm.commands`` is checked builder by builder. ``hpc_core.coordination.command_store``
has no builder functions, only methods that run commands, so each public method is driven once
against a simulated folder and every argument list it sends is classified. A new public function
or method with no entry in the table fails the test and is named in the message.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable

from hpc_core.contract import sacct, sinfo, squeue, sstat
from hpc_core.coordination.command_store import CommandFolderStore
from hpc_core.scopes import CommandClass, classify
from hpc_core.slurm import commands
from hpc_core.testing import MemoryFolderStore, SimulatedFolderTransport

ROOT = "/team"
CHDIR = "/team/area/runs/smoke"

# Slurm builder -> (the call that builds it, the class of the list it builds).
SLURM_BUILDERS: dict[str, tuple[Callable[[], tuple[str, ...]], CommandClass]] = {
    "squeue_queue": (
        lambda: commands.squeue_queue(squeue.CONSOLE_MONITOR, "alice"),
        CommandClass.READ,
    ),
    "sacct_finished": (
        lambda: commands.sacct_finished(sacct.CONSOLE_MONITOR, "alice", 2),
        CommandClass.READ,
    ),
    "sacct_job": (lambda: commands.sacct_job(sacct.CONSOLE_MONITOR, "123"), CommandClass.READ),
    "sinfo_capacity": (lambda: commands.sinfo_capacity(sinfo.CAPACITY), CommandClass.READ),
    "sstat_usage": (lambda: commands.sstat_usage(sstat.DEFAULT, "123"), CommandClass.READ),
    "sbatch_submit": (
        lambda: commands.sbatch_submit(
            task_id="smoke",
            chdir=CHDIR,
            partition="cpu",
            cpus=2,
            gpus=1,
            time_limit_minutes=15,
            accelerator="a100",
        ),
        CommandClass.SUBMIT,
    ),
    "squeue_named": (
        lambda: commands.squeue_named(squeue.CONSOLE_MONITOR, "alice", "smoke"),
        CommandClass.READ,
    ),
    "sacct_named": (
        lambda: commands.sacct_named(sacct.CONSOLE_MONITOR, "alice", "smoke", 2),
        CommandClass.READ,
    ),
    "realpath_folder": (lambda: commands.realpath_folder(CHDIR), CommandClass.READ),
}

# Public functions of the module that build no argument list. ``format_arguments`` returns the
# output-format tokens, and ``submit_script`` returns the batch script text, which travels on
# standard input; the argument list it runs is the ``sbatch_submit`` argument list above.
SLURM_NOT_ARGUMENT_LISTS = frozenset({"format_arguments", "submit_script"})


def _store_scenarios() -> dict[
    str, tuple[Callable[[CommandFolderStore], object], frozenset[CommandClass]]
]:
    """Each public store method, the call that drives it, and the classes it may send."""
    read, write = CommandClass.READ, CommandClass.FOLDER_WRITE
    return {
        "now": (lambda store: store.now(), frozenset({read})),
        "read_text": (lambda store: store.read_text("a/x.txt"), frozenset({read})),
        "write_text": (lambda store: store.write_text("a/x.txt", "hi"), frozenset({read, write})),
        "create_exclusive": (
            lambda store: store.create_exclusive("a/y.txt", "hi"),
            frozenset({read, write}),
        ),
        "list_dir": (lambda store: store.list_dir("a"), frozenset({read})),
        "list_subdirs": (lambda store: store.list_subdirs("a"), frozenset({read})),
        "read_all": (lambda store: store.read_all("a"), frozenset({read})),
        "stat": (lambda store: store.stat("a/x.txt"), frozenset({read})),
        "move": (lambda store: store.move("a/x.txt", "a/z.txt"), frozenset({read, write})),
        "remove": (lambda store: store.remove("a/z.txt"), frozenset({read, write})),
        "remove_tree": (lambda store: store.remove_tree("a/sub"), frozenset({read, write})),
        "make_dirs": (lambda store: store.make_dirs("a/sub"), frozenset({read, write})),
    }


def _seeded_store() -> tuple[CommandFolderStore, SimulatedFolderTransport]:
    folder = MemoryFolderStore()
    folder.make_dirs("a")
    folder.write_text("a/x.txt", "one\n")
    folder.make_dirs("a/sub")
    transport = SimulatedFolderTransport(folder, ROOT)
    return CommandFolderStore(transport, ROOT), transport


def _public_functions(module: object) -> set[str]:
    return {
        name
        for name, value in inspect.getmembers(module, inspect.isfunction)
        if not name.startswith("_") and value.__module__ == module.__name__  # type: ignore[attr-defined]
    }


def _public_store_methods() -> set[str]:
    return {
        name
        for name, value in inspect.getmembers(CommandFolderStore, inspect.isfunction)
        if not name.startswith("_")
    }


def test_every_slurm_builder_has_a_class() -> None:
    names = _public_functions(commands)
    missing = sorted(names - set(SLURM_BUILDERS) - SLURM_NOT_ARGUMENT_LISTS)
    assert not missing, f"Slurm builders with no class in the table: {missing}"


def test_no_stale_slurm_entry() -> None:
    names = _public_functions(commands)
    stale = sorted((set(SLURM_BUILDERS) | SLURM_NOT_ARGUMENT_LISTS) - names)
    assert not stale, f"table entries with no builder: {stale}"


def test_each_slurm_builder_builds_the_class_in_the_table() -> None:
    for name, (build, expected) in SLURM_BUILDERS.items():
        argv = build()
        assert classify(argv) is expected, f"{name} builds {argv!r}"


def test_every_store_method_has_a_class() -> None:
    missing = sorted(_public_store_methods() - set(_store_scenarios()))
    assert not missing, f"command store methods with no class in the table: {missing}"


def test_every_store_command_is_classed_as_the_table_says() -> None:
    for name, (drive, allowed) in _store_scenarios().items():
        store, transport = _seeded_store()
        drive(store)
        assert transport.calls, f"{name} sent no command, so the table cannot be checked"
        for argv in transport.calls:
            cls = classify(argv)
            assert cls in allowed, f"{name} sent {argv!r}, classed {cls.value}"
