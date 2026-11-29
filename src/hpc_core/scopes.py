"""Capability classes for fixed commands, and the scopes that may run each class.

``classify`` takes one argument list and returns exactly one class: ``read`` (cannot change a file
or a job), ``folder-write`` (the command store's file writes, in their exact shape), ``submit`` (the
``sbatch`` of a team task, script on standard input) or ``unknown``. An executor runs only the first
three, and only those a token's scope allows. ``unknown`` is never allowed.

The classifier does no I/O and never raises: any input that is not a list of text, or that does
not match a shape exactly, is ``unknown``. A leading ``env`` (``LC_ALL=C`` or ``TZ=UTC`` only) or
``timeout`` wrapper is removed first, and the wrapped command decides the class, so a wrapper never
turns a write into a read.

This module is a top-level module of the package, not a layer. It may import ``slurm`` and
``coordination`` so that the shapes are the builders' own output (``sbatch_submit`` and the store's
command table), which keeps one definition of each shape.
"""

from __future__ import annotations

import re
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from .contract.identifiers import ValidationError
from .coordination.command_store import REQUIRED_COMMANDS
from .slurm.commands import READ_ONLY_PROGRAMS, sbatch_submit


class CommandClass(StrEnum):
    """The class of one argument list. The values are the names in the specification."""

    READ = "read"
    FOLDER_WRITE = "folder-write"
    SUBMIT = "submit"
    UNKNOWN = "unknown"


class Scope(StrEnum):
    """A token's scope. The console token may read and write team folder files; the profile
    token also submits team tasks."""

    CONSOLE = "console"
    PROFILE = "profile"


SCOPE_CLASSES: Final = MappingProxyType(
    {
        Scope.CONSOLE: frozenset({CommandClass.READ, CommandClass.FOLDER_WRITE}),
        Scope.PROFILE: frozenset(
            {CommandClass.READ, CommandClass.FOLDER_WRITE, CommandClass.SUBMIT}
        ),
    }
)

# Programs whose every form only reads (design D6). ``date`` is refused with a setting flag below.
READ_PROGRAMS: Final[frozenset[str]] = READ_ONLY_PROGRAMS | frozenset(
    {"du", "df", "ls", "cat", "realpath", "date"}
)
# The only settings a leading ``env`` may carry, and the only ``timeout`` option shape.
ENV_SETTINGS: Final = frozenset({"LC_ALL=C", "TZ=UTC"})
_WRAPPER_LIMIT: Final = 4
_DURATION: Final = re.compile(r"[0-9]+(\.[0-9]+)?(e[+-]?[0-9]+)?[smhd]?")
_KILL_AFTER: Final = re.compile(r"--kill-after=[0-9]+(\.[0-9]+)?(e[+-]?[0-9]+)?[smhd]?")
_DIGITS: Final = re.compile(r"[0-9]+")
_DATE_SETTING_FLAGS: Final = ("-s", "--set")
_FIND_LIST_FORMAT: Final = "%f\\t%T@\\t%s\\n"
_FIND_NAME_FORMAT: Final = "%f\\n"
_STORE_PROGRAMS: Final = frozenset(REQUIRED_COMMANDS)
_CHANGE_FLAGS: Final = ("-f", "-n")


def allows(scope: object, command_class: object) -> bool:
    """True when a token of ``scope`` may run a command of ``command_class``. An unknown scope or
    class name, and the ``unknown`` class, are never allowed. Never raises."""
    if not isinstance(scope, str) or not isinstance(command_class, str):
        return False
    try:
        scope_key = Scope(scope)
        allowed_class = CommandClass(command_class)
    except ValueError:
        return False
    return allowed_class is not CommandClass.UNKNOWN and allowed_class in SCOPE_CLASSES[scope_key]


def _words(argv: object) -> tuple[str, ...] | None:
    if not isinstance(argv, (list, tuple)) or not argv:
        return None
    if not all(isinstance(item, str) and "\x00" not in item for item in argv):
        return None
    return tuple(argv)


def _absolute(value: str) -> bool:
    return value.startswith("/") and "\n" not in value and "\r" not in value


def _strip_wrappers(words: tuple[str, ...]) -> tuple[str, ...] | None:
    """Remove leading ``env`` and ``timeout`` wrappers. ``None`` when a wrapper is malformed."""
    for _ in range(_WRAPPER_LIMIT):
        if len(words) >= 2 and words[0] == "env" and words[1] in ENV_SETTINGS:
            words = words[2:]
            continue
        if words and words[0] == "timeout":
            index = 1
            if index < len(words) and _KILL_AFTER.fullmatch(words[index]):
                index += 1
            if index >= len(words) or _DURATION.fullmatch(words[index]) is None:
                return None
            words = words[index + 1 :]
            continue
        break
    if not words or words[0] == "env" or words[0] == "timeout":
        return None
    return words


def _store_probe(words: tuple[str, ...]) -> bool:
    """The command store's version probe, ``<program> --version`` for each command it needs. It
    only prints a version, so it is read whatever the program."""
    return words[0] in _STORE_PROGRAMS and words[1:] == ("--version",)


