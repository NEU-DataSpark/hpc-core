"""The capability classifier: every class, wrapper cases, look-alike forms, malformed input, and
the rule that ``classify`` never raises."""

from __future__ import annotations

import random

import pytest

from hpc_core.contract import sacct, sinfo, squeue, sstat
from hpc_core.scopes import SCOPE_CLASSES, CommandClass, Scope, allows, classify
from hpc_core.slurm import commands

CHDIR = "/team/area/runs/smoke"
FOLDER = "/team/shared"
FILE_A = "/team/shared/tasks/a.offer.json"
FILE_B = "/team/shared/tasks/b.offer.json"
LISTING_FORMAT = "%f\\t%T@\\t%s\\n"
NAME_FORMAT = "%f\\n"


def _store_find_list(folder: str = FOLDER) -> tuple[str, ...]:
    return (
        "env",
        "LC_ALL=C",
        "find",
        folder,
        "-maxdepth",
        "1",
        "-type",
        "f",
        "-printf",
        LISTING_FORMAT,
    )


def _submit(**changes: object) -> tuple[str, ...]:
    fields: dict[str, object] = {
        "task_id": "smoke",
        "chdir": CHDIR,
        "partition": "cpu",
        "cpus": 2,
        "gpus": 0,
        "time_limit_minutes": 15,
    }
    fields.update(changes)
    return commands.sbatch_submit(**fields)  # type: ignore[arg-type]


# -- read ---------------------------------------------------------------------------------------

READS: list[tuple[str, ...]] = [
    ("squeue", "--noheader", "--user=alice"),
    ("sacct", "-n", "-P", "-X", "--user=alice"),
    ("sinfo", "--noheader", "--format=%P|%C"),
    ("sstat", "-n", "-P", "-a", "--jobs=123"),
    ("du", "--block-size=1", "--all", "--", FOLDER),
    ("df", "-P", "-B1", "--", FOLDER),
    ("ls", "-l", "--time-style=+%s", "--", FOLDER),
    ("cat", "--", FILE_A),
    ("realpath", "-e", "--", FOLDER),
    ("date", "+%s.%N"),
    ("env", "LC_ALL=C", "cat", "--", FILE_A),
    ("env", "TZ=UTC", "squeue", "--noheader", "--user=alice"),
    ("timeout", "--kill-after=5", "10s", "du", "--null", "--", FOLDER),
    ("timeout", "--kill-after=5", "1e+06s", "du", "--", FOLDER),
    ("env", "LC_ALL=C", "timeout", "--kill-after=5", "10s", "ls", "--", FOLDER),
    ("cat", "--version"),
    ("dd", "--version"),
    ("grep", "--version"),
    ("find", "--version"),
    ("date", "--utc"),
]


@pytest.mark.parametrize("argv", READS, ids=lambda argv: " ".join(argv)[:70])
def test_reads_are_read(argv: tuple[str, ...]) -> None:
    assert classify(argv) is CommandClass.READ


def test_store_listing_and_bulk_read_forms_are_read() -> None:
    assert classify(_store_find_list()) is CommandClass.READ
    assert (
        classify(
            (
                "env",
                "LC_ALL=C",
                "find",
                FOLDER,
                "-mindepth",
                "1",
                "-maxdepth",
                "1",
                "-type",
                "d",
                "-printf",
                NAME_FORMAT,
            )
        )
        is CommandClass.READ
    )
    assert (
        classify(
            (
                "env",
                "LC_ALL=C",
                "find",
                FOLDER,
                "-maxdepth",
                "1",
                "-type",
                "f",
                "-exec",
                "grep",
                "-a",
                "-H",
                "",
                "{}",
                "+",
            )
        )
        is CommandClass.READ
    )
    assert (
        classify(("env", "LC_ALL=C", "find", FILE_A, "-maxdepth", "0", "-printf", LISTING_FORMAT))
        is CommandClass.READ
    )


