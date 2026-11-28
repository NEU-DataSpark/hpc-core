"""Task records: the argument-list rule, the limits and the unreadable handling of the three
task shapes (offer, claim and state)."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from hpc_core.contract.identifiers import ValidationError
from hpc_core.coordination import layout
from hpc_core.coordination.records import (
    REASON_FIELD,
    REASON_NAME,
    REASON_VERSION,
    TASK_STATES,
    TaskClaim,
    TaskOffer,
    TaskState,
    Unreadable,
    decode_task_claim,
    decode_task_offer,
    decode_task_state,
    encode,
)

WHEN = "2026-11-28T10:00:00Z"


def _offer(**changes: Any) -> TaskOffer:
    base = TaskOffer(
        schema_version=1,
        task_id="smoke",
        owner_node_id="alice-console-a1",
        owner_profile_id="alice",
        name="smoke test",
        created_at=WHEN,
        expires_at="2026-11-29T10:00:00Z",
        workdir="runs/smoke",
        argv=("python", "-c", "print(1)"),
        partition="cpu",
        cpus=1,
        gpus=0,
        time_limit_minutes=10,
    )
    return replace(base, **changes)


def _offer_json(**changes: Any) -> str:
    data = json.loads(encode(_offer()))
    data.update(changes)
    return json.dumps(data)


def test_a_valid_offer_round_trips_with_its_fields_and_order() -> None:
    text = encode(_offer())
    assert text.endswith("\n") and text.count("\n") == 1
    decoded = decode_task_offer(text, expected_id="smoke")
    assert decoded == _offer()
    assert isinstance(decoded, TaskOffer) and decoded.argv == ("python", "-c", "print(1)")


def test_a_shell_string_is_refused_on_write_and_unreadable_on_read() -> None:
    with pytest.raises(ValidationError, match="not one shell string"):
        encode(_offer(argv="python -c 'print(1)'"))
    result = decode_task_offer(_offer_json(argv="python -c 'print(1)'"))
    assert result == Unreadable(REASON_FIELD)


def test_an_empty_argument_list_is_refused() -> None:
    with pytest.raises(ValidationError, match="at least one argument"):
        encode(_offer(argv=()))
    assert decode_task_offer(_offer_json(argv=[])) == Unreadable(REASON_FIELD)


def test_a_non_string_argument_is_refused() -> None:
    with pytest.raises(ValidationError, match="must be text"):
        encode(_offer(argv=("python", 3)))
    assert decode_task_offer(_offer_json(argv=["python", 3])) == Unreadable(REASON_FIELD)


def test_the_argument_count_and_total_limits_are_enforced() -> None:
    with pytest.raises(ValidationError, match="at most 64 arguments"):
        encode(_offer(argv=tuple(["x"] * 65)))
    with pytest.raises(ValidationError, match="more than 4 KiB"):
        encode(_offer(argv=("a" * 2048, "b" * 2048, "c")))
    assert len(encode(_offer(argv=tuple(["x"] * 64)))) < layout.TASK_RECORD_LIMIT


def test_an_offer_over_the_record_limit_is_refused() -> None:
    # Four KiB of control characters is legal argument text but takes six JSON bytes each.
    control = "\x01" * 1024
    with pytest.raises(ValidationError, match="over its 16 KiB limit"):
        encode(_offer(argv=(control, control, control, control)))


def test_a_task_name_outside_its_rule_is_refused() -> None:
    with pytest.raises(ValidationError, match="printable text"):
        encode(_offer(name=""))
    with pytest.raises(ValidationError, match="printable text"):
        encode(_offer(name="two\nlines"))


def test_an_offer_with_an_escaping_folder_or_bad_id_is_refused() -> None:
    with pytest.raises(ValidationError, match="working folder"):
        encode(_offer(workdir="runs/../../x"))
    with pytest.raises(ValidationError, match="task id"):
        encode(_offer(task_id="a.b"))


def test_resources_have_their_ranges() -> None:
    with pytest.raises(ValidationError, match="CPU count"):
        encode(_offer(cpus=0))
    with pytest.raises(ValidationError, match="GPU count"):
        encode(_offer(gpus=-1))
    with pytest.raises(ValidationError, match="time limit"):
        encode(_offer(time_limit_minutes=True))


def test_an_accelerator_is_optional_and_folded_when_given() -> None:
    assert decode_task_offer(_offer_json(accelerator="H200")) == _offer(accelerator="h200")
    assert decode_task_offer(_offer_json(accelerator=None)) == _offer()


def test_an_offer_with_an_unknown_version_is_unreadable() -> None:
    assert decode_task_offer(_offer_json(schema_version=2)) == Unreadable(REASON_VERSION)


def test_an_offer_for_another_task_id_is_a_name_mismatch() -> None:
    assert decode_task_offer(encode(_offer()), expected_id="other") == Unreadable(REASON_NAME)


def test_a_claim_round_trips_and_a_bad_claim_is_unreadable() -> None:
    claim = TaskClaim(1, "smoke", "bob-console-b1", "bob", WHEN)
    assert decode_task_claim(encode(claim), expected_id="smoke") == claim
    bad = json.loads(encode(claim))
    bad["claimer_node_id"] = "a/b"
    assert decode_task_claim(json.dumps(bad)) == Unreadable(REASON_FIELD)


@pytest.mark.parametrize("state", TASK_STATES)
def test_every_stored_state_round_trips(state: str) -> None:
    record = TaskState(1, "smoke", state, WHEN, job_id="12345", reason="folder")
    assert decode_task_state(encode(record), expected_id="smoke") == record


def test_the_state_names_are_closed_and_unknown_is_not_writable_by_its_own_rule() -> None:
    assert TASK_STATES == (
        "claimed",
        "submitting",
        "submitted",
        "running",
        "completed",
        "failed",
        "refused",
        "unknown",
    )
    bad = json.loads(encode(TaskState(1, "smoke", "claimed", WHEN)))
    bad["state"] = "waiting"
    assert decode_task_state(json.dumps(bad)) == Unreadable(REASON_FIELD)


def test_a_state_job_id_and_reason_must_follow_their_rules() -> None:
    with pytest.raises(ValidationError):
        encode(TaskState(1, "smoke", "submitted", WHEN, job_id="job; rm"))
    with pytest.raises(ValidationError):
        encode(TaskState(1, "smoke", "refused", WHEN, reason="Folder Error"))
    assert encode(TaskState(1, "smoke", "submitted", WHEN, job_id="12345_2")).endswith("\n")


def test_a_state_record_never_holds_standard_error_text() -> None:
    record = TaskState(1, "smoke", "failed", WHEN, job_id="9", reason="exit-1")
    assert set(json.loads(encode(record))) == {
        "schema_version",
        "task_id",
        "state",
        "updated_at",
        "job_id",
        "reason",
    }
