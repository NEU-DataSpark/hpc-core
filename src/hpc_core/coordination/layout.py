"""Folder and file names of the ``_cluster`` layout, identifier rules and size limits.

Every path is relative to the team's shared area and uses ``/``. A builder validates each
identifier it places in a path, so no path can reach outside ``_cluster``. Nothing here touches a
file.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from ..contract.identifiers import ValidationError

CLUSTER_FOLDER = "_cluster"
MANIFEST_NAME = "cluster.json"
SUBFOLDERS: tuple[str, ...] = ("nodes", "profiles", "leases", "inbox")
SHARED_FOLDER = "shared"
DONE_FOLDER = "done"
TEMP_PREFIX = ".tmp-"
PROBE_PREFIX = ".probe-"
RECLAIM_PREFIX = ".reclaim-"

# A letter, digit or underscore first; then letters, digits, dots, underscores or hyphens.
ID_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
ID_MAX_LENGTH = 64
ID_RULE = (
    "must start with a letter, digit or underscore, continue with letters, digits, dots, "
    "underscores or hyphens, and be at most 64 characters"
)
TYPE_PATTERN = re.compile(r"[a-z0-9._-]{1,64}")

NODE_RECORD_LIMIT = 16 * 1024
PROFILE_RECORD_LIMIT = 16 * 1024
LEASE_RECORD_LIMIT = 16 * 1024
MESSAGE_LIMIT = 64 * 1024
SHARED_RECORD_LIMIT = 1024 * 1024

LIMIT_MIN = 1
LIMIT_MAX = 1024
SLOT_MAX = LIMIT_MAX
MAX_PENDING_MESSAGES = 500
MESSAGE_TTL_SECONDS = 7 * 24 * 3600
PRUNE_AGE_SECONDS = 7 * 24 * 3600
TEMP_STALE_SECONDS = 10 * 60
# A message id is a 13-digit time, the sender and six random hex digits, joined by hyphens.
MESSAGE_ID_RANDOM_DIGITS = 6


def validate_id(value: str, what: str = "identifier") -> str:
    """Return ``value`` when it follows the identifier rule, else raise ValidationError."""
    if (
        not isinstance(value, str)
        or len(value) > ID_MAX_LENGTH
        or ID_PATTERN.fullmatch(value) is None
    ):
        raise ValidationError(f"{what} {ID_RULE}")
    return value


# A shared dataset name is 1 to 32 lower-case letters, digits or hyphens, starting with a letter.
DATASET_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,31}")
DATASET_RULE = "must be 1 to 32 lower-case letters, digits or hyphens, starting with a letter"


def validate_dataset(name: object) -> str:
    """Return the dataset name, or raise ValidationError naming the rule. No case folding."""
    if not isinstance(name, str) or DATASET_PATTERN.fullmatch(name) is None:
        raise ValidationError(f"dataset name {DATASET_RULE}")
    return name


def validate_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not LIMIT_MIN <= limit <= LIMIT_MAX:
        raise ValidationError("concurrency limit must be a whole number from 1 to 1024")
    return limit


def validate_slot(slot: int) -> int:
    if isinstance(slot, bool) or not isinstance(slot, int) or not LIMIT_MIN <= slot <= SLOT_MAX:
        raise ValidationError("slot number must be a whole number from 1 to 1024")
    return slot


# Share-queue (accelerator) limits. A type name is 1 to 32 lower-case letters, digits or hyphens
# that start with a letter or digit; an upper-case name is folded to lower case before the check.
ACCELERATOR_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
ACCELERATOR_RULE = (
    "must be 1 to 32 lower-case letters, digits or hyphens, starting with a letter or digit"
)
ACCELERATOR_MAX_TYPES = 16
SHARE_LIMIT_MIN = 0


def validate_accelerator(name: object) -> str:
    """Return the lower-case accelerator type name, or raise ValidationError naming the rule."""
    if not isinstance(name, str):
        raise ValidationError("accelerator type must be text")
    folded = name.lower()
    if ACCELERATOR_PATTERN.fullmatch(folded) is None:
        raise ValidationError(f"accelerator type {name!r} {ACCELERATOR_RULE}")
    return folded


def validate_share_limit(value: object, accelerator: str) -> int:
    """A per-type limit from 0 to 1024. Zero is valid and means no slot of that type."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not SHARE_LIMIT_MIN <= value <= LIMIT_MAX
    ):
        raise ValidationError(
            f"limit for {accelerator} must be a whole number from 0 to 1024, not {value!r}"
        )
    return value