def test_slurm_builders_of_the_read_set_are_read() -> None:
    profile = squeue.CONSOLE_MONITOR
    assert classify(commands.squeue_queue(profile, "alice")) is CommandClass.READ
    assert classify(commands.sacct_finished(sacct.CONSOLE_MONITOR, "alice", 2)) is CommandClass.READ
    assert classify(commands.sacct_job(sacct.CONSOLE_MONITOR, "123")) is CommandClass.READ
    assert classify(commands.sinfo_capacity(sinfo.CAPACITY)) is CommandClass.READ
    assert classify(commands.sstat_usage(sstat.DEFAULT, "123")) is CommandClass.READ
    assert classify(commands.squeue_named(profile, "alice", "smoke")) is CommandClass.READ
    assert (
        classify(commands.sacct_named(sacct.CONSOLE_MONITOR, "alice", "smoke", 2))
        is CommandClass.READ
    )
    assert classify(commands.realpath_folder(FOLDER)) is CommandClass.READ


# -- folder-write -------------------------------------------------------------------------------

FOLDER_WRITES: list[tuple[str, ...]] = [
    ("env", "LC_ALL=C", "dd", f"of={FOLDER}/.tmp-1", "status=none"),
    ("env", "LC_ALL=C", "mv", "-f", "--", f"{FOLDER}/.tmp-1", FILE_A),
    ("env", "LC_ALL=C", "mv", "-n", "--", FILE_A, FILE_B),
    ("env", "LC_ALL=C", "ln", "--", f"{FOLDER}/.tmp-1", FILE_A),
    ("env", "LC_ALL=C", "rm", "-f", "--", FILE_A),
    ("rm", "-f", "--", FILE_A),
    ("mv", "-f", "--", FILE_A, FILE_B),
    ("mkdir", "-p", "--", f"{FOLDER}/tasks"),
    ("env", "LC_ALL=C", "rm", "-r", "-f", "--", f"{FOLDER}/old"),
    ("env", "LC_ALL=C", "mkdir", "-p", "--", f"{FOLDER}/tasks"),
]


@pytest.mark.parametrize("argv", FOLDER_WRITES, ids=lambda argv: " ".join(argv)[:70])
def test_store_write_forms_are_folder_write(argv: tuple[str, ...]) -> None:
    assert classify(argv) is CommandClass.FOLDER_WRITE


def test_wrapper_around_a_write_takes_the_class_of_the_write() -> None:
    assert classify(("timeout", "5s", "rm", "-f", "--", FILE_A)) is CommandClass.FOLDER_WRITE
    assert (
        classify(("env", "LC_ALL=C", "timeout", "5s", "mv", "-f", "--", FILE_A, FILE_B))
        is CommandClass.FOLDER_WRITE
    )


# -- submit -------------------------------------------------------------------------------------


def test_team_task_submission_is_submit() -> None:
    assert classify(_submit()) is CommandClass.SUBMIT
    assert classify(_submit(gpus=2)) is CommandClass.SUBMIT
    assert classify(_submit(gpus=1, accelerator="a100")) is CommandClass.SUBMIT


def test_cancel_is_unknown() -> None:
    assert classify(("scancel", "123")) is CommandClass.UNKNOWN


# -- look-alikes and refusals -------------------------------------------------------------------

