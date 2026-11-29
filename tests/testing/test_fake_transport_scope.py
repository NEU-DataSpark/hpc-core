"""A scoped fake transport refuses what its scope does not allow, as the executor does."""

from __future__ import annotations

import pytest

from hpc_core.slurm import commands
from hpc_core.testing import FakeTransport
from hpc_core.transport.protocol import CommandResult, TransportError

CONSOLE_READ = ("env", "TZ=UTC", "squeue", "--noheader", "--user=alice")
CONSOLE_WRITE = ("env", "LC_ALL=C", "rm", "-f", "--", "/team/shared/x.json")
SUBMIT = commands.sbatch_submit(
    task_id="smoke",
    chdir="/team/area/runs/smoke",
    partition="cpu",
    cpus=1,
    gpus=0,
    time_limit_minutes=5,
)


def _replies() -> dict[str, CommandResult]:
    ok = CommandResult("", "", 0)
    return {"squeue": ok, "rm": ok, "sbatch": CommandResult("42\n", "", 0)}


def test_console_scope_runs_a_read_and_a_folder_write() -> None:
    fake = FakeTransport(_replies(), scope="console")
    fake.run(CONSOLE_READ, timeout=5.0, max_output_bytes=1024)
    fake.run(CONSOLE_WRITE, timeout=5.0, max_output_bytes=1024)
    assert fake.calls == [CONSOLE_READ, CONSOLE_WRITE]
    assert fake.refused == []


def test_console_scope_refuses_a_submit_and_records_it_as_refused() -> None:
    fake = FakeTransport(_replies(), scope="console")
    with pytest.raises(TransportError) as raised:
        fake.run(SUBMIT, timeout=5.0, max_output_bytes=1024, input="#!/bin/sh\n")
    assert "may not run this command" in str(raised.value)
    assert fake.calls == []
    assert fake.refused == [SUBMIT]


def test_profile_scope_runs_a_submit() -> None:
    fake = FakeTransport(_replies(), scope="profile")
    fake.run(SUBMIT, timeout=5.0, max_output_bytes=1024, input="#!/bin/sh\n")
    assert fake.calls == [SUBMIT]


def test_refusal_is_the_same_kind_the_executor_sends() -> None:
    from hpc_core.transport.wire import ErrorBody, ErrorKind, encode_error

    fake = FakeTransport({}, scope="console")
    with pytest.raises(TransportError):
        fake.run(SUBMIT, timeout=5.0, max_output_bytes=1024, input="x")
    body = ErrorBody(kind=ErrorKind.FORBIDDEN, message="this token may not run this command")
    assert '"kind":"forbidden"' in encode_error(body)


def test_no_scope_runs_everything() -> None:
    fake = FakeTransport({"sbatch": CommandResult("42\n", "", 0)})
    fake.run(SUBMIT, timeout=5.0, max_output_bytes=1024, input="x")
    assert fake.calls == [SUBMIT] and fake.refused == []
