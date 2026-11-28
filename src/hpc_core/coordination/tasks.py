"""Team tasks: an offer, one exclusive claim, the claimer's state, withdrawal, listing and cleanup.

A task is three flat files in ``_cluster/tasks``, named by the task id: ``<id>.offer.json`` (one
writer, the owner), ``<id>.claim.json`` (created exclusively by the node that will run it) and
``<id>.state.json`` (one writer, the claimer). The folder appears with the first offer. Nothing here
runs a command: an offer is data written by another node, and the scheduler is reached only by the
host that claimed the task.

Times are the folder's clock (``FolderStore.now``), so a node's clock decides nothing here. Every
refusal is a ``TaskRefused`` whose ``reason`` is one of the ``REASON_`` codes below; a call that
writes nothing raises before it writes.

Known window: withdrawal checks for a claim and then removes the offer. A claim created between
those two steps can still run, because the folder has no transaction across two files. The window
is one folder round trip; the sequential rules of the spec hold, and the owner sees the claim in
the listing.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..contract.identifiers import ValidationError
from . import events, layout
from .records import (
    SCHEMA_VERSION,
    TaskClaim,
    TaskOffer,
    TaskState,
    Unreadable,
    decode_task_claim,
    decode_task_offer,
    decode_task_state,
    encode,
    time_epoch,
    time_text,
)
from .registry import OFFLINE, Discovery, discover
from .store import Exists, FileEntry, FolderStore, NotFound

WAITING = "waiting"
UNKNOWN = "unknown"
CLAIMED = "claimed"
DEFAULT_EXPIRY_SECONDS = 24 * 3600
MAX_EXPIRY_SECONDS = 7 * 24 * 3600
UNFINISHED_LIMIT = 500
RETENTION_SECONDS = 7 * 24 * 3600
# A claim whose state is one of these is never taken over; readers show it as ``unknown`` once the
# claimer is offline (team-task-exchange spec, at most once).
SUBMITTED_STATES = frozenset({"submitting", "submitted", "running"})
FINISHED_STATES = frozenset({"completed", "failed", "refused"})

REASON_FULL = "folder-full"
REASON_EXISTS = "exists"
REASON_MISSING = "missing"
REASON_NOT_OWNER = "not-owner"
REASON_CLAIMED = "claimed"
REASON_EXPIRED = "expired"
REASON_NOT_CLAIMER = "not-claimer"
REASON_TRANSITION = "transition"
REASON_UNREADABLE = "unreadable"

# The states the claimer may move to from each state (design D3). ``None`` is no state record yet.
# A state never moves back. ``unknown`` ends the task for writers: a later outcome is not recorded.
SUBMITTING = "submitting"
SUBMITTED = "submitted"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
REFUSED = "refused"
_MOVES: dict[str | None, frozenset[str]] = {
    None: frozenset({CLAIMED}),
    CLAIMED: frozenset({SUBMITTING, REFUSED}),
    SUBMITTING: frozenset({SUBMITTED, FAILED, UNKNOWN}),
    SUBMITTED: frozenset({RUNNING, UNKNOWN}),
    RUNNING: frozenset({COMPLETED, FAILED, UNKNOWN}),
}
# States whose record must carry the scheduler job id, and the state that must carry a reason.
_NEEDS_JOB = frozenset({SUBMITTED, RUNNING})

_UNREADABLE_KIND = "task"


class TaskRefused(Exception):
    """A task write was not made. ``reason`` is one of the ``REASON_`` codes; the message names the
    rule and never a path, a command or a body."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class TaskEntry:
    """One task as a reader sees it. ``state`` is ``waiting`` for an unclaimed offer."""

    offer: TaskOffer
    claimer_node_id: str | None
    state: str
    job_id: str | None
    reason: str | None
    expired: bool


@dataclass(frozen=True)
class TaskListing:
    entries: tuple[TaskEntry, ...]
    unreadable: int
    now: float


