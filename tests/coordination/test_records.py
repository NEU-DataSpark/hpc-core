"""Records: compact one-line JSON, round trip, and unreadable input returned rather than raised."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from hpc_core.contract.identifiers import ValidationError
from hpc_core.coordination import layout
from hpc_core.coordination.records import (
    KINDS,
    REASON_EMPTY,
    REASON_FIELD,
    REASON_NAME,
    REASON_NOT_JSON,
    REASON_TOO_LARGE,
    REASON_VERSION,
    ClusterManifest,
    LeaseRecord,
    MessageRecord,
    NodeRecord,
    ProfileRecord,
    SharedRecord,
    Unreadable,
    decode_lease,
    decode_manifest,
    decode_message,
    decode_node,
    decode_profile,
    decode_shared,
    encode,
)

NODE = NodeRecord(
    schema_version=1,
    node_id="alice-console-a1",
    profile_id="alice",
    kind="console",
    display_name="alice-console-a1",
    machine="host-1",
    software_version="0.3.0",
    started_at="2026-11-26T10:00:00Z",
    interval_seconds=60,
    heartbeat_count=3,
    instance_token="0123456789abcdef",
)


def test_round_trip_is_compact_one_line_json_with_version() -> None:
    text = encode(NODE)
    assert text.endswith("\n") and text.count("\n") == 1
    assert '"schema_version":1' in text and ": " not in text
    assert decode_node(text, "alice-console-a1") == NODE


def test_every_record_kind_round_trips() -> None:
    profile = ProfileRecord(1, "alice", 4, "alice-console-a1", "2026-11-26T10:00:00Z")
    lease = LeaseRecord(1, "alice", 2, "alice-console-a1", "2026-11-26T10:00:00Z", 60)
    message = MessageRecord(
        1,
        "1800000000000-alice-abcdef",
        "notice",
        "alice-console-a1",
        "bob-skill-c3",
        "2026-11-26T10:00:00Z",
        "2026-12-03T10:00:00Z",
        None,
        {"text": "hello"},
    )
    assert decode_profile(encode(profile), "alice") == profile
    assert decode_lease(encode(lease)) == lease
    assert decode_message(encode(message), message.message_id) == message
    assert decode_manifest(encode(ClusterManifest(1, "team"))) == ClusterManifest(1, "team")


def test_a_corrupt_file_is_unreadable_not_an_exception() -> None:
    assert decode_node("{not json\n") == Unreadable(REASON_NOT_JSON)
    assert decode_node("") == Unreadable(REASON_EMPTY)


def test_an_unknown_version_is_unreadable() -> None:
    data = json.loads(encode(NODE))
    data["schema_version"] = 99
    assert decode_node(json.dumps(data)) == Unreadable(REASON_VERSION)


def test_a_record_whose_id_differs_from_its_file_name_is_unreadable() -> None:
    assert decode_node(encode(NODE), "someone-else") == Unreadable(REASON_NAME)


def test_an_oversized_record_is_refused_on_write_and_unreadable_on_read() -> None:
    big = NodeRecord(**{**NODE.__dict__, "display_name": "x" * 20000})
    with pytest.raises(ValidationError, match="16 KiB"):
        encode(big)
    assert decode_node("x" * (16 * 1024 + 1)) == Unreadable("too-large")


def test_kind_is_a_closed_set() -> None:
    assert KINDS == ("console", "skill", "cli", "collector")
    data = json.loads(encode(NODE))
    data["kind"] = "robot"
    assert decode_node(json.dumps(data)) == Unreadable("invalid-field")


def test_a_message_body_must_be_an_object() -> None:
    data = {
        "schema_version": 1,
        "message_id": "1800000000000-alice-abcdef",
        "type": "notice",
        "from_node": "alice-console-a1",
        "to_node": "bob-skill-c3",
        "created_at": "2026-11-26T10:00:00Z",
        "expires_at": "2026-12-03T10:00:00Z",
        "in_reply_to": None,
        "body": ["not", "an", "object"],
    }
    assert decode_message(json.dumps(data)) == Unreadable("invalid-field")


def test_layout_identifier_rule_applies_inside_records() -> None:
    data = json.loads(encode(NODE))
    data["profile_id"] = "../alice"
    assert decode_node(json.dumps(data)) == Unreadable("invalid-field")
    assert layout.LIMIT_MAX == 1024


def test_a_node_record_without_the_collector_mark_reads_as_not_a_candidate() -> None:
    text = encode(NODE)  # a node that is not a candidate writes no mark at all
    assert "shared_collector" not in text
    decoded = decode_node(text, "alice-console-a1")
    assert isinstance(decoded, NodeRecord) and decoded.shared_collector is False


def test_the_collector_mark_round_trips_as_a_boolean() -> None:
    marked = replace(NODE, shared_collector=True)
    decoded = decode_node(encode(marked), "alice-console-a1")
    assert isinstance(decoded, NodeRecord) and decoded.shared_collector is True


@pytest.mark.parametrize("value", ['"yes"', "1", "null", "[true]"])
def test_a_collector_mark_that_is_not_a_boolean_makes_the_record_unreadable(value: str) -> None:
    text = encode(NODE).replace("}\n", f',"shared_collector":{value}}}\n')
    decoded = decode_node(text, "alice-console-a1")
    assert isinstance(decoded, Unreadable) and decoded.reason == REASON_FIELD


def _shared_text(**changes: object) -> str:
    body = {
        "schema_version": 1,
        "dataset": "queue",
        "collector_node_id": "alice-console-a1",
        "payload": {"running": 3},
    }
    body.update(changes)
    return json.dumps(body) + "\n"


def test_a_shared_envelope_round_trips_with_its_four_fields() -> None:
    record = SharedRecord(1, "queue", "alice-console-a1", {"running": 3})
    text = encode(record)
    assert json.loads(text) == {
        "schema_version": 1,
        "dataset": "queue",
        "collector_node_id": "alice-console-a1",
        "payload": {"running": 3},
    }
    assert decode_shared(text, "queue") == record


def test_a_shared_envelope_with_a_non_object_payload_is_unreadable() -> None:
    decoded = decode_shared(_shared_text(payload=[1, 2]), "queue")
    assert isinstance(decoded, Unreadable) and decoded.reason == REASON_FIELD


def test_a_shared_envelope_with_an_unknown_version_is_unreadable() -> None:
    decoded = decode_shared(_shared_text(schema_version=2), "queue")
    assert isinstance(decoded, Unreadable) and decoded.reason == REASON_VERSION


def test_a_shared_envelope_for_another_dataset_is_a_name_mismatch() -> None:
    decoded = decode_shared(_shared_text(), "physical")
    assert isinstance(decoded, Unreadable) and decoded.reason == REASON_NAME


def test_a_shared_envelope_with_an_unsafe_dataset_or_collector_is_unreadable() -> None:
    assert isinstance(decode_shared(_shared_text(dataset="../x")), Unreadable)
    bad_collector = decode_shared(_shared_text(collector_node_id="a/b"))
    assert isinstance(bad_collector, Unreadable) and bad_collector.reason == REASON_FIELD


def test_a_shared_file_over_one_mebibyte_is_refused_on_read_and_on_write() -> None:
    big = _shared_text(payload={"blob": "x" * (1024 * 1024)})
    decoded = decode_shared(big, "queue")
    assert isinstance(decoded, Unreadable) and decoded.reason == REASON_TOO_LARGE
    with pytest.raises(ValidationError, match="1024 KiB limit"):
        encode(SharedRecord(1, "queue", "alice-console-a1", {"blob": "x" * (1024 * 1024)}))


def test_a_shared_payload_that_is_not_json_is_refused_on_write() -> None:
    with pytest.raises(ValidationError, match="not JSON"):
        encode(SharedRecord(1, "queue", "alice-console-a1", {"when": object()}))


# --- the optional request a lease serves (on_behalf_of) ------------------------------------------

LEASE = LeaseRecord(1, "alice", 2, "alice-console-a1", "2026-11-26T10:00:00Z", 60)


def test_a_lease_without_the_request_field_is_valid_and_serves_no_request() -> None:
    earlier = (
        '{"acquired_at":"2026-11-26T10:00:00Z","interval_seconds":60,'
        '"node_id":"alice-console-a1","profile_id":"alice","schema_version":1,"slot":2}\n'
    )
    lease = decode_lease(earlier)
    assert isinstance(lease, LeaseRecord)
    assert lease.on_behalf_of is None
    assert "on_behalf_of" not in encode(lease)


def test_a_request_id_round_trips() -> None:
    lease = replace(LEASE, on_behalf_of="task_01-a.b")
    text = encode(lease)
    assert '"on_behalf_of":"task_01-a.b"' in text
    assert decode_lease(text) == lease


def test_an_explicit_null_request_reads_as_serving_no_request() -> None:
    lease = decode_lease(json.dumps(_lease_data(on_behalf_of=None)))
    assert isinstance(lease, LeaseRecord) and lease.on_behalf_of is None


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "a b", "x" * 65, "-leading", 7, ["t"]])
def test_a_lease_with_an_unsafe_request_id_is_unreadable(bad: object) -> None:
    assert decode_lease(json.dumps(_lease_data(on_behalf_of=bad))) == Unreadable(REASON_FIELD)


def test_the_longest_safe_request_id_is_accepted() -> None:
    lease = decode_lease(json.dumps(_lease_data(on_behalf_of="x" * 64)))
    assert isinstance(lease, LeaseRecord) and lease.on_behalf_of == "x" * 64


def test_encoding_refuses_an_unsafe_request_id() -> None:
    with pytest.raises(ValidationError, match="request id"):
        encode(replace(LEASE, on_behalf_of="../x"))


def _lease_data(**extra: object) -> dict[str, object]:
    data: dict[str, object] = json.loads(encode(LEASE))
    data.update(extra)
    return data


SEGMENT_TEXT = (
    '{"collector_node_id":"alice-a1","dataset":"workload-history",'
    '"payload":{"rows":[]},"schema_version":1}\n'
)


@pytest.mark.parametrize("kind", ["segment", "group"])
def test_segment_and_group_envelopes_round_trip(kind: str) -> None:
    from hpc_core.coordination.records import (
        GroupManifestRecord,
        SegmentRecord,
        decode_group_manifest,
        decode_segment,
    )

    record_type = SegmentRecord if kind == "segment" else GroupManifestRecord
    decoder = decode_segment if kind == "segment" else decode_group_manifest
    record = record_type(1, "workload-history", "alice-a1", {"order": ["b", "a", "c"]})
    text = encode(record)
    assert decoder(text, "workload-history") == record
    assert decoder(SEGMENT_TEXT, "workload-history") == record_type(
        1, "workload-history", "alice-a1", {"rows": []}
    )


def test_segment_envelope_refuses_an_unsafe_dataset_before_encoding() -> None:
    from hpc_core.coordination.records import SegmentRecord

    with pytest.raises(ValidationError):
        encode(SegmentRecord(1, "../x", "alice-a1", {}))
    with pytest.raises(ValidationError):
        encode(SegmentRecord(1, "workload-history", "alice-a1", []))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("not json\n", REASON_NOT_JSON),
        (SEGMENT_TEXT.replace('"schema_version":1', '"schema_version":2'), REASON_VERSION),
        (SEGMENT_TEXT.replace('"dataset":"workload-history"', '"dataset":"queue"'), REASON_NAME),
    ],
)
def test_segment_text_that_cannot_be_used_is_unreadable(text: str, reason: str) -> None:
    from hpc_core.coordination.records import decode_segment

    assert decode_segment(text, "workload-history") == Unreadable(reason)


def test_a_segment_for_another_dataset_is_unreadable_when_a_dataset_is_expected() -> None:
    from hpc_core.coordination.records import decode_segment

    assert decode_segment(SEGMENT_TEXT, "queue") == Unreadable(REASON_NAME)
    assert decode_segment(SEGMENT_TEXT) != Unreadable(REASON_NAME)


def test_a_60_kib_segment_is_refused_by_the_limit_it_names() -> None:
    from hpc_core.coordination.records import SegmentRecord, decode_segment

    big = SegmentRecord(1, "workload-history", "alice-a1", {"pad": "x" * (60 * 1024)})
    with pytest.raises(ValidationError, match="48 KiB limit"):
        encode(big)
    too_large = SEGMENT_TEXT.replace('"rows":[]', '"pad":"' + "x" * (60 * 1024) + '"')
    assert decode_segment(too_large, "workload-history") == Unreadable(REASON_TOO_LARGE)


def test_the_digest_and_size_are_those_of_the_utf8_text() -> None:
    import hashlib

    from hpc_core.coordination.records import text_digest

    text = 'x"é\n'
    assert text_digest(text) == (hashlib.sha256(text.encode("utf-8")).hexdigest(), 5)
