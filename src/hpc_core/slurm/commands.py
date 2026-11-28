"""Fixed Slurm command templates.

The read builders return an argument tuple that starts with ``env TZ=UTC`` and runs one of
``squeue``, ``sacct``, ``sinfo`` or ``sstat``. The only values inserted are a validated account, a
validated job id, a validated task id and a bounded number of hours. Nothing else from a caller
reaches a command. ``realpath_folder`` is a read-only resolve of a folder.

Two builders write, and both serve team tasks only: ``sbatch_submit`` returns the ``sbatch``
arguments, and ``submit_script`` returns the batch script, which travels on standard input and never
in an argument. The script is ``exec`` followed by each argument quoted with ``shlex.quote``, so the
command is run as an argument list and no shell reads it. No builder here cancels, holds, releases
or requeues a job.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

from ..contract.fields import FieldProfile
from ..contract.identifiers import ValidationError, validate_account, validate_job_id

READ_ONLY_PROGRAMS: frozenset[str] = frozenset({"squeue", "sacct", "sinfo", "sstat"})
TIME_PREFIX: tuple[str, ...] = ("env", "TZ=UTC")
MAX_HOURS = 24 * 366

# The rules of a task submission. Slurm code cannot import the coordination layer (layering), so
# these repeat its rules; a test keeps them equal to ``coordination.layout``.
TASK_JOB_PREFIX = "hpcc-"
TASK_ID_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
TASK_ID_MAX_LENGTH = 48
PARTITION_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
PARTITION_MAX_LENGTH = 64
ACCELERATOR_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")
ACCELERATOR_MAX_LENGTH = 32
TASK_CPUS_MAX = 1024
TASK_GPUS_MAX = 64
TASK_MINUTES_MAX = 24 * 366 * 60


def format_arguments(profile: FieldProfile) -> tuple[str, ...]:
    """The output-format arguments that ask for exactly the profile's fields, in order."""
    tokens = [item.token for item in profile.fields]
    if profile.command in {"squeue", "sinfo"}:
        return ("-o", profile.separator.join(tokens))
    return (f"--format={','.join(tokens)}", f"--delimiter={profile.separator}")


def _hours(hours: int) -> int:
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= MAX_HOURS:
        raise ValidationError(f"hours must be a whole number from 1 to {MAX_HOURS}")
    return hours


def squeue_queue(profile: FieldProfile, account: str) -> tuple[str, ...]:
    return (
        *TIME_PREFIX,
        "squeue",
        "--noheader",
        f"--user={validate_account(account)}",
        *format_arguments(profile),
    )


def sacct_finished(profile: FieldProfile, account: str, hours: int) -> tuple[str, ...]:
    return (
        *TIME_PREFIX,
        "sacct",
        "-n",
        "-P",
        "-X",
        f"--user={validate_account(account)}",
        f"--starttime=now-{_hours(hours)}hours",
        *format_arguments(profile),
    )


def sacct_job(profile: FieldProfile, job_id: str) -> tuple[str, ...]:
    return (
        *TIME_PREFIX,
        "sacct",
        "-n",
        "-P",
        "-X",
        f"--jobs={validate_job_id(job_id)}",
        *format_arguments(profile),
    )


def sinfo_capacity(profile: FieldProfile) -> tuple[str, ...]:
    return (*TIME_PREFIX, "sinfo", "--noheader", *format_arguments(profile))


def sstat_usage(profile: FieldProfile, job_id: str) -> tuple[str, ...]:
    if profile.separator != "|":
        raise ValidationError("sstat output is always '|'-separated; use a profile with '|'")
    # sstat has no --delimiter option on Slurm 23.11; -P already separates fields with '|'.
    return (
        *TIME_PREFIX,
        "sstat",
        "-n",
        "-P",
        "-a",
        f"--jobs={validate_job_id(job_id)}",
        f"--format={','.join(item.token for item in profile.fields)}",
    )