def offer(
    store: FolderStore,
    *,
    task_id: str,
    owner_node_id: str,
    owner_profile_id: str,
    name: str,
    workdir: str,
    argv: list[str] | tuple[str, ...],
    partition: str,
    cpus: int,
    gpus: int,
    time_limit_minutes: int,
    accelerator: str | None = None,
    expires_in_seconds: int = DEFAULT_EXPIRY_SECONDS,
) -> TaskOffer:
    """Publish one task. Creates the ``tasks`` folder on the first offer and nothing else.

    Refuses (writing nothing) a record that breaks a rule, a task id that is already in use, and an
    offer that would make the team hold more than 500 unfinished tasks.
    """
    layout.validate_task_id(task_id)
    layout.validate_id(owner_node_id, "node id")
    layout.validate_id(owner_profile_id, "profile id")
    if isinstance(expires_in_seconds, bool) or not isinstance(expires_in_seconds, int):
        raise ValidationError("expiry must be a whole number of seconds")
    if not 1 <= expires_in_seconds <= MAX_EXPIRY_SECONDS:
        raise ValidationError("expiry must be from 1 second to 7 days")
    created = store.now()
    record = TaskOffer(
        schema_version=SCHEMA_VERSION,
        task_id=task_id,
        owner_node_id=owner_node_id,
        owner_profile_id=owner_profile_id,
        name=name,
        created_at=time_text(created),
        expires_at=time_text(created + expires_in_seconds),
        workdir=layout.validate_workdir(workdir),
        argv=layout.validate_argv(argv),
        partition=layout.validate_id(partition, "partition"),
        cpus=layout.validate_cpus(cpus),
        gpus=layout.validate_gpus(gpus),
        time_limit_minutes=layout.validate_time_limit(time_limit_minutes),
        accelerator=None if accelerator is None else layout.validate_accelerator(accelerator),
    )
    text = encode(record)
    listing = list_tasks(store)
    if _unfinished(listing) >= UNFINISHED_LIMIT:
        raise TaskRefused(
            REASON_FULL, f"the team already holds {UNFINISHED_LIMIT} unfinished tasks"
        )
    if _ids_in_use(store, task_id):
        raise TaskRefused(REASON_EXISTS, "the task id is already in use")
    store.make_dirs(layout.tasks_dir())
    try:
        store.create_exclusive(layout.offer_path(task_id), text)
    except Exists:
        raise TaskRefused(REASON_EXISTS, "the task id is already in use") from None
    return record


def withdraw(store: FolderStore, *, owner_node_id: str, task_id: str) -> None:
    """Remove an unclaimed offer. Only its owner may do it, and only before a claim exists."""
    layout.validate_task_id(task_id)
    offer_record = _read_offer(store, task_id)
    if offer_record is None:
        raise TaskRefused(REASON_MISSING, "no such task is offered")
    if offer_record.owner_node_id != owner_node_id:
        raise TaskRefused(REASON_NOT_OWNER, "only the owner may withdraw this task")
    if _claim_exists(store, task_id):
        raise TaskRefused(REASON_CLAIMED, "the task is already claimed and cannot be withdrawn")
    store.remove(layout.offer_path(task_id))