def _read(words: tuple[str, ...]) -> bool:
    program = words[0]
    if program not in READ_PROGRAMS:
        return False
    if program == "date" and any(
        item in _DATE_SETTING_FLAGS or item.startswith("--set=") for item in words[1:]
    ):
        return False
    return True


def _find_read(words: tuple[str, ...]) -> bool:
    """The command store's listing and bulk-read forms, exact shape only."""
    if len(words) < 2 or words[0] != "find" or not _absolute(words[1]):
        return False
    rest = words[2:]
    listing = ("-maxdepth", "1", "-type", "f", "-printf", _FIND_LIST_FORMAT)
    names = ("-mindepth", "1", "-maxdepth", "1", "-type", "d", "-printf", _FIND_NAME_FORMAT)
    bulk = ("-maxdepth", "1", "-type", "f", "-exec", "grep", "-a", "-H", "", "{}", "+")
    stat = ("-maxdepth", "0", "-printf", _FIND_LIST_FORMAT)
    return rest in (listing, names, bulk, stat)


def _folder_write(words: tuple[str, ...]) -> bool:
    """The store's writing forms (``dd``, ``ln``, ``mv``, ``rm``, ``mkdir``), exact shape only."""
    program = words[0]
    if program == "dd":
        return (
            len(words) == 3
            and words[1].startswith("of=")
            and _absolute(words[1][len("of=") :])
            and words[2] == "status=none"
        )
    if program == "ln":
        return len(words) == 4 and words[1] == "--" and _absolute(words[2]) and _absolute(words[3])
    if program == "mv":
        return (
            len(words) == 5
            and words[1] in _CHANGE_FLAGS
            and words[2] == "--"
            and _absolute(words[3])
            and _absolute(words[4])
        )
    if program == "rm":
        return (
            len(words) == 4 and words[1] == "-f" and words[2] == "--" and _absolute(words[3])
        ) or (len(words) == 5 and words[1:4] == ("-r", "-f", "--") and _absolute(words[4]))
    if program == "mkdir":
        return len(words) == 4 and words[1] == "-p" and words[2] == "--" and _absolute(words[3])
    return False


def _submit(words: tuple[str, ...]) -> bool:
    """The ``sbatch`` arguments of one team task. The fields are read from the words, the builder
    rebuilds the command from them, and the result must equal the words exactly."""
    if words[0] != "sbatch" or len(words) < 8 or words[1:3] != ("--parsable", "--export=NONE"):
        return False
    chdir, job_name, partition, cpus = (
        _option(words[3], "--chdir="),
        _option(words[4], "--job-name=hpcc-"),
        _option(words[5], "--partition="),
        _option(words[6], "--cpus-per-task="),
    )
    time_limit = _option(words[-1], "--time=")
    gpu_words = words[7:-1]
    if len(gpu_words) > 1 or None in (chdir, job_name, partition, cpus, time_limit):
        return False
    accelerator: str | None = None
    gpus = 0
    if gpu_words:
        value = _option(gpu_words[0], "--gpus=")
        if value is None:
            return False
        kind, separator, count = value.rpartition(":")
        if separator:
            accelerator = kind
        else:
            count = value
        if _DIGITS.fullmatch(count) is None:
            return False
        gpus = int(count)
    if None in (cpus, time_limit) or _DIGITS.fullmatch(cpus or "") is None:
        return False
    if _DIGITS.fullmatch(time_limit or "") is None:
        return False
    try:
        rebuilt = sbatch_submit(
            task_id=job_name or "",
            chdir=chdir or "",
            partition=partition or "",
            cpus=int(cpus or 0),
            gpus=gpus,
            time_limit_minutes=int(time_limit or 0),
            accelerator=accelerator,
        )
    except (ValidationError, ValueError):
        return False
    return rebuilt == words


def _option(word: str, prefix: str) -> str | None:
    """The value of ``--name=value`` for the given prefix, or ``None`` when the word has another."""
    return word[len(prefix) :] if word.startswith(prefix) else None


def classify(argv: object) -> CommandClass:
    """The class of one argument list. Never raises; anything unexpected is ``UNKNOWN``."""
    words = _words(argv)
    if words is None:
        return CommandClass.UNKNOWN
    command = _strip_wrappers(words)
    if command is None:
        return CommandClass.UNKNOWN
    program = command[0]
    if _store_probe(command):
        return CommandClass.READ
    if program == "find":
        return CommandClass.READ if _find_read(command) else CommandClass.UNKNOWN
    if program in ("dd", "ln", "mv", "rm", "mkdir"):
        return CommandClass.FOLDER_WRITE if _folder_write(command) else CommandClass.UNKNOWN
    if program == "sbatch":
        return CommandClass.SUBMIT if _submit(command) else CommandClass.UNKNOWN
    if _read(command):
        return CommandClass.READ
    return CommandClass.UNKNOWN


__all__ = [
    "SCOPE_CLASSES",
    "CommandClass",
    "Scope",
    "allows",
    "classify",
]