def validate_share_pairs(pairs: Iterable[tuple[object, object]]) -> dict[str, int]:
    """Build a per-type limit mapping from (name, value) pairs.

    Refuses more than 16 types, a type name given twice (after case folding), a bad name and a
    value outside 0 to 1024. Returns the mapping with lower-case names.
    """
    result: dict[str, int] = {}
    count = 0
    for raw_name, raw_value in pairs:
        count += 1
        if count > ACCELERATOR_MAX_TYPES:
            raise ValidationError(
                f"a profile holds at most {ACCELERATOR_MAX_TYPES} accelerator types"
            )
        folded = validate_accelerator(raw_name)
        if folded in result:
            raise ValidationError(f"accelerator type {folded} is given more than once")
        result[folded] = validate_share_limit(raw_value, folded)
    return result


def validate_share_queue(mapping: Mapping[Any, Any]) -> dict[str, int]:
    """The per-type limit mapping of a record or a request; see ``validate_share_pairs``."""
    return validate_share_pairs(mapping.items())


def cluster_path() -> str:
    return CLUSTER_FOLDER


def manifest_path() -> str:
    return f"{CLUSTER_FOLDER}/{MANIFEST_NAME}"


def subfolder_path(name: str) -> str:
    if name not in SUBFOLDERS:
        raise ValidationError("unknown cluster sub-folder")
    return f"{CLUSTER_FOLDER}/{name}"


def shared_dir() -> str:
    """The folder of shared datasets. Not in SUBFOLDERS: only the first publish creates it."""
    return f"{CLUSTER_FOLDER}/{SHARED_FOLDER}"


def shared_path(dataset: str) -> str:
    return f"{shared_dir()}/{validate_dataset(dataset)}.txt"


# A segmented dataset (segmented-shared-datasets spec) keeps its group manifests and segments in
# ``<dataset>.d`` beside its top manifest. Each file name is validated before any path is built.
SEGMENT_LIMIT = 48 * 1024
SEGMENTED_SUFFIX = ".d"
SEGMENT_NAME_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,47}")
SEGMENT_NAME_RULE = "must be 1 to 48 lower-case letters, digits or hyphens, starting with a letter"


def validate_segment_name(name: object) -> str:
    """Return a group manifest or segment name, or raise ValidationError naming the rule."""
    if not isinstance(name, str) or SEGMENT_NAME_PATTERN.fullmatch(name) is None:
        raise ValidationError(f"segment name {SEGMENT_NAME_RULE}")
    return name


def segmented_dir(dataset: str) -> str:
    """The folder of a segmented dataset's group manifests and segments."""
    return f"{shared_dir()}/{validate_dataset(dataset)}{SEGMENTED_SUFFIX}"


def segment_path(dataset: str, name: str) -> str:
    """The path of a group manifest or segment, named by its stem without the ``.txt`` suffix."""
    return f"{segmented_dir(dataset)}/{validate_segment_name(name)}.txt"


# Team tasks (team-task-exchange spec). Like ``shared``, the ``tasks`` folder is not in SUBFOLDERS:
# only the first offer creates it. A task is three flat files named by its id.
TASKS_FOLDER = "tasks"
OFFER_SUFFIX = ".offer.json"
CLAIM_SUFFIX = ".claim.json"
STATE_SUFFIX = ".state.json"
TASK_ID_MAX_LENGTH = 48
# No dot in a task id, so the suffix of a file name is always unambiguous.
TASK_ID_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
TASK_ID_RULE = (
    "must start with a letter, digit or underscore, continue with letters, digits, underscores "
    "or hyphens, and be at most 48 characters"
)
WORKDIR_RULE = (
    "must be a relative path of safe names with no '..', no empty name, and not starting at "
    f"{CLUSTER_FOLDER}"
)


def validate_task_id(value: object) -> str:
    """Return the task id when it is a safe identifier of at most 48 characters with no dot."""
    if (
        not isinstance(value, str)
        or len(value) > TASK_ID_MAX_LENGTH
        or TASK_ID_PATTERN.fullmatch(value) is None
    ):
        raise ValidationError(f"task id {TASK_ID_RULE}")
    return value


def validate_workdir(value: object) -> str:
    """Return the working folder when it is a relative path of safe names inside the team area.

    Each name follows the identifier rule, so ``..``, an empty name, a dot-led name and a
    backslash are refused by the same check. The first name may not be ``_cluster``.
    """
    if not isinstance(value, str) or value.startswith("/"):
        raise ValidationError(f"working folder {WORKDIR_RULE}")
    names = value.split("/")
    for name in names:
        if len(name) > ID_MAX_LENGTH or ID_PATTERN.fullmatch(name) is None:
            raise ValidationError(f"working folder {WORKDIR_RULE}")
    if names[0] == CLUSTER_FOLDER:
        raise ValidationError(f"working folder {WORKDIR_RULE}")
    return value