def claim(store: FolderStore, task_id: str, *, node_id: str, profile_id: str) -> TaskClaim:
    """Claim an offer for ``node_id``, then report ``claimed``.

    The claim is an exclusive create, so one node wins. A second attempt is refused with
    ``REASON_CLAIMED`` and writes nothing. A missing or withdrawn offer and an expired offer are
    refused before anything is written. The offer is read again after the claim is created, and a
    claim made for an offer withdrawn in the meantime is removed again.
    """
    layout.validate_task_id(task_id)
    layout.validate_id(node_id, "node id")
    layout.validate_id(profile_id, "profile id")
    offer_record = _read_offer(store, task_id)
    if offer_record is None:
        raise TaskRefused(REASON_MISSING, "no such task is offered")
    if time_epoch(offer_record.expires_at) <= store.now():
        raise TaskRefused(REASON_EXPIRED, "the offer has expired")
    record = TaskClaim(SCHEMA_VERSION, task_id, node_id, profile_id, time_text(store.now()))
    text = encode(record)
    try:
        store.create_exclusive(layout.claim_path(task_id), text)
    except Exists:
        raise TaskRefused(REASON_CLAIMED, "the task is already claimed") from None
    if _read_offer(store, task_id) is None:
        store.remove(layout.claim_path(task_id))
        raise TaskRefused(REASON_MISSING, "the offer was withdrawn during the claim")
    state = TaskState(SCHEMA_VERSION, task_id, CLAIMED, time_text(store.now()))
    store.write_text(layout.state_path(task_id), encode(state))
    return record


def release_stale_claim(store: FolderStore, task_id: str, *, node_id: str) -> bool:
    """Release a claim whose claimer is offline and that never reported past ``claimed``.

    Returns True when the claim was removed, so the task is waiting again. Only another node may
    release it: a node never releases its own claim here. A claim whose state is submitting,
    submitted, running or finished is never released, because its job may exist. A claim, or a
    state, that cannot be read is not released either, since its claimer and state are unknown.
    """
    layout.validate_task_id(task_id)
    layout.validate_id(node_id, "node id")
    try:
        claim_text = store.read_text(layout.claim_path(task_id))
    except NotFound:
        return False
    claim_record = decode_task_claim(claim_text, expected_id=task_id)
    if isinstance(claim_record, Unreadable) or claim_record.claimer_node_id == node_id:
        return False
    try:
        state_text = store.read_text(layout.state_path(task_id))
    except NotFound:
        state_text = None
    if state_text is not None:
        state_record = decode_task_state(state_text, expected_id=task_id)
        if isinstance(state_record, Unreadable) or state_record.state != CLAIMED:
            return False
    if not _claimer_offline(discover(store), claim_record.claimer_node_id):
        return False
    store.remove(layout.claim_path(task_id))
    return True


def write_state(
    store: FolderStore,
    task_id: str,
    *,
    node_id: str,
    state: str,
    job_id: str | None = None,
    reason: str | None = None,
) -> TaskState:
    """Move a claimed task to its next state. Only its claimer may write, and only forward.

    Refused with ``REASON_NOT_CLAIMER`` for any other node or an unclaimed task, and with
    ``REASON_TRANSITION`` for a move the table does not allow (a backward move, a second
    ``refused``, or a state after ``completed``, ``failed`` or ``refused``). A refused write leaves
    the record unchanged. ``submitted`` and ``running`` need the job id; ``refused`` needs a reason.
    """
    layout.validate_task_id(task_id)
    layout.validate_id(node_id, "node id")
    try:
        claim_text = store.read_text(layout.claim_path(task_id))
    except NotFound:
        raise TaskRefused(REASON_NOT_CLAIMER, "the task has no claim") from None
    claim_record = decode_task_claim(claim_text, expected_id=task_id)
    if isinstance(claim_record, Unreadable):
        raise TaskRefused(REASON_UNREADABLE, "the claim cannot be read")
    if claim_record.claimer_node_id != node_id:
        raise TaskRefused(REASON_NOT_CLAIMER, "only the claimer may write the state")
    current = _read_state(store, task_id)
    current_name = None if current is None else current.state
    if state not in _MOVES.get(current_name, frozenset()):
        raise TaskRefused(
            REASON_TRANSITION,
            f"the state cannot move from {current_name or 'none'} to {state}",
        )
    if state in _NEEDS_JOB and job_id is None:
        raise ValidationError(f"the {state} state needs the scheduler job id")
    if state == REFUSED and reason is None:
        raise ValidationError("the refused state needs a reason code")
    record = TaskState(
        SCHEMA_VERSION,
        task_id,
        state,
        time_text(store.now()),
        job_id=job_id,
        reason=reason,
    )
    store.write_text(layout.state_path(task_id), encode(record))
    return record


