"""Record files of the protocol: node, profile, lease, message and manifest.

Each record is compact one-line JSON ending in a newline, with a ``schema_version``. Encoding
refuses a record over its size limit. Decoding never raises for bad text, an unsupported version or
a bad field: it returns ``Unreadable`` with a reason, so a listing can skip the record and count it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeVar

from ..contract.identifiers import ValidationError, validate_job_id
from ..contract.times import format_time, parse_report_time
from .layout import (
    LEASE_RECORD_LIMIT,
    LIMIT_MAX,
    LIMIT_MIN,
    MESSAGE_LIMIT,
    NODE_RECORD_LIMIT,
    PROFILE_RECORD_LIMIT,
    SEGMENT_LIMIT,
    SHARED_RECORD_LIMIT,
    TASK_RECORD_LIMIT,
    TYPE_PATTERN,
    validate_accelerator,
    validate_argv,
    validate_cpus,
    validate_dataset,
    validate_gpus,
    validate_id,
    validate_share_queue,
    validate_task_id,
    validate_task_name,
    validate_time_limit,
    validate_workdir,
)

SCHEMA_VERSION = 1
SUPPORTED_VERSIONS: frozenset[int] = frozenset({SCHEMA_VERSION})
# A node record says what kind of node wrote it. ``collector`` is the node that collects and
# publishes the shared datasets (see registry.collector_identity): it holds no profile, quota, pin
# or lease. The other kinds are slot holders or clients and are never elected as the collector.
KIND_COLLECTOR = "collector"
KINDS: tuple[str, ...] = ("console", "skill", "cli", KIND_COLLECTOR)
MIN_INTERVAL_SECONDS = 30
DEFAULT_INTERVAL_SECONDS = 60
# Where a node's effective limits come from: its explicit values, or the account quota alone.
SOURCE_DEFAULT = "default"
SOURCE_EXPLICIT = "explicit"
SOURCES: tuple[str, ...] = (SOURCE_DEFAULT, SOURCE_EXPLICIT)
# The states a task state record may hold. ``unknown`` is written by no one: readers show it.
TASK_STATES: tuple[str, ...] = (
    "claimed",
    "submitting",
    "submitted",
    "running",
    "completed",
    "failed",
    "refused",
    "unknown",
)

# Reasons a record is unreadable. Each maps to a self-check code in ``check``.
REASON_NOT_JSON = "not-json"
REASON_NOT_OBJECT = "not-an-object"
REASON_VERSION = "unsupported-version"
REASON_FIELD = "invalid-field"
REASON_TOO_LARGE = "too-large"
REASON_NAME = "name-mismatch"
REASON_EMPTY = "empty"
# A share-queue field (a per-type limit, an accelerator name or a profile source) outside its rules.
REASON_SHARE = "invalid-share-queue"
# A segment or group manifest whose text does not match the digest or size its caller expects.
REASON_DIGEST = "digest"


class _ShareFieldError(ValueError):
    """Raised for a share-queue field that breaks its rule; decoding reports REASON_SHARE."""


@dataclass(frozen=True)
class Unreadable:
    """A record that could not be read. ``reason`` is one of the ``REASON_`` constants."""

    reason: str


@dataclass(frozen=True)
class ClusterManifest:
    schema_version: int
    team_label: str


@dataclass(frozen=True)
class NodeRecord:
    schema_version: int
    node_id: str
    profile_id: str
    kind: str
    display_name: str
    machine: str
    software_version: str
    started_at: str
    interval_seconds: int
    heartbeat_count: int
    instance_token: str
    # Optional share-queue fields (schema version 1, additive): the node's effective limits per
    # accelerator type, its explicit values when it has any, and where those limits come from.
    share_queue_limits: dict[str, int] = field(default_factory=dict)
    node_quota: dict[str, int] | None = None
    profile_source: str = SOURCE_DEFAULT
    # Optional (schema version 1, additive): true when this node may collect shared datasets.
    # Absent reads as false; a value that is not a boolean makes the record unreadable.
    shared_collector: bool = False


@dataclass(frozen=True)
class ProfileRecord:
    schema_version: int
    profile_id: str
    concurrency_limit: int
    updated_by: str
    updated_at: str
    # The account quota per accelerator type. Empty for a profile with no share-queue limits.
    share_queue_limits: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class LeaseRecord:
    schema_version: int
    profile_id: str
    slot: int
    node_id: str
    acquired_at: str
    interval_seconds: int
    # The accelerator type of a typed lease; absent for an untyped lease.
    accelerator: str | None = None
    # Optional (schema version 1, additive): the request id this lease serves, checked with the
    # safe identifier rule. Absent reads as serving no request; counting ignores it.
    on_behalf_of: str | None = None


@dataclass(frozen=True)
class MessageRecord:
    schema_version: int
    message_id: str
    type: str
    from_node: str
    to_node: str
    created_at: str
    expires_at: str
    in_reply_to: str | None
    body: dict[str, Any]


@dataclass(frozen=True)
class SharedRecord:
    """The envelope of one shared dataset file. ``payload`` is opaque to this package: only its
    type (a JSON object) and the file size are checked here."""

    schema_version: int
    dataset: str
    collector_node_id: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class GroupManifestRecord:
    """The envelope of one group manifest of a segmented dataset. Same fields as a shared file.
    ``payload`` is opaque here, so the order of any list it holds is kept as written."""

    schema_version: int
    dataset: str
    collector_node_id: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class SegmentRecord:
    """The envelope of one segment of a segmented dataset. Same fields as a shared file, with an
    opaque payload; a segment is immutable once written (see ``segments``)."""

    schema_version: int
    dataset: str
    collector_node_id: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class TaskOffer:
    """A team task as its owner offers it. ``argv`` is an argument list, never a shell string."""

    schema_version: int
    task_id: str
    owner_node_id: str
    owner_profile_id: str
    name: str
    created_at: str
    expires_at: str
    workdir: str
    argv: tuple[str, ...]
    partition: str
    cpus: int
    gpus: int
    time_limit_minutes: int
    accelerator: str | None = None


@dataclass(frozen=True)
class TaskClaim:
    """The exclusive claim of an offer, written by the one node that will run the task."""

    schema_version: int
    task_id: str
    claimer_node_id: str
    claimer_profile_id: str
    claimed_at: str


@dataclass(frozen=True)
class TaskState:
    """The state the claimer reports. ``job_id`` and ``reason`` are None until they apply."""

    schema_version: int
    task_id: str
    state: str
    updated_at: str
    job_id: str | None = None
    reason: str | None = None


AnyRecord = (
    ClusterManifest
    | NodeRecord
    | ProfileRecord
    | LeaseRecord
    | MessageRecord
    | SharedRecord
    | GroupManifestRecord
    | SegmentRecord
    | TaskOffer
    | TaskClaim
    | TaskState
)
R = TypeVar(
    "R",
    ClusterManifest,
    NodeRecord,
    ProfileRecord,
    LeaseRecord,
    MessageRecord,
    SharedRecord,
    GroupManifestRecord,
    SegmentRecord,
    TaskOffer,
    TaskClaim,
    TaskState,
)

RECORD_LIMITS: dict[type[AnyRecord], int] = {
    NodeRecord: NODE_RECORD_LIMIT,
    ProfileRecord: PROFILE_RECORD_LIMIT,
    LeaseRecord: LEASE_RECORD_LIMIT,
    MessageRecord: MESSAGE_LIMIT,
    ClusterManifest: NODE_RECORD_LIMIT,
    SharedRecord: SHARED_RECORD_LIMIT,
    GroupManifestRecord: SEGMENT_LIMIT,
    SegmentRecord: SEGMENT_LIMIT,
    TaskOffer: TASK_RECORD_LIMIT,
    TaskClaim: TASK_RECORD_LIMIT,
    TaskState: TASK_RECORD_LIMIT,
}


def time_text(epoch_seconds: float) -> str:
    """A clock reading as the protocol's UTC time text, in whole seconds."""
    return format_time(datetime.fromtimestamp(int(epoch_seconds), UTC))