TASK_RECORD_LIMIT = 16 * 1024
TASK_ARGV_MAX_COUNT = 64
TASK_ARGV_MAX_BYTES = 4 * 1024
TASK_NAME_MAX_LENGTH = 200
TASK_CPUS_MAX = LIMIT_MAX
TASK_GPUS_MAX = 64
# The same ceiling as the Slurm reads: 366 days, in minutes.
TASK_MINUTES_MAX = 24 * 366 * 60


def _whole(value: object, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{what} must be a whole number from {low} to {high}")
    return value


def validate_argv(value: object) -> tuple[str, ...]:
    """Return the command as an argument tuple, or refuse it with the rule it breaks.

    A shell string, an empty list, more than 64 arguments, a non-text argument, a NUL character or
    more than 4 KiB of arguments in total are all refused. The arguments are never joined here.
    """
    if isinstance(value, str) or not isinstance(value, list | tuple):
        raise ValidationError("command must be a list of arguments, not one shell string")
    if not value:
        raise ValidationError("command must hold at least one argument")
    if len(value) > TASK_ARGV_MAX_COUNT:
        raise ValidationError(f"command holds at most {TASK_ARGV_MAX_COUNT} arguments")
    total = 0
    for item in value:
        if not isinstance(item, str):
            raise ValidationError("every command argument must be text")
        if "\x00" in item:
            raise ValidationError("a command argument may not hold a NUL character")
        total += len(item.encode("utf-8"))
    if total > TASK_ARGV_MAX_BYTES:
        raise ValidationError("command arguments total more than 4 KiB")
    return tuple(value)


def validate_task_name(value: object) -> str:
    """A task name: printable text of 1 to 200 characters."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= TASK_NAME_MAX_LENGTH
        or not value.isprintable()
    ):
        raise ValidationError(
            f"task name must be printable text of 1 to {TASK_NAME_MAX_LENGTH} characters"
        )
    return value


def validate_cpus(value: object) -> int:
    return _whole(value, LIMIT_MIN, TASK_CPUS_MAX, "CPU count")


def validate_gpus(value: object) -> int:
    return _whole(value, 0, TASK_GPUS_MAX, "GPU count")


def validate_time_limit(value: object) -> int:
    return _whole(value, 1, TASK_MINUTES_MAX, "time limit in minutes")


def tasks_dir() -> str:
    """The folder of team tasks. Not in SUBFOLDERS: only the first offer creates it."""
    return f"{CLUSTER_FOLDER}/{TASKS_FOLDER}"


def offer_path(task_id: str) -> str:
    return f"{tasks_dir()}/{validate_task_id(task_id)}{OFFER_SUFFIX}"


def claim_path(task_id: str) -> str:
    return f"{tasks_dir()}/{validate_task_id(task_id)}{CLAIM_SUFFIX}"


def state_path(task_id: str) -> str:
    return f"{tasks_dir()}/{validate_task_id(task_id)}{STATE_SUFFIX}"


def node_path(node_id: str) -> str:
    return f"{subfolder_path('nodes')}/{validate_id(node_id, 'node id')}.json"


def profile_path(profile_id: str) -> str:
    return f"{subfolder_path('profiles')}/{validate_id(profile_id, 'profile id')}.json"


def lease_dir(profile_id: str) -> str:
    return f"{subfolder_path('leases')}/{validate_id(profile_id, 'profile id')}"


def lease_path(profile_id: str, slot: int) -> str:
    return f"{lease_dir(profile_id)}/slot-{validate_slot(slot):02d}.json"


def inbox_dir(node_id: str) -> str:
    return f"{subfolder_path('inbox')}/{validate_id(node_id, 'node id')}"


def inbox_path(node_id: str, message_id: str) -> str:
    return f"{inbox_dir(node_id)}/{validate_id(message_id, 'message id')}.json"


def done_dir(node_id: str) -> str:
    return f"{inbox_dir(node_id)}/{DONE_FOLDER}"


def done_path(node_id: str, message_id: str) -> str:
    return f"{done_dir(node_id)}/{validate_id(message_id, 'message id')}.json"


def probe_name(probe_id: str) -> str:
    return f"{PROBE_PREFIX}{validate_id(probe_id, 'probe id')}"


def probe_path(probe_id: str) -> str:
    return f"{CLUSTER_FOLDER}/{probe_name(probe_id)}"


def temp_name(token: str) -> str:
    """The name of a temporary file in the target folder; readers ignore names with a dot."""
    return f"{TEMP_PREFIX}{validate_id(token, 'temporary token')}"


def is_hidden(name: str) -> bool:
    return name.startswith(".")