def _read_state(store: FolderStore, task_id: str) -> TaskState | None:
    """The stored state, None when there is none. An unreadable state blocks writes."""
    try:
        text = store.read_text(layout.state_path(task_id))
    except NotFound:
        return None
    decoded = decode_task_state(text, expected_id=task_id)
    if isinstance(decoded, Unreadable):
        raise TaskRefused(REASON_UNREADABLE, "the state cannot be read")
    return decoded


def cleanup(store: FolderStore) -> int:
    """Remove the files of tasks that ended more than 7 days ago, and of offers that expired
    unclaimed more than 7 days ago. Returns the number of tasks removed.

    Ages come from the folder's clock and the files' times, never a node's clock. A task that ended
    is one whose state is ``completed``, ``failed`` or ``refused``, judged by the state file's
    time. An unreadable record is kept. Writes nothing else.
    """
    folder = layout.tasks_dir()
    try:
        listing = store.list_dir(folder)
    except NotFound:
        return 0
    groups: dict[str, dict[str, FileEntry]] = {}
    for entry in listing.entries:
        parsed = _parse_name(entry.name)
        if parsed is not None:
            groups.setdefault(parsed[0], {})[parsed[1]] = entry
    removed = 0
    for task_id, files in groups.items():
        if _retired(store, task_id, files, listing.now):
            # The offer goes last, so a removal stopped half way is retried by the next cleanup.
            for kind in ("state", "claim", "offer"):
                if kind in files:
                    store.remove(_path(task_id, kind))
            removed += 1
    return removed


def _retired(store: FolderStore, task_id: str, files: dict[str, FileEntry], now: float) -> bool:
    if "offer" not in files:
        # Leftovers of a task whose offer is gone: kept only while something in it is recent.
        return now - max(entry.modified for entry in files.values()) > RETENTION_SECONDS
    if "state" in files:
        state = _stored_state(store, task_id)
        return (
            state is not None
            and state.state in FINISHED_STATES
            and now - files["state"].modified > RETENTION_SECONDS
        )
    if "claim" in files:
        return False  # claimed and not ended, so never removed by age
    offer_record = _read_offer(store, task_id)
    return (
        offer_record is not None and now - time_epoch(offer_record.expires_at) > RETENTION_SECONDS
    )


def _stored_state(store: FolderStore, task_id: str) -> TaskState | None:
    """The stored state, or None when it is missing or unreadable. Never raises."""
    try:
        text = store.read_text(layout.state_path(task_id))
    except NotFound:
        return None
    decoded = decode_task_state(text, expected_id=task_id)
    return None if isinstance(decoded, Unreadable) else decoded


def _path(task_id: str, kind: str) -> str:
    if kind == "offer":
        return layout.offer_path(task_id)
    if kind == "claim":
        return layout.claim_path(task_id)
    return layout.state_path(task_id)