def time_epoch(text: str) -> float:
    """The epoch seconds of a protocol time text. Raises ValueError for any other text."""
    return parse_report_time(text).timestamp()


def _data(record: AnyRecord) -> dict[str, Any]:
    """The record as a dict. Optional share-queue fields that are empty are left out, so a record
    with no share-queue values is written exactly as earlier versions wrote it."""
    data = asdict(record)
    if isinstance(record, ProfileRecord) and not record.share_queue_limits:
        del data["share_queue_limits"]
    if isinstance(record, NodeRecord):
        if not record.share_queue_limits:
            del data["share_queue_limits"]
        if record.node_quota is None:
            del data["node_quota"]
        if not record.shared_collector:
            del data["shared_collector"]
    if isinstance(record, LeaseRecord):
        if record.accelerator is None:
            del data["accelerator"]
        if record.on_behalf_of is None:
            del data["on_behalf_of"]
    return data


def _check_task(record: TaskOffer | TaskClaim | TaskState) -> None:
    """Refuse a task record that decoding would refuse, with the same rules, before it is written.

    The record goes through the same field builders that decoding uses, so the two cannot drift.
    """
    data = _data(record)
    try:
        if isinstance(record, TaskOffer):
            _from_data(TaskOffer, data)
        elif isinstance(record, TaskClaim):
            _from_data(TaskClaim, data)
        else:
            _from_data(TaskState, data)
    except (ValueError, TypeError, KeyError) as error:
        raise ValidationError(str(error) or "task record is not valid") from error