LOOK_ALIKES: list[tuple[str, ...]] = [
    # find with delete or any exec other than the store's grep
    ("env", "LC_ALL=C", "find", FOLDER, "-maxdepth", "1", "-type", "f", "-delete"),
    ("env", "LC_ALL=C", "find", FOLDER, "-maxdepth", "1", "-type", "f", "-exec", "rm", "{}", "+"),
    (
        "env",
        "LC_ALL=C",
        "find",
        FOLDER,
        "-maxdepth",
        "1",
        "-type",
        "f",
        "-exec",
        "grep",
        "-a",
        "-H",
        "x",
        "{}",
        "+",
    ),
    ("find", FOLDER, "-maxdepth", "1", "-type", "f", "-printf", LISTING_FORMAT, "-delete"),
    ("find", "relative", "-maxdepth", "1", "-type", "f", "-printf", LISTING_FORMAT),
    # env with another variable, or no variable
    ("env", "FOO=1", "ls", "--", FOLDER),
    ("env", "LC_ALL=C", "FOO=1", "ls", "--", FOLDER),
    ("env", "ls", "--", FOLDER),
    ("env", "LC_ALL=C"),
    # timeout with a malformed option or no duration
    ("timeout", "--signal=KILL", "5s", "rm", "-f", "--", FILE_A),
    ("timeout", "rm", "-f", "--", FILE_A),
    ("timeout", "5s"),
    # a folder write with an extra or missing option
    ("env", "LC_ALL=C", "mv", "-f", "-n", "--", FILE_A, FILE_B),
    ("env", "LC_ALL=C", "mv", "-x", "--", FILE_A, FILE_B),
    ("env", "LC_ALL=C", "mv", "-f", "--", FILE_A, FILE_B, FILE_A),
    ("env", "LC_ALL=C", "mv", "-f", FILE_A, FILE_B),
    ("env", "LC_ALL=C", "rm", "-rf", "--", FILE_A),
    ("env", "LC_ALL=C", "rm", "-f", "--", "relative.txt"),
    ("env", "LC_ALL=C", "ln", "-s", "--", FILE_A, FILE_B),
    ("env", "LC_ALL=C", "dd", "of=relative", "status=none"),
    ("env", "LC_ALL=C", "dd", f"of={FILE_A}"),
    ("env", "LC_ALL=C", "mkdir", "--", FOLDER),
    # sbatch in any other shape
    (
        "sbatch",
        "--export=NONE",
        "--parsable",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--time=15",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=other",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--time=15",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--time=15",
        "--wrap=rm -rf /",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=0",
        "--time=15",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=02",
        "--time=15",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--gpus=0",
        "--time=15",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--time=15",
        "--time=16",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--gpus=a100:1:extra",
        "--time=15",
    ),
    (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--time=15",
        "--gpus=2",
    ),
    ("env", "TZ=UTC", "sbatch", "--parsable"),
    ("sbatch",),
    # the store's programs are not read outside their forms, and a shell is never read
    ("sh", "-c", "ls"),
    ("bash", "-c", "rm -rf /"),
    ("kill", "123"),
    # date can set the clock
    ("date", "-s", "2020-01-01"),
    ("date", "--set=2020-01-01"),
]


@pytest.mark.parametrize("argv", LOOK_ALIKES, ids=lambda argv: " ".join(argv)[:70])
def test_look_alikes_are_unknown(argv: tuple[str, ...]) -> None:
    assert classify(argv) is CommandClass.UNKNOWN


MALFORMED: list[object] = [
    None,
    "ls",
    [],
    (),
    ["ls", None],
    ["ls", 3],
    ["ls", "a\x00b"],
    [b"ls"],
    {"ls": 1},
    ("timeout",),
    ("env",),
]


@pytest.mark.parametrize("argv", MALFORMED, ids=repr)
def test_malformed_input_is_unknown(argv: object) -> None:
    assert classify(argv) is CommandClass.UNKNOWN


def test_classify_never_raises_on_random_lists() -> None:
    rng = random.Random(7)
    words = [
        "env",
        "timeout",
        "LC_ALL=C",
        "TZ=UTC",
        "ls",
        "find",
        "rm",
        "mv",
        "-f",
        "--",
        "/x",
        "5s",
        "",
        "\x00",
        "sbatch",
        "--time=3",
        "dd",
        "of=/x",
        "status=none",
        "-exec",
        "{}",
    ]
    for _ in range(3000):
        argv = [rng.choice(words) for _ in range(rng.randint(0, 9))]
        assert classify(argv) in set(CommandClass)


# -- scopes -------------------------------------------------------------------------------------


def test_console_scope_reads_and_writes_but_never_submits() -> None:
    assert SCOPE_CLASSES[Scope.CONSOLE] == frozenset({CommandClass.READ, CommandClass.FOLDER_WRITE})
    assert allows("console", "read")
    assert allows("console", "folder-write")
    assert not allows("console", "submit")


def test_profile_scope_adds_submit() -> None:
    assert allows("profile", "read")
    assert allows("profile", "folder-write")
    assert allows("profile", "submit")


@pytest.mark.parametrize("scope", ["console", "profile", "other", "", None])
def test_unknown_is_never_allowed(scope: object) -> None:
    assert not allows(scope, "unknown")
    assert not allows(scope, "not-a-class")


def test_class_names_are_the_four_specified_strings() -> None:
    assert [item.value for item in CommandClass] == ["read", "folder-write", "submit", "unknown"]
