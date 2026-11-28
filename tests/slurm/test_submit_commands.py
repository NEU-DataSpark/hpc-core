"""Team task submission builders: the sbatch arguments, the batch script, the name lookups and the
folder resolve. The script runs under ``sh`` here, so a shell metacharacter is shown to be inert."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hpc_core.contract import sacct, squeue
from hpc_core.contract.identifiers import ValidationError
from hpc_core.coordination import layout
from hpc_core.slurm import commands
from hpc_core.slurm.commands import READ_ONLY_PROGRAMS

CHDIR = "/team/area/runs/smoke"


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


def test_the_sbatch_arguments_are_fixed_and_export_nothing() -> None:
    assert _submit() == (
        "sbatch",
        "--parsable",
        "--export=NONE",
        f"--chdir={CHDIR}",
        "--job-name=hpcc-smoke",
        "--partition=cpu",
        "--cpus-per-task=2",
        "--time=15",
    )


def test_gpus_are_asked_only_when_there_are_some() -> None:
    assert "--gpus=2" in _submit(gpus=2)
    assert not any(item.startswith("--gpus") for item in _submit(gpus=0))
    assert "--gpus=h200:2" in _submit(gpus=2, accelerator="h200")
    assert not any(item.startswith("--gpus") for item in _submit(gpus=0, accelerator="h200"))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"task_id": "a;b"}, "task id"),
        ({"task_id": "x" * 49}, "task id"),
        ({"partition": "cpu partition"}, "partition"),
        ({"chdir": "relative/path"}, "absolute"),
        ({"chdir": "/team\nx"}, "absolute"),
        ({"cpus": 0}, "CPU count"),
        ({"gpus": -1}, "GPU count"),
        ({"time_limit_minutes": 0}, "time limit"),
        ({"accelerator": "H200"}, "accelerator"),
    ],
)
def test_a_value_outside_its_rule_raises_before_any_argument_exists(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _submit(**changes)


def test_no_argument_holds_the_command_text() -> None:
    text = "a; touch x"
    arguments = _submit(chdir=CHDIR)
    assert all(text not in argument for argument in arguments)
    assert all("touch" not in argument for argument in arguments)


def test_the_script_runs_its_command_as_an_argument_list() -> None:
    assert commands.submit_script(["echo", "a; touch x"]) == ("#!/bin/sh\nexec echo 'a; touch x'\n")


def test_a_script_for_a_command_with_no_argument_is_refused() -> None:
    with pytest.raises(ValidationError):
        commands.submit_script([])
    with pytest.raises(ValidationError):
        commands.submit_script(["echo", "x\x00y"])
    with pytest.raises(ValidationError):
        commands.submit_script(["echo", 3])  # type: ignore[list-item]


def test_the_script_prints_the_text_and_creates_nothing_else(tmp_path: Path) -> None:
    script = tmp_path / "job.sh"
    script.write_text(commands.submit_script(["echo", "a; touch x"]), encoding="utf-8")
    result = subprocess.run(
        ["sh", str(script)], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert result.stdout == "a; touch x\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["job.sh"]


def test_the_script_keeps_quotes_and_dollar_signs_as_text(tmp_path: Path) -> None:
    script = tmp_path / "job.sh"
    script.write_text(
        commands.submit_script(["printf", "%s\\n", "$HOME `id` 'quoted'"]), encoding="utf-8"
    )
    result = subprocess.run(
        ["sh", str(script)], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert result.stdout == "$HOME `id` 'quoted'\n"


def test_the_job_name_lookups_use_the_same_name_as_the_submission() -> None:
    queued = commands.squeue_named(squeue.OPERATOR_SAMPLING, "exampleuser", "smoke")
    assert "--name=hpcc-smoke" in queued and "--user=exampleuser" in queued
    assert queued[:3] == ("env", "TZ=UTC", "squeue")
    finished = commands.sacct_named(sacct.OPERATOR_SAMPLING, "exampleuser", "smoke", 48)
    assert "--name=hpcc-smoke" in finished and "--starttime=now-48hours" in finished
    assert finished[2] == "sacct"
    assert {queued[2], finished[2]} <= READ_ONLY_PROGRAMS


def test_a_lookup_refuses_a_task_id_with_a_separator() -> None:
    with pytest.raises(ValidationError):
        commands.squeue_named(squeue.OPERATOR_SAMPLING, "exampleuser", "a b")


def test_the_folder_resolve_is_realpath_with_the_existence_flag() -> None:
    assert commands.realpath_folder(CHDIR) == ("realpath", "-e", "--", CHDIR)
    with pytest.raises(ValidationError):
        commands.realpath_folder("runs/smoke")


def test_the_slurm_task_rules_match_the_coordination_rules() -> None:
    assert commands.TASK_ID_PATTERN.pattern == layout.TASK_ID_PATTERN.pattern
    assert commands.TASK_ID_MAX_LENGTH == layout.TASK_ID_MAX_LENGTH
    assert commands.PARTITION_PATTERN.pattern == layout.ID_PATTERN.pattern
    assert commands.PARTITION_MAX_LENGTH == layout.ID_MAX_LENGTH
    for sample in ["h200", "a", "9x", "a-b", "x" * 32, "x" * 33, "-a", "a_b", "a.b", ""]:
        slurm_ok = (
            commands.ACCELERATOR_PATTERN.fullmatch(sample) is not None
            and len(sample) <= commands.ACCELERATOR_MAX_LENGTH
        )
        assert slurm_ok == (layout.ACCELERATOR_PATTERN.fullmatch(sample) is not None), sample
    assert commands.TASK_CPUS_MAX == layout.TASK_CPUS_MAX
    assert commands.TASK_GPUS_MAX == layout.TASK_GPUS_MAX
    assert commands.TASK_MINUTES_MAX == layout.TASK_MINUTES_MAX