def encode(record: AnyRecord) -> str:
    """Compact one-line JSON with a trailing newline. Refuses a record over its size limit."""
    if isinstance(record, (ProfileRecord, NodeRecord)):
        validate_share_queue(dict(record.share_queue_limits))
    if isinstance(record, SharedRecord):
        validate_dataset(record.dataset)
        validate_id(record.collector_node_id, "node id")
        if not isinstance(record.payload, dict):
            raise ValidationError("shared payload must be a JSON object")
    if isinstance(record, GroupManifestRecord | SegmentRecord):
        validate_dataset(record.dataset)
        validate_id(record.collector_node_id, "node id")
        if not isinstance(record.payload, dict):
            raise ValidationError("segment payload must be a JSON object")
    if isinstance(record, TaskOffer | TaskClaim | TaskState):
        _check_task(record)
    if isinstance(record, LeaseRecord) and record.on_behalf_of is not None:
        validate_id(record.on_behalf_of, "request id")
    try:
        body = json.dumps(_data(record), separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as error:
        raise ValidationError("record holds a value that is not JSON") from error
    text = body + "\n"
    limit = RECORD_LIMITS[type(record)]
    if len(text.encode("utf-8")) > limit:
        raise ValidationError(f"record is over its {limit // 1024} KiB limit")
    return text


def _object(text: str, limit: int) -> dict[str, Any] | Unreadable:
    if not text.strip():
        return Unreadable(REASON_EMPTY)
    if len(text.encode("utf-8")) > limit:
        return Unreadable(REASON_TOO_LARGE)
    try:
        value = json.loads(text)
    except ValueError:
        return Unreadable(REASON_NOT_JSON)
    if not isinstance(value, dict):
        return Unreadable(REASON_NOT_OBJECT)
    version = value.get("schema_version")
    if isinstance(version, bool) or version not in SUPPORTED_VERSIONS:
        return Unreadable(REASON_VERSION)
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("expected text")
    return value


def _integer(value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError("integer out of range")
    return value


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("expected true or false")
    return value


def _ident(value: Any, what: str) -> str:
    return validate_id(_text(value), what)


def _share_map(value: Any) -> dict[str, int]:
    """A share-queue mapping read from a record. Anything outside the rules is an invalid field."""
    if not isinstance(value, dict):
        raise _ShareFieldError("share-queue limits must be an object")
    try:
        return validate_share_queue(value)
    except ValidationError as error:
        raise _ShareFieldError(str(error)) from error


def _optional_node_quota(data: dict[str, Any]) -> dict[str, int] | None:
    value = data.get("node_quota")
    return None if value is None else _share_map(value)


def _optional_share_map(data: dict[str, Any], key: str) -> dict[str, int]:
    return _share_map(data[key]) if key in data else {}


def _when(value: Any) -> str:
    text = _text(value)
    time_epoch(text)
    return text


def _source(value: Any) -> str:
    if value not in SOURCES:
        raise _ShareFieldError("profile source must be default or explicit")
    return str(value)


def _accelerator_or_none(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return validate_accelerator(value)
    except ValidationError as error:
        raise _ShareFieldError(str(error)) from error


def _build(record_type: type[R], text: str, expected_id: str | None) -> R | Unreadable:
    data = _object(text, RECORD_LIMITS[record_type])
    if isinstance(data, Unreadable):
        return data
    try:
        record = _from_data(record_type, data)
    except _ShareFieldError:
        return Unreadable(REASON_SHARE)
    except (ValueError, ValidationError, TypeError, KeyError):
        return Unreadable(REASON_FIELD)
    id_field = _ID_FIELD[record_type]
    if expected_id is not None and getattr(record, id_field, None) != expected_id:
        return Unreadable(REASON_NAME)
    return record


_ID_FIELD: dict[type[AnyRecord], str] = {
    NodeRecord: "node_id",
    ProfileRecord: "profile_id",
    LeaseRecord: "profile_id",
    MessageRecord: "message_id",
    ClusterManifest: "team_label",
    SharedRecord: "dataset",
    GroupManifestRecord: "dataset",
    SegmentRecord: "dataset",
    TaskOffer: "task_id",
    TaskClaim: "task_id",
    TaskState: "task_id",
}


def _segment_envelope(data: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """The dataset, collector and opaque payload of a group manifest or segment."""
    payload = data["payload"]
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    return (
        validate_dataset(data["dataset"]),
        _ident(data["collector_node_id"], "node id"),
        payload,
    )


def _from_data(record_type: type[R], data: dict[str, Any]) -> R:
    if record_type is NodeRecord:
        kind = _text(data["kind"])
        if kind not in KINDS:
            raise ValueError("unknown kind")
        return NodeRecord(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            node_id=_ident(data["node_id"], "node id"),
            profile_id=_ident(data["profile_id"], "profile id"),
            kind=kind,
            display_name=_text(data["display_name"])[:200],
            machine=_text(data["machine"])[:200],
            software_version=_text(data["software_version"])[:64],
            started_at=_when(data["started_at"]),
            interval_seconds=_integer(data["interval_seconds"], 1, 86400),
            heartbeat_count=_integer(data["heartbeat_count"], 0, 2**53),
            instance_token=_ident(data["instance_token"], "instance token"),
            share_queue_limits=_optional_share_map(data, "share_queue_limits"),
            node_quota=_optional_node_quota(data),
            profile_source=_source(data.get("profile_source", SOURCE_DEFAULT)),
            shared_collector=_flag(data.get("shared_collector", False)),
        )
    if record_type is ProfileRecord:
        return ProfileRecord(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            profile_id=_ident(data["profile_id"], "profile id"),
            concurrency_limit=_integer(data["concurrency_limit"], LIMIT_MIN, LIMIT_MAX),
            updated_by=_ident(data["updated_by"], "node id"),
            updated_at=_when(data["updated_at"]),
            share_queue_limits=_optional_share_map(data, "share_queue_limits"),
        )
    if record_type is LeaseRecord:
        return LeaseRecord(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            profile_id=_ident(data["profile_id"], "profile id"),
            slot=_integer(data["slot"], LIMIT_MIN, LIMIT_MAX),
            node_id=_ident(data["node_id"], "node id"),
            acquired_at=_when(data["acquired_at"]),
            interval_seconds=_integer(data["interval_seconds"], 1, 86400),
            accelerator=_accelerator_or_none(data.get("accelerator")),
            on_behalf_of=_request_or_none(data.get("on_behalf_of")),
        )
    if record_type is MessageRecord:
        body = data["body"]
        if not isinstance(body, dict):
            raise ValueError("body must be an object")
        reply = data["in_reply_to"]
        msg_type = _text(data["type"])
        if TYPE_PATTERN.fullmatch(msg_type) is None:
            raise ValueError("bad type")
        return MessageRecord(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            message_id=_ident(data["message_id"], "message id"),
            type=msg_type,
            from_node=_ident(data["from_node"], "node id"),
            to_node=_ident(data["to_node"], "node id"),
            created_at=_when(data["created_at"]),
            expires_at=_when(data["expires_at"]),
            in_reply_to=None if reply is None else _ident(reply, "message id"),
            body=body,
        )
    if record_type is SharedRecord:
        payload = data["payload"]
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        return SharedRecord(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            dataset=validate_dataset(data["dataset"]),
            collector_node_id=_ident(data["collector_node_id"], "node id"),
            payload=payload,
        )
    if record_type is GroupManifestRecord:
        dataset, node_id, payload = _segment_envelope(data)
        return GroupManifestRecord(  # type: ignore[return-value]
            SCHEMA_VERSION, dataset, node_id, payload
        )
    if record_type is SegmentRecord:
        dataset, node_id, payload = _segment_envelope(data)
        return SegmentRecord(  # type: ignore[return-value]
            SCHEMA_VERSION, dataset, node_id, payload
        )
    if record_type is ClusterManifest:
        return ClusterManifest(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            team_label=_text(data.get("team_label", ""))[:200],
        )
    if record_type is TaskOffer:
        return TaskOffer(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            task_id=validate_task_id(data["task_id"]),
            owner_node_id=_ident(data["owner_node_id"], "node id"),
            owner_profile_id=_ident(data["owner_profile_id"], "profile id"),
            name=validate_task_name(data["name"]),
            created_at=_when(data["created_at"]),
            expires_at=_when(data["expires_at"]),
            workdir=validate_workdir(data["workdir"]),
            argv=validate_argv(data["argv"]),
            partition=_ident(data["partition"], "partition"),
            cpus=validate_cpus(data["cpus"]),
            gpus=validate_gpus(data["gpus"]),
            time_limit_minutes=validate_time_limit(data["time_limit_minutes"]),
            accelerator=_optional_accelerator(data.get("accelerator")),
        )
    if record_type is TaskClaim:
        return TaskClaim(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            task_id=validate_task_id(data["task_id"]),
            claimer_node_id=_ident(data["claimer_node_id"], "node id"),
            claimer_profile_id=_ident(data["claimer_profile_id"], "profile id"),
            claimed_at=_when(data["claimed_at"]),
        )
    if record_type is TaskState:
        state = _text(data["state"])
        if state not in TASK_STATES:
            raise ValueError("unknown task state")
        job_id = data.get("job_id")
        reason = data.get("reason")
        return TaskState(  # type: ignore[return-value]
            schema_version=SCHEMA_VERSION,
            task_id=validate_task_id(data["task_id"]),
            state=state,
            updated_at=_when(data["updated_at"]),
            job_id=None if job_id is None else validate_job_id(_text(job_id)),
            reason=None if reason is None else _task_reason(reason),
        )
    raise TypeError("unknown record type")


def _optional_accelerator(value: Any) -> str | None:
    return None if value is None else validate_accelerator(value)


def _request_or_none(value: Any) -> str | None:
    """The request a lease serves: None when absent, else a value that passes the id rule."""
    return None if value is None else validate_id(_text(value), "request id")


def _task_reason(value: Any) -> str:
    """A short reason code: the same lower-case rule as message types, at most 64 characters."""
    text = _text(value)
    if TYPE_PATTERN.fullmatch(text) is None:
        raise ValueError("reason code is not a short lower-case code")
    return text


def decode_node(text: str, expected_id: str | None = None) -> NodeRecord | Unreadable:
    return _build(NodeRecord, text, expected_id)


def decode_profile(text: str, expected_id: str | None = None) -> ProfileRecord | Unreadable:
    return _build(ProfileRecord, text, expected_id)


def decode_lease(text: str, expected_id: str | None = None) -> LeaseRecord | Unreadable:
    return _build(LeaseRecord, text, expected_id)


def decode_message(text: str, expected_id: str | None = None) -> MessageRecord | Unreadable:
    return _build(MessageRecord, text, expected_id)


def decode_manifest(text: str) -> ClusterManifest | Unreadable:
    return _build(ClusterManifest, text, None)


def decode_task_offer(text: str, expected_id: str | None = None) -> TaskOffer | Unreadable:
    return _build(TaskOffer, text, expected_id)


def decode_task_claim(text: str, expected_id: str | None = None) -> TaskClaim | Unreadable:
    return _build(TaskClaim, text, expected_id)


def decode_task_state(text: str, expected_id: str | None = None) -> TaskState | Unreadable:
    return _build(TaskState, text, expected_id)


def decode_shared(text: str, expected_dataset: str | None = None) -> SharedRecord | Unreadable:
    """A shared dataset file. ``expected_dataset`` must equal the envelope's dataset when given."""
    return _build(SharedRecord, text, expected_dataset)


def decode_group_manifest(
    text: str, expected_dataset: str | None = None
) -> GroupManifestRecord | Unreadable:
    """A group manifest of a segmented dataset. ``expected_dataset`` must match when given."""
    return _build(GroupManifestRecord, text, expected_dataset)


def decode_segment(text: str, expected_dataset: str | None = None) -> SegmentRecord | Unreadable:
    """A segment of a segmented dataset. ``expected_dataset`` must match when given."""
    return _build(SegmentRecord, text, expected_dataset)


def text_digest(text: str) -> tuple[str, int]:
    """The SHA-256 hex digest and the byte size of the UTF-8 text, as a manifest lists them."""
    data = text.encode("utf-8")
    return hashlib.sha256(data).hexdigest(), len(data)