def list_tasks(store: FolderStore) -> TaskListing:
    """Every readable task of the team, oldest offer first, ties broken by task id.

    Unreadable or unsupported records are left out and counted. A task whose claimer is offline
    while its state is submitting, submitted or running is shown as ``unknown``. Writes nothing.
    """
    folder = layout.tasks_dir()
    try:
        listing = store.list_dir(folder)
        texts = store.read_all(folder)
    except NotFound:
        return TaskListing((), 0, store.now())
    offers: dict[str, TaskOffer] = {}
    claims: dict[str, TaskClaim] = {}
    states: dict[str, TaskState] = {}
    broken_claims: set[str] = set()
    unreadable = 0
    for entry in listing.entries:
        parsed = _parse_name(entry.name)
        if parsed is None:
            unreadable += 1
            events.emit(events.RECORD_UNREADABLE, kind=_UNREADABLE_KIND, reason="name-mismatch")
            continue
        task_id, kind = parsed
        if entry.name not in texts:
            continue  # removed between the two reads
        text = texts[entry.name]
        if kind == "offer":
            decoded_offer = decode_task_offer(text, expected_id=task_id)
            if isinstance(decoded_offer, Unreadable):
                unreadable += _unreadable(decoded_offer)
            else:
                offers[task_id] = decoded_offer
        elif kind == "claim":
            decoded_claim = decode_task_claim(text, expected_id=task_id)
            if isinstance(decoded_claim, Unreadable):
                # Its claimer is unknown, so the task cannot be shown as waiting or as claimed.
                unreadable += _unreadable(decoded_claim)
                broken_claims.add(task_id)
            else:
                claims[task_id] = decoded_claim
        else:
            decoded_state = decode_task_state(text, expected_id=task_id)
            if isinstance(decoded_state, Unreadable):
                unreadable += _unreadable(decoded_state)
            else:
                states[task_id] = decoded_state
    discovery = discover(store)
    entries = [
        _entry(offer_record, claims.get(task_id), states.get(task_id), discovery, listing.now)
        for task_id, offer_record in offers.items()
        if task_id not in broken_claims
    ]
    entries.sort(key=lambda item: (time_epoch(item.offer.created_at), item.offer.task_id))
    return TaskListing(tuple(entries), unreadable, listing.now)


def _unreadable(record: Unreadable) -> int:
    events.emit(events.RECORD_UNREADABLE, kind=_UNREADABLE_KIND, reason=record.reason)
    return 1


def _parse_name(name: str) -> tuple[str, str] | None:
    """The task id and the record kind of a file name, or None when the name is not a task file."""
    for kind, suffix in (
        ("offer", layout.OFFER_SUFFIX),
        ("claim", layout.CLAIM_SUFFIX),
        ("state", layout.STATE_SUFFIX),
    ):
        if name.endswith(suffix):
            stem = name[: -len(suffix)]
            try:
                layout.validate_task_id(stem)
            except ValidationError:
                return None
            return stem, kind
    return None


def _entry(
    offer_record: TaskOffer,
    claim: TaskClaim | None,
    state: TaskState | None,
    discovery: Discovery,
    now: float,
) -> TaskEntry:
    expired = time_epoch(offer_record.expires_at) <= now
    if claim is None:
        return TaskEntry(offer_record, None, WAITING, None, None, expired)
    if state is None:
        label, job_id, reason = CLAIMED, None, None
    else:
        label, job_id, reason = state.state, state.job_id, state.reason
    if label in SUBMITTED_STATES and _claimer_offline(discovery, claim.claimer_node_id):
        label = UNKNOWN
    return TaskEntry(offer_record, claim.claimer_node_id, label, job_id, reason, expired)


def _claimer_offline(discovery: Discovery, node_id: str) -> bool:
    """A claimer with no readable node record is offline: nothing says it is still running."""
    for view in discovery.nodes:
        if view.record.node_id == node_id:
            return view.state == OFFLINE
    return True


def _unfinished(listing: TaskListing) -> int:
    return sum(1 for entry in listing.entries if entry.state not in FINISHED_STATES)


def _read_offer(store: FolderStore, task_id: str) -> TaskOffer | None:
    try:
        text = store.read_text(layout.offer_path(task_id))
    except NotFound:
        return None
    decoded = decode_task_offer(text, expected_id=task_id)
    return None if isinstance(decoded, Unreadable) else decoded


def _claim_exists(store: FolderStore, task_id: str) -> bool:
    try:
        store.stat(layout.claim_path(task_id))
    except NotFound:
        return False
    return True


def _ids_in_use(store: FolderStore, task_id: str) -> bool:
    """True when any file of this task id is present, including a leftover claim or state."""
    try:
        names = {entry.name for entry in store.list_dir(layout.tasks_dir()).entries}
    except NotFound:
        return False
    return any(name.startswith(f"{task_id}.") for name in names)