def _name(value: object, pattern: re.Pattern[str], max_length: int, what: str) -> str:
    if not isinstance(value, str) or len(value) > max_length or pattern.fullmatch(value) is None:
        raise ValidationError(f"{what} is not a valid name")
    return value


def _task_id(value: object) -> str:
    return _name(value, TASK_ID_PATTERN, TASK_ID_MAX_LENGTH, "task id")


def _count(value: object, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{what} must be a whole number from {low} to {high}")
    return value


def _folder(value: object, what: str) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or any(character in value for character in ("\n", "\r", "\x00"))
    ):
        raise ValidationError(f"{what} must be an absolute folder path")
    return value


def sbatch_submit(
    *,
    task_id: str,
    chdir: str,
    partition: str,
    cpus: int,
    gpus: int,
    time_limit_minutes: int,
    accelerator: str | None = None,
) -> tuple[str, ...]:
    """The ``sbatch`` arguments of one team task. The script is given by ``submit_script``.

    ``--parsable`` makes the output the job id alone. ``--export=NONE`` gives the job no value
    from the submitting environment. ``--chdir`` is the resolved working folder. The job name holds
    the task id only. A task with no GPUs asks for none, and an accelerator type is given with
    its count.
    """
    arguments = [
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={_folder(chdir, 'working folder')}",
        f"--job-name={TASK_JOB_PREFIX}{_task_id(task_id)}",
        f"--partition={_name(partition, PARTITION_PATTERN, PARTITION_MAX_LENGTH, 'partition')}",
        f"--cpus-per-task={_count(cpus, 1, TASK_CPUS_MAX, 'CPU count')}",
    ]
    count = _count(gpus, 0, TASK_GPUS_MAX, "GPU count")
    if accelerator is not None:
        kind = _name(accelerator, ACCELERATOR_PATTERN, ACCELERATOR_MAX_LENGTH, "accelerator type")
        if count:
            arguments.append(f"--gpus={kind}:{count}")
    elif count:
        arguments.append(f"--gpus={count}")
    minutes = _count(time_limit_minutes, 1, TASK_MINUTES_MAX, "time limit in minutes")
    arguments.append(f"--time={minutes}")
    return tuple(arguments)


def submit_script(argv: Sequence[str]) -> str:
    """The batch script for one command: ``exec`` and each argument quoted, nothing evaluated.

    ``echo`` followed by ``a; touch x`` becomes ``exec echo 'a; touch x'``, which prints the text
    and runs nothing else. Every argument must be text without a NUL character.
    """
    if not argv:
        raise ValidationError("a command needs at least one argument")
    for item in argv:
        if not isinstance(item, str) or "\x00" in item:
            raise ValidationError("every command argument must be text without a NUL character")
    return "#!/bin/sh\nexec " + " ".join(shlex.quote(item) for item in argv) + "\n"


def squeue_named(profile: FieldProfile, account: str, task_id: str) -> tuple[str, ...]:
    """Find a task's job in the account's queue by its job name."""
    name = f"{TASK_JOB_PREFIX}{_task_id(task_id)}"
    return (
        *TIME_PREFIX,
        "squeue",
        "--noheader",
        f"--user={validate_account(account)}",
        f"--name={name}",
        *format_arguments(profile),
    )


def sacct_named(profile: FieldProfile, account: str, task_id: str, hours: int) -> tuple[str, ...]:
    """Find a task's job in the account's accounting by its job name, within the last ``hours``."""
    name = f"{TASK_JOB_PREFIX}{_task_id(task_id)}"
    return (
        *TIME_PREFIX,
        "sacct",
        "-n",
        "-P",
        "-X",
        f"--user={validate_account(account)}",
        f"--name={name}",
        f"--starttime=now-{_hours(hours)}hours",
        *format_arguments(profile),
    )


def realpath_folder(path: str) -> tuple[str, ...]:
    """Resolve a folder on the login node. Exits non-zero when it is missing; prints the target."""
    return ("realpath", "-e", "--", _folder(path, "working folder"))
